# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: what Channel 0 reports about the state of the channels, and what it protects.

Test spec: TS-WIRE-DISC-013, 014, 016, 017, 018, 020, 021, 026, 027, 029, 032, 035, 036.

Reading guide: `ChannelHeader` (`utils/obmf/discovery.py`) is one channel header as the Device
reports it. A test that disturbs a channel (disables it, gives it a bad configuration) puts it
back before it ends, also when it fails.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    APPLY_CONFIGURATION,
    MANUF_CONFIG_LOCK_COMMIT,
    MANUF_CONFIG_LOCK_REQUEST,
    MANUF_PERSIST_ON_APPLY,
    OBMF_VER,
    OBMF_VER_BYTES,
    ERRATA1_HEADER,
    enable_channel,
    largest_requests,
    read_register,
    write_default_configuration,
)
from utils.obmf.discovery import (
    ChannelHeader,
    apply_channel0_configuration,
    lock_manufacturing_configuration,
    pad_device_name,
    power_cycle,
    read_channel_header,
    read_channel_headers,
    read_config_control,
    read_device_name,
    read_obmf_ver_response,
    read_only_register_fields,
    send_request_amid_traffic,
    write_config_control,
    write_device_name,
)
from utils.obmf.messages import Status, send_request, short_read, short_write
from utils.obmf.registers import (
    acknowledge_channel_resets,
    channel_name_address,
    channel_name_preserved,
    disable_channel,
    read_channel_name,
    read_channel_status,
)
from utils.obmf.reserved import reserved_register_bits_set
from utils.obmf.serial import SerialChannel, find_serial_channel, rejected_configuration
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

HEALTH_VALUES = (0, 1, 2, 3, 15)  # HEALTH_STATUS values that Table 65 defines
HEALTH_OK, HEALTH_DISABLED, HEALTH_CHANNEL_ERROR = 1, 2, 15
RENAMED = b"RENAMED".ljust(16, b"\0")
OBMF_QA_NAME = b"OBMF-QA-NAME"
ROUNDS_WITH_FAULTS = 100
CONFIG_CONTROL_RESERVED_BIT = 1 << 5  # Errata 1 issue 7: bits 15:5 are reserved
# Errata 1 issue 8: CHANNEL_CONTROL bits 15:6 are reserved; bit 5 is RUNTIME_CONFIG_DISABLE.
CHANNEL_CONTROL_RESERVED_BIT = 1 << 6
CHANNEL_CONTROL_DEFINED_BITS = 0b0001_1111  # bits 4:0: enable, reset, apply, lock, clear error
# Bits 4:1 of CONFIG_CONTROL are write-1 triggers: persist, apply, Channel 0 select and commit.
CONFIG_CONTROL_TRIGGERS = (
    MANUF_PERSIST_ON_APPLY
    | APPLY_CONFIGURATION
    | MANUF_CONFIG_LOCK_REQUEST
    | MANUF_CONFIG_LOCK_COMMIT
)


def find_serial_channel_or_none(link: WireInterface):
    """The Serial channel, enabled, or ``None`` when the Device lists none."""
    try:
        return find_serial_channel(link)
    except LookupError:
        return None


def window_around(address: int) -> int:
    """Start of the 64 bytes that are read around ``address`` to see whether a write spread."""
    return max(0, address - 32)


