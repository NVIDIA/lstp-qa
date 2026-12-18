# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: which Status the Device returns, and when.

Test spec: TS-WIRE-MSG-004, 005, 008, 016, 017, 018, 019.

A *battery* is a set of requests sent in one go
(`utils/obmf/battery.py`); the tests below only look at the Status of what comes back.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.battery import (
    VALID_WRITE_DATA,
    channel0_mmio_battery,
    defined_statuses,
    every_channel_battery,
    send_valid_requests,
    timing_requests,
)
from utils.obmf.channel0 import OBMF_VER, enable_channel, read_channel_list
from utils.obmf.defects import (
    oversized_request,
    reserved_gpio_command,
    reserved_mmio_request,
    unlisted_channel_number,
)
from utils.obmf.gpio import GpioChannel, get_values
from utils.obmf.messages import Status, frame, send_request, send_timed_request, short_read
from utils.obmf.registers import (
    acknowledge_channel_resets,
    disable_channel,
    read_channel_limits,
    read_channel_status,
    reset_device,
    snapshot_registers,
)
from utils.obmf.serial import SerialChannel, rejected_configuration, transmit
from utils.params import RESPONSE_BOUND_S
from utils.usb.usb import WireInterface

RESERVED_STATUSES = range(0x07, 0x40)  # Core Table 4
CHANNEL_SPECIFIC_STATUSES = range(0x40, 0x80)
TIMES_PER_KIND = 20
HEALTHY = 1  # CHANNEL_STATUS bits 3:0
NOT_READY_HEALTH, CHANNEL_ERROR_HEALTH = 3, 15  # HEALTH_STATUS of a rejected configuration


# TS-WIRE-MSG-004  Valid requests succeed on every channel type  [Mandatory]
# Covers: MSG-005
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_valid_requests_succeed_on_every_channel_type(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).

    # Steps
    # 1. MMIO: Short Write of 4 bytes to a writable location, then a Short Read of the same 4
    #    bytes. Short Read 2 bytes at address 0x00.
    # 2. GPIO: Get Values for one input pin, then Set Values for one output pin.
    # 3. Serial: transmit 4 characters.
    #    A channel type the Device lacks is left out of the result.
    responses = send_valid_requests(link)

    # Checks
    for name, response in responses.items():
        check.equal("MSG-005", response.status, Status.SUCCESS, f"{name}: Status")
    if "MMIO Short Read" in responses:
        check.equal(
            "MSG-005", responses["MMIO Short Read"].data, VALID_WRITE_DATA, "data read back"
        )