# TS-WIRE-DISC-013  Health status uses defined values  [Mandatory]
# Covers: DISC-013
# Needs: usb-host
def test_health_status_uses_defined_values(link: WireInterface, check: Checks) -> None:
    # Setup
    #   Where a Serial channel is listed, UART_SPEED_HZ = 0 is the rejected configuration.
    channels = read_channel_headers(link)
    health: dict[str, int] = {}

    def sample(when: str) -> None:
        for channel in channels:
            health[f"channel {channel.number} {when}"] = read_channel_status(link, channel).health

    try:
        # Steps
        # 1. Read CHANNEL_STATUS of every channel after boot.
        sample("after boot")

        # 2. Disable each channel and read CHANNEL_STATUS. Enable it and read it again.
        for channel in channels:
            disable_channel(link, channel)
        sample("after disabling")
        for channel in channels:
            enable_channel(link, channel)
        sample("after enabling")

        # 3. On the Serial channel write UART_SPEED_HZ = 0 and apply it, then read CHANNEL_STATUS.
        serial = find_serial_channel_or_none(link)
        if serial is not None:
            with rejected_configuration(link, serial):
                health[f"channel {serial.number} after a rejected apply"] = read_channel_status(
                    link, serial
                ).health
    finally:
        write_default_configuration(link)

    # Checks
    for when, value in health.items():
        check.one_of("DISC-013", value, HEALTH_VALUES, f"HEALTH_STATUS of {when}")


# TS-WIRE-DISC-014  Payload size fields fit the transfer limits  [Mandatory]
# Covers: DISC-014
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_payload_size_fields_fit_the_transfer_limits(
    link: WireInterface, functional_descriptor, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled (fixture `default_configuration`).

    # Steps
    # 1. Read wMaxWrTransferSize and wMaxRdTransferSize from the functional descriptor.
    longest_request = functional_descriptor.w_max_wr_transfer_size - 4  # Size counts no header
    longest_response = functional_descriptor.w_max_rd_transfer_size - 4

    # 2. Read MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE of every enabled channel.
    channels = read_channel_headers(link)

    # Checks
    for channel in channels:
        who = f"channel {channel.number}"
        check.in_range(
            "DISC-014", channel.max_request, 1, longest_request, f"request limit of {who}"
        )
        check.in_range(
            "DISC-014", channel.max_response, 1, longest_response, f"response limit of {who}"
        )


# TS-WIRE-DISC-016  Read-only registers ignore writes  [Mandatory]
# Covers: DISC-016
# Needs: usb-host
def test_read_only_registers_ignore_writes(link: WireInterface, check: Checks) -> None:
    # Setup
    #   CONFIG_STATUS is read-only. CONFIG_CONTROL can commit a lock and is excluded.
    #   DISC-017 covers the reserved byte at 0x27.
    channels = read_channel_headers(link)
    fields = read_only_register_fields(channels)
    # The first read of CHANNEL_STATUS returns CHANNEL_RESET_DONE and clears it (Errata 1 issue 8).
    # Clear it here, so that a reset left by an earlier step cannot make the two windows of a
    # field differ in that bit alone, whatever the reads above did.
    acknowledge_channel_resets(link, channels)

    for name, (address, size) in fields.items():
        # Steps
        # 1. Read the 64 bytes around the field and keep them.
        before = read_register(link, window_around(address), 64)

        # 2. Write 0xFF over the field. A zero or non-zero write status is accepted.
        send_request(link, short_write(address, b"\xff" * size))

        # 3. Read the same 64 bytes again.
        after = read_register(link, window_around(address), 64)

        # Checks
        check.equal("DISC-016", after, before, f"the 64 bytes around {name} after a write to it")


# TS-WIRE-DISC-017  Reserved registers read zero  [Mandatory]
# Covers: DISC-017
# Needs: usb-host
def test_reserved_registers_read_zero(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Read the reserved bits of CONFIG_STATUS (15:7 in Errata 1), CONFIG_CONTROL (15:5), the
    #    reserved byte 0x27 and, per channel, the reserved header bytes, CHANNEL_STATUS 15:10 and
    #    CHANNEL_CONTROL 15:6.
    # 2. On a GPIO channel read GPIO_INDEX bits 15:12 and the reserved bytes of every entry.
    problems = reserved_register_bits_set(link)

    # Checks
    check.equal("DISC-017", problems, [], "reserved bits and bytes that read 1")


# TS-WIRE-DISC-018  Reserved bits accept a write of zero  [Mandatory]
# Covers: DISC-043
# Needs: usb-host
def test_reserved_bits_accept_a_write_of_zero(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    channels = read_channel_headers(link)

    # Steps
    # 1. Write CONFIG_CONTROL with bits 15:5 and the triggers in bits 4:1 set to 0.  Bit 0
    #    (RUNTIME_CONFIG_DISABLE) self-clears after an apply, so 0 is also what it reads now.
    config_control_status = write_config_control(link, 0)

    # 2. For each channel write CHANNEL_CONTROL with bits 15:5 = 0 and bits 4:0 as last read.
    #    Read CONFIG_CONTROL again.
    channel_control_statuses = {}
    for channel in channels:
        control_address = channel.base + ERRATA1_HEADER.control
        last_read = read_register(link, control_address, 1)[0]
        written = bytes([last_read & CHANNEL_CONTROL_DEFINED_BITS])
        channel_control_statuses[channel.number] = send_request(
            link, short_write(control_address, written)
        ).status
    control_after = read_config_control(link)

    # Checks
    check.equal("DISC-043", config_control_status, Status.SUCCESS, "write status of CONFIG_CONTROL")
    check.equal("DISC-043", control_after, 0, "reserved and trigger bits of CONFIG_CONTROL")
    for number, status in channel_control_statuses.items():
        check.equal("DISC-043", status, Status.SUCCESS, f"write status of CHANNEL_CONTROL {number}")


# TS-WIRE-DISC-020  Disabled channel stays described  [Mandatory]
# Covers: DISC-020
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_disabled_channel_stays_described(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is back at its default configuration at the end (fixture).

    def description(header: ChannelHeader) -> tuple:
        """What Channel 0 keeps telling about a channel, enabled or not."""
        return (
            header.type,
            header.number,
            header.name,
            header.role,
            header.max_request,
            header.max_response,
        )

    for channel in read_channel_headers(link):
        who = f"channel {channel.number}"

        # Steps
        # 1. Enable the channel and record its header.
        enable_channel(link, channel)
        recorded = read_channel_header(link, channel.entry, channel.base)

        # 2. Write CHANNEL_ENABLE 0.
        disable_channel(link, channel)

        # 3. Read the header again. Enable the channel again.
        disabled = read_channel_header(link, channel.entry, channel.base)
        enable_channel(link, channel)

        # Checks
        check.equal("DISC-020", disabled.health, HEALTH_DISABLED, f"HEALTH_STATUS of {who}")
        check.equal("DISC-020", description(disabled), description(recorded), f"header of {who}")


# TS-WIRE-DISC-021  Channel 0 usable during faults on other channels  [Mandatory]
# Covers: DISC-045
# Needs: usb-host
@pytest.mark.requires("serial_channel", "several_channels")  # step 2 disables a second channel
def test_channel0_usable_during_faults(
    link: WireInterface, enabled_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration (fixture).
    channels = read_channel_headers(link)
    serial = enabled_serial
    spare = next(channel for channel in channels if channel.number != serial.number)
    #   The requests that keep the other channels busy: the largest one each channel accepts.
    busy_requests = largest_requests(link)
    if not busy_requests:
        pytest.skip("no channel has a maximum-size request that is safe to hold outstanding")
    answers = []

    # Steps
    # 1. In each of 100 rounds hold one maximum-size request outstanding on every other enabled
    #    channel and send Channel 0 Short Read at 0x00, Read Length 2.
    for _ in range(ROUNDS_WITH_FAULTS):
        answers.append(send_request_amid_traffic(link, short_read(OBMF_VER, 2), busy_requests))

    # 2. Give one channel a rejected configuration, disable another and read Channel 0 again.
    with rejected_configuration(link, serial):
        disable_channel(link, spare)
        answers.append(read_obmf_ver_response(link))

    # 3. Clear the fault on the first channel (leaving the block above does it) and read its
    #    CHANNEL_STATUS.
    health_after = read_channel_status(link, serial).health

    # Checks
    for position, answer in enumerate(answers, start=1):
        check.equal(
            "DISC-045",
            (answer.status, answer.data),
            (Status.SUCCESS, OBMF_VER_BYTES),
            f"Channel 0 answer {position}",
        )
    check.equal(
        "DISC-045", health_after, HEALTH_OK, "HEALTH_STATUS of the faulted channel after step 3"
    )


# TS-WIRE-DISC-026  Channel name stable across power cycle  [Mandatory]
# Covers: DISC-038
# Needs: usb-host, power-cycle
def test_channel_name_stable_across_power_cycle(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   No write to CHANNEL_NAME has been made since power-up.
    channels = read_channel_headers(link)

    # Steps
    # 1. Read CHANNEL_NAME of every channel.
    names_before = {channel.number: read_channel_name(link, channel) for channel in channels}

    # 2. Power-cycle the Device, wait for enumeration and read every CHANNEL_NAME again.
    power_cycle(link, power_switch)
    names_after = {channel.number: read_channel_name(link, channel) for channel in channels}

    # Checks
    for number in names_before:
        check.equal(
            "DISC-038", names_after[number], names_before[number], f"name of channel {number}"
        )


# TS-WIRE-DISC-027  Channel name write and read-back  [Mandatory]
# Covers: DISC-039
# Needs: usb-host
def test_channel_name_write_and_read_back(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The original names are saved first and written back at the end (`channel_name_preserved`).
    for channel in read_channel_headers(link):
        with channel_name_preserved(link, channel):
            # Steps
            # 1. Write RENAMED, padded with 0x00 to 16 bytes, at header offset 0x02.
            write = send_request(link, short_write(channel_name_address(channel), RENAMED))

            # 2. Read the 16 bytes at header offset 0x02.
            read_back = read_channel_name(link, channel)

            # Checks
            who = f"channel {channel.number}"
            check.equal("DISC-039", write.status, Status.SUCCESS, f"write status of {who}")
            check.equal("DISC-039", read_back, RENAMED, f"CHANNEL_NAME of {who} after the write")


# TS-WIRE-DISC-029  Health status 15 sets the channel error indicator  [Mandatory]
# Covers: DISC-041
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_health_15_sets_the_error_indicator(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Serial channel is the one that can be driven into an error: UART_SPEED_HZ = 0.
    serial = find_serial_channel(link)

    # Steps
    # 1. Drive the channel into the error: write UART_SPEED_HZ = 0 and apply it.
    # 2. Read CHANNEL_STATUS. (`rejected_configuration` restores the channel at the end.)
    with rejected_configuration(link, serial):
        status = read_channel_status(link, serial)

    # Checks
    # A channel that reports HEALTH_STATUS 3 for the error does not apply to this requirement.
    if status.health == 3:
        pytest.skip("the rejected configuration reports HEALTH_STATUS 3 instead of 15")
    check.equal("DISC-041", status.health, HEALTH_CHANNEL_ERROR, "HEALTH_STATUS after rejection")
    if status.health == HEALTH_CHANNEL_ERROR:
        check.true(
            "DISC-041", status.error, "CHANNEL_ERROR_INDICATOR (bit 7) while HEALTH_STATUS is 15"
        )


# TS-WIRE-DISC-032  Reserved bit written as one  [Recommended]
# Covers: DISC-044
# Needs: usb-host
def test_reserved_bit_written_as_one(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    channel = read_channel_headers(link)[0]
    control_address = channel.base + ERRATA1_HEADER.control
    control_before = read_config_control(link)
    channel_control_before = read_register(link, control_address, 1)[0]

    # Steps
    # 1. Write CONFIG_CONTROL with bit 5 = 1 and bits 4:1 = 0, other bits as last read.
    write_config_control(
        link, (control_before & ~CONFIG_CONTROL_TRIGGERS) | CONFIG_CONTROL_RESERVED_BIT
    )

    # 2. Write CHANNEL_CONTROL of a channel with bit 6 = 1, other bits as last read.
    send_request(
        link,
        short_write(
            control_address, bytes([channel_control_before | CHANNEL_CONTROL_RESERVED_BIT])
        ),
    )

    # 3. Read both registers and send a Short Read at 0x00.
    control_after = read_config_control(link)
    channel_control_after = read_register(link, control_address, 1)[0]
    next_read = read_obmf_ver_response(link)

    # Checks
    check.equal("DISC-044", control_after, control_before, "CONFIG_CONTROL after a 1 in bit 5")
    check.equal(
        "DISC-044",
        channel_control_after,
        channel_control_before,
        "CHANNEL_CONTROL after a 1 in bit 6",
    )
    check.equal("DISC-044", next_read.status, Status.SUCCESS, "the next Short Read")


# TS-WIRE-DISC-035  Device name write under manufacturing lock  [Mandatory when present]
# Covers: DISC-032
# Needs: usb-host, power-cycle
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_device_name_write_under_manufacturing_lock(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and the run allows the lock (gate). This test
    #   locks it: on a Device that persists the lock it cannot be undone.

    # Steps
    # 1. Commit Channel 0 and every channel with RUNTIME_CONFIG_DISABLE = 1 (MANUF_CONFIG_LOCKED 1,
    #    RUNTIME_CONFIG_SUPPORTED 0). Read 32 bytes at 0x06 and keep them.
    lock_manufacturing_configuration(link, runtime_config_disable=True)
    name_before = read_device_name(link)

    # 2. Write OBMF-QA-NAME at 0x06. Write CONFIG_CONTROL bit 2 = 1. Read 32 bytes at 0x06.
    write_device_name(link, pad_device_name(OBMF_QA_NAME))
    apply_channel0_configuration(link)
    name_after_write = read_device_name(link)

    # 3. Power-cycle the Device and read 32 bytes at 0x06. Send a Short Read at 0x00.
    power_cycle(link, power_switch)
    name_after_power_cycle = read_device_name(link)
    next_read = read_obmf_ver_response(link)

    # Checks
    check.equal("DISC-032", name_after_write, name_before, "name after the write and apply")
    check.equal("DISC-032", name_after_power_cycle, name_before, "name after the power cycle")
    check.equal("DISC-032", next_read.status, Status.SUCCESS, "the next Short Read")


# TS-WIRE-DISC-036  Device name volatile override after lock  [Mandatory when present]
# Covers: DISC-059
# Needs: usb-host, power-cycle
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device", "runtime_config_supported")
def test_device_name_volatile_override_after_lock(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and runtime configuration (CONFIG_STATUS bit 2
    #   reads 1). Channel 0 and every channel are locked with RUNTIME_CONFIG_DISABLE = 0, so
    #   CONFIG_STATUS bit 2 still reads 1.
    lock_manufacturing_configuration(link, runtime_config_disable=False)

    # Steps
    # 1. Read 32 bytes at 0x06 as N0.
    name_at_start = read_device_name(link)

    # 2. Write OBMF-QA-NAME at 0x06, apply it, and read 32 bytes at 0x06.
    write_device_name(link, pad_device_name(OBMF_QA_NAME))
    apply_channel0_configuration(link)
    name_after_write = read_device_name(link)

    # 3. Power-cycle the Device, wait for enumeration and read 32 bytes at 0x06.
    power_cycle(link, power_switch)
    name_after_power_cycle = read_device_name(link)

    # Checks
    check.equal("DISC-059", name_after_write, pad_device_name(OBMF_QA_NAME), "name after the apply")
    check.equal("DISC-059", name_after_power_cycle, name_at_start, "name after the power cycle")