# TS-WIRE-MSG-005  Unknown channel and reserved command  [Mandatory]
# Covers: MSG-006, 007
# Needs: usb-host
@pytest.mark.requires("gpio_channel")
def test_unknown_channel_and_reserved_command(
    link: WireInterface, gpio: GpioChannel, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    channels = read_channel_list(link)
    unlisted = [0x7F, 0xFF, unlisted_channel_number(channels)]

    # Steps
    # 1. Send the 2-byte payload 00 00 on channel numbers 0x7F, 0xFF and one number that no
    #    CHANNEL_NUMBER entry holds.
    to_unlisted = [send_request(link, frame(number, b"\x00\x00")) for number in unlisted]

    # 2. Read the registers of Channel 0 and of the GPIO channel. Send MMIO transaction type 7
    #    on Channel 0 with a valid address and length. Send GPIO command 0x7F.
    acknowledge_channel_resets(link, [gpio])
    registers_before = snapshot_registers(link, [gpio])
    reserved_mmio = send_request(link, reserved_mmio_request())
    reserved_gpio = send_request(link, reserved_gpio_command(gpio))

    # 3. Read the same registers again. Short Read OBMF_VER.
    registers_after = snapshot_registers(link, [gpio])
    version = send_request(link, short_read(OBMF_VER, 2))

    # Checks
    for number, response in zip(unlisted, to_unlisted):
        check.equal("MSG-006", response.raw[0], number, f"channel {number:#04x}: byte 0")
        check.equal("MSG-006", response.raw[1], 0x85, f"channel {number:#04x}: byte 1")

    check.equal("MSG-007", reserved_mmio.status, Status.INVALID, "reserved MMIO type: Status")
    check.equal("MSG-007", reserved_gpio.status, Status.INVALID, "reserved GPIO command: Status")
    check.equal("MSG-007", registers_after, registers_before, "registers before and after")
    check.equal("MSG-007", version.status, Status.SUCCESS, "OBMF_VER read: Status")


# TS-WIRE-MSG-008  Status codes stay in the defined ranges  [Mandatory]
# Covers: MSG-010, 020
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_status_codes_stay_in_the_defined_ranges(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).

    # Steps
    # 1. Send a valid, a malformed and a reserved-command request to every channel, enabled and
    #    disabled. Record the Status of each response.
    replies = every_channel_battery(link)

    # 2. On Channel 0 send MMIO transaction types 0 to 7 with addresses 0x00, 0x26, 0xFFFFF000
    #    and 0xFFFFFFFF and lengths 0, 2, 4 and 0xFFFF. Record the Status of each response.
    replies += channel0_mmio_battery(link)

    # 3. Reset the Device.
    reset_device(link)

    # Checks
    for reply in replies:
        what = f"{reply.request} (channel {reply.channel})"
        check.true(
            "MSG-010", reply.status not in RESERVED_STATUSES, f"{what}: Status is not reserved"
        )
        if reply.status in CHANNEL_SPECIFIC_STATUSES:
            defined = defined_statuses(reply.channel_type)
            check.true(
                "MSG-020", reply.status in defined, f"{what}: Status {reply.status:#04x} is defined"
            )


# TS-WIRE-MSG-016  Not-ready statuses  [Recommended]
# Covers: MSG-009, 027
# Needs: usb-host
@pytest.mark.requires("gpio_channel", "serial_channel")
def test_not_ready_statuses(
    link: WireInterface, enabled_gpio: GpioChannel, enabled_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    gpio = enabled_gpio
    serial = enabled_serial
    one_input = gpio.input_pins[:1]

    # Steps
    # 1. Disable the GPIO channel (CHANNEL_ENABLE = 0). Send GPIO Get Values for one input pin.
    #    Enable the channel again and repeat.
    disable_channel(link, gpio)
    while_disabled = get_values(link, gpio, one_input)
    enable_channel(link, gpio)
    after_enabling = get_values(link, gpio, one_input)

    # 2. Write a Serial configuration the Device rejects (UART_SPEED_HZ = 0) and set
    #    APPLY_CONFIGURATION. Read CHANNEL_STATUS. Send a Serial transmit of 1 character.
    #    (Leaving the block writes the old speed back, so that the next test finds a good channel.)
    with rejected_configuration(link, serial):
        serial_status = read_channel_status(link, serial)
        transmit_response = transmit(link, serial, b"A")

    # Checks
    # Table 4 has 0x03 (not ready) and 0x05 (channel not supported); no text says which one a
    # disabled channel returns, so both are accepted.
    check.one_of(
        "MSG-009", while_disabled.status, {Status.NOT_READY, Status.UNKNOWN_CHANNEL}, "disabled"
    )
    check.equal("MSG-009", after_enabling.status, Status.SUCCESS, "after enabling")

    check.equal("MSG-027", serial_status.configuration_valid, False, "CONFIGURATION_VALID")
    # A rejected configuration reports "not ready" (3) or "channel error" (15); the
    # specification does not choose one (see also TS-WIRE-DISC-013 and DISC-029).
    check.one_of(
        "MSG-027", serial_status.health, {NOT_READY_HEALTH, CHANNEL_ERROR_HEALTH}, "HEALTH_STATUS"
    )
    check.equal("MSG-027", transmit_response.status, Status.NOT_READY, "transmit: Status")


# TS-WIRE-MSG-017  Status for a request with two defects  [Recommended]
# Covers: MSG-025
# Needs: usb-host
@pytest.mark.requires("gpio_channel")
def test_status_for_a_request_with_two_defects(
    link: WireInterface, enabled_gpio: GpioChannel, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   One channel is disabled (here: the GPIO channel). A channel number that no channel
    #   holds is known.
    channels = read_channel_list(link)
    gpio = enabled_gpio
    disable_channel(link, gpio)
    unlisted = unlisted_channel_number(channels)
    limits = read_channel_limits(link, gpio)

    # Steps
    # 1. Send a request with Size above MAX_REQUEST_PAYLOAD_SIZE to the disabled channel.
    # 2. Send a request with a reserved command to the disabled channel.
    # 3. Send a request with Size above 64 bytes to the unlisted channel number.
    # 4. Read the registers of the disabled channel before and after.
    acknowledge_channel_resets(link, [gpio])
    registers_before = snapshot_registers(link, [gpio])
    responses = {
        "oversized, channel disabled": send_request(link, oversized_request(gpio, limits)),
        "reserved command, channel disabled": send_request(link, reserved_gpio_command(gpio)),
        "oversized, channel unlisted": send_request(link, frame(unlisted, bytes(65))),
    }
    registers_after = snapshot_registers(link, [gpio])

    # Checks
    # The specification defines no precedence among the generic codes, so the check asks only
    # that the Status names a defect the request has.
    allowed = {
        "oversized, channel disabled": {Status.REQUEST_SIZE_NOT_SUPPORTED, Status.NOT_READY},
        "reserved command, channel disabled": {Status.INVALID, Status.NOT_READY},
        "oversized, channel unlisted": {Status.REQUEST_SIZE_NOT_SUPPORTED, Status.UNKNOWN_CHANNEL},
    }
    for name, response in responses.items():
        check.one_of("MSG-025", response.status, allowed[name], name)
    check.equal("MSG-025", registers_after, registers_before, "registers before and after")


# TS-WIRE-MSG-018  Permanent error is not reported on a healthy channel  [Recommended]
# Covers: MSG-026
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_permanent_error_is_not_reported_on_a_healthy_channel(
    link: WireInterface, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    channels = read_channel_list(link)

    # Steps
    # 1. Send the valid requests of TS-WIRE-MSG-004.
    responses = send_valid_requests(link)

    # 2. Read CHANNEL_STATUS of every channel.
    statuses = {channel.name: read_channel_status(link, channel) for channel in channels}

    # Checks
    # Only a channel that reports itself healthy (HEALTH_STATUS 1, no error) is held to this.
    all_healthy = all(s.health == HEALTHY and not s.error for s in statuses.values())
    if all_healthy:
        for name, response in responses.items():
            check.true("MSG-026", response.status != Status.PERMANENT_ERROR, f"{name}: not 0x04")
    check.true("MSG-026", all_healthy, "every channel reports HEALTH_STATUS 1 and no error")


# TS-WIRE-MSG-019  Response time  [Recommended]
# Covers: MSG-017
# Needs: usb-host
@pytest.mark.requires("gpio_channel", "serial_channel")
@pytest.mark.usefixtures("default_configuration")
def test_response_time(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    requests = timing_requests(link)

    # Steps
    # 1. Send 20 of each, one at a time: a Channel 0 read of 64 bytes, a Channel 0 write of 64
    #    bytes, and a Channel 0 read out of range.
    # 2. Send 20 of each, one at a time: a GPIO Get Values, a Serial transmit of the maximum
    #    size, a Serial request with an invalid command, and a request to an unknown channel.
    # 3. Time each response from the last byte sent to the first byte received.
    times = {
        kind: [send_timed_request(link, request)[1] for _ in range(TIMES_PER_KIND)]
        for kind, request in requests.items()
    }

    # Checks
    for kind, seconds in times.items():
        check.at_most("MSG-017", max(seconds), RESPONSE_BOUND_S, f"slowest {kind}")
