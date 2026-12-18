# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: enabling, configuring and applying one channel through its header in Channel 0.

Test spec: TS-WIRE-CFG-001 to 007.

The Serial channel is the example channel (its configuration is 7 bytes); the GPIO channel stands
in where the requirement names GPIO.  A test that changes a channel puts it back at the end, also
when it fails.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    APPLY_CONFIGURATION,
    CH_TYPE,
    CONTROL_APPLY,
    CONTROL_ENABLE,
    read_config_size,
    read_register,
)
from utils.obmf.configuration import (
    HEALTH_CHANNEL_ERROR,
    HEALTH_DISABLED,
    HEALTH_NOT_READY,
    HEALTH_READY,
    SERIAL_9600,
    SERIAL_38400,
    SERIAL_RESERVED_FLOW_CONTROL,
    SERIAL_RESERVED_PARITY,
    SERIAL_SPEED_ZERO,
    apply_configuration_and_settle,
    config_control_reads_after_write,
    control_reads_after_write,
    gpio_entry_position,
    is_set,
    read_channel_state,
    read_configuration,
    read_gpio_entry,
    read_runtime_config_applied,
    request_error_clear,
    unused_gpio_index,
    wait_for_pin_to_answer,
    with_gpio_index,
    write_and_apply_configuration,
    write_channel_control,
    write_configuration,
    write_gpio_entry,
)
from utils.obmf.discovery import read_device_name, write_device_name
from utils.obmf.gpio import GpioChannel, get_values
from utils.obmf.messages import Status
from utils.obmf.serial import SerialChannel, transmit
from utils.usb.usb import WireInterface

CONTROL_ENABLE_AND_APPLY = CONTROL_ENABLE | CONTROL_APPLY  # 0x05
READS_AFTER_TRIGGER = 11  # immediately after the write, and 10 more
GPIO_UNKNOWN_PIN = 0x40  # status of GPIO Get Values for an index that no entry uses (CFG-002)


# TS-WIRE-CFG-001  Channel enable and disable  [Mandatory]
# Covers: CFG-001, CFG-022 (Errata 1: CHANNEL_ENABLE takes effect with the apply)
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_channel_enable_and_disable(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    serial = default_serial

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x04 (APPLY_CONFIGURATION without CHANNEL_ENABLE) on the
    #    Serial channel. Read CHANNEL_STATUS.
    write_channel_control(link, serial, CONTROL_APPLY)
    state_when_disabled = read_channel_state(link, serial)

    # 2. Write CHANNEL_CONTROL = 0x05 (CHANNEL_ENABLE with the apply). Read CHANNEL_STATUS.
    write_channel_control(link, serial, CONTROL_ENABLE | CONTROL_APPLY)
    state_when_enabled = read_channel_state(link, serial)

    # Checks
    check.equal("CFG-022", state_when_disabled.enabled, False, "CHANNEL_ENABLED, disabled")
    check.equal("CFG-001", state_when_enabled.enabled, True, "CHANNEL_ENABLED, enabled")
    check.equal("CFG-022", state_when_disabled.health, HEALTH_DISABLED, "HEALTH_STATUS, disabled")
    check.equal("CFG-001", state_when_enabled.health, HEALTH_READY, "HEALTH_STATUS, enabled")


# TS-WIRE-CFG-002  Configuration write is buffered until apply  [Mandatory]
# Covers: CFG-002
# Needs: usb-host
@pytest.mark.requires("gpio_channel")
def test_configuration_write_is_buffered_until_apply(
    link: WireInterface, enabled_gpio: GpioChannel, check: Checks
) -> None:
    # Setup
    #   The GPIO channel has an input entry, and a GPIO_INDEX N2 that no entry uses.
    gpio = enabled_gpio
    n1 = gpio.input_pins[0]
    entry_position = gpio_entry_position(link, gpio, n1)
    original_entry = read_gpio_entry(link, gpio, entry_position)
    n2 = unused_gpio_index(link, gpio)

    try:
        # Steps
        # 1. Read the entry of one input pin (index N1) and write the same entry with
        #    GPIO_INDEX = N2. Do not apply.
        write_gpio_entry(link, gpio, entry_position, with_gpio_index(original_entry, n2))

        # 2. Send GPIO Get Values for N1 and for N2.
        before_apply = (get_values(link, gpio, [n1]).status, get_values(link, gpio, [n2]).status)

        # 3. Write APPLY_CONFIGURATION. Send GPIO Get Values for N1 and for N2 again until N2
        #    answers Status 0x00 or APPLY_DEADLINE has passed.
        apply_configuration_and_settle(link, gpio)
        wait_for_pin_to_answer(link, gpio, n2)
        after_apply = (get_values(link, gpio, [n1]).status, get_values(link, gpio, [n2]).status)
    finally:
        # 4. Write the entry back with GPIO_INDEX = N1 and apply it.
        write_gpio_entry(link, gpio, entry_position, original_entry)
        apply_configuration_and_settle(link, gpio)

    # Checks
    check.equal("CFG-002", before_apply, (Status.SUCCESS, GPIO_UNKNOWN_PIN), "before apply")
    check.equal("CFG-002", after_apply, (GPIO_UNKNOWN_PIN, Status.SUCCESS), "after apply")


# TS-WIRE-CFG-003  Buffered write leaves status and read-back unchanged  [Mandatory]
# Covers: CFG-023, CFG-032
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_buffered_write_leaves_status_and_read_back_unchanged(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   The Serial channel holds the 9600 baud configuration.
    serial = default_serial
    write_and_apply_configuration(link, serial, SERIAL_9600)

    # Steps
    # 1. Read CHANNEL_STATUS and the CONFIG_SIZE configuration bytes as A.
    state_before = read_channel_state(link, serial)
    applied = read_configuration(link, serial)

    # 2. Write CONFIGURATION_DATA = speed 0. Do not apply.
    write_configuration(link, serial, SERIAL_SPEED_ZERO)
    state_after_write = read_channel_state(link, serial)

    # 3. Read the configuration bytes twice. Send a Serial transmit request.
    first_read = read_configuration(link, serial)
    second_read = read_configuration(link, serial)
    transmit_status = transmit(link, serial, b"A").status

    # 4. Write 38400 baud and do not apply. Read the configuration bytes.
    write_configuration(link, serial, SERIAL_38400)
    read_after_second_write = read_configuration(link, serial)

    # 5. Write A back and apply it.
    write_and_apply_configuration(link, serial, applied)

    # Checks
    check.equal("CFG-023", state_after_write.configuration_valid, True, "CONFIGURATION_VALID")
    check.equal("CFG-023", state_after_write.health, state_before.health, "HEALTH_STATUS")
    check.equal("CFG-023", state_after_write.error, False, "CHANNEL_ERROR_INDICATOR")
    check.equal("CFG-032", first_read, applied, "first read-back")
    check.equal("CFG-032", second_read, applied, "second read-back")
    check.equal("CFG-032", read_after_second_write, applied, "read-back after the second write")
    check.equal("CFG-032", transmit_status, Status.SUCCESS, "Serial transmit status")


# TS-WIRE-CFG-004  Apply bits read as zero  [Mandatory]
# Covers: CFG-003, CFG-060
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_apply_bits_read_as_zero(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    #   APPLY_CONFIGURATION is a write-1 trigger: it reads 0 on every read, the first included.
    serial = default_serial

    # Steps
    # 1. Write CONFIGURATION_DATA = 9600 baud on the Serial channel. Write
    #    CHANNEL_CONTROL = 0x05 (enable, apply). Read CHANNEL_CONTROL immediately and again
    #    10 times.
    write_configuration(link, serial, SERIAL_9600)
    channel_control_reads = control_reads_after_write(
        link, serial, CONTROL_ENABLE_AND_APPLY, count=READS_AFTER_TRIGGER
    )

    # 2. Read OBMF_DEVICE_NAME as N, write N back and write CONFIG_CONTROL bit 2 = 1. Read
    #    CONFIG_CONTROL immediately and again 10 times.
    write_device_name(link, read_device_name(link))
    config_control_reads = config_control_reads_after_write(
        link, APPLY_CONFIGURATION, count=READS_AFTER_TRIGGER
    )

    # Checks
    for position, control in enumerate(channel_control_reads, start=1):
        check.true("CFG-003", not is_set(control, CONTROL_APPLY), f"bit 2, read {position}")
    for position, control in enumerate(config_control_reads, start=1):
        check.true("CFG-060", not is_set(control, APPLY_CONFIGURATION), f"bit 2, read {position}")


# TS-WIRE-CFG-005  Valid configuration accepted and read back  [Mandatory]
# Covers: CFG-004, CFG-010
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_valid_configuration_accepted_and_read_back(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    serial = default_serial

    # Steps
    # 1. Record CHANNEL_TYPE, CHANNEL_NUMBER and CONFIG_SIZE of the Serial channel.
    header_before = (read_register(link, serial.base + CH_TYPE, 2), read_config_size(link, serial))

    # 2. Write 9600 baud. Apply it. Read CHANNEL_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    state_after_valid_apply = read_channel_state(link, serial)

    # 3. Write 38400 baud. Apply it. Read CONFIG_SIZE bytes of CONFIGURATION_DATA and the
    #    three header fields.
    write_and_apply_configuration(link, serial, SERIAL_38400)
    configuration_read_back = read_configuration(link, serial)
    header_after = read_register(link, serial.base + CH_TYPE, 2), read_config_size(link, serial)

    # Checks
    check.equal("CFG-004", state_after_valid_apply.configuration_valid, True, "CONFIGURATION_VALID")
    check.equal("CFG-004", state_after_valid_apply.health, HEALTH_READY, "HEALTH_STATUS")
    check.equal("CFG-004", state_after_valid_apply.error, False, "CHANNEL_ERROR_INDICATOR")
    check.equal("CFG-010", configuration_read_back, SERIAL_38400, "bytes read back")
    check.equal("CFG-010", header_after, header_before, "type, number and CONFIG_SIZE")


# TS-WIRE-CFG-006  Invalid configuration rejected  [Mandatory]
# Covers: CFG-005, CFG-025
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_invalid_configuration_rejected(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Errata 1 issue 7: a rejected apply does not change RUNTIME_CONFIG_APPLIED, so the test
    #   compares the bit before and after it, whatever value a valid apply left in it.
    serial = default_serial
    states_after_reject = {}

    def apply_and_read_state(name: str, configuration: bytes) -> None:
        write_and_apply_configuration(link, serial, configuration)
        states_after_reject[name] = read_channel_state(link, serial)

    # Steps
    # 1. Apply 9600 baud. Read CONFIG_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    runtime_applied_before_reject = read_runtime_config_applied(link)

    # 2. Apply speed 0. Read CHANNEL_STATUS and CONFIG_STATUS.
    apply_and_read_state("speed 0", SERIAL_SPEED_ZERO)
    runtime_applied_after_reject = read_runtime_config_applied(link)

    # 3. Apply parity 5. Read CHANNEL_STATUS.
    apply_and_read_state("parity 5", SERIAL_RESERVED_PARITY)

    # 4. Apply flow control 4. Read CHANNEL_STATUS.
    apply_and_read_state("flow control 4", SERIAL_RESERVED_FLOW_CONTROL)

    # 5. Apply 9600 baud and clear the error.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    request_error_clear(link, serial)

    # Checks
    for name, state in states_after_reject.items():
        check.equal("CFG-005", state.configuration_valid, False, f"CONFIGURATION_VALID, {name}")
        check.one_of(
            "CFG-005", state.health, (HEALTH_NOT_READY, HEALTH_CHANNEL_ERROR), f"HEALTH, {name}"
        )
        check.equal("CFG-005", state.error, True, f"CHANNEL_ERROR_INDICATOR, {name}")
    check.equal(
        "CFG-025",
        runtime_applied_after_reject,
        runtime_applied_before_reject,
        "RUNTIME_CONFIG_APPLIED after the rejected apply",
    )


# TS-WIRE-CFG-007  Clear channel error  [Mandatory]
# Covers: CFG-008, CFG-027
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_clear_channel_error(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    serial = default_serial

    # Steps
    # 1. Apply speed 0 on the Serial channel so that CHANNEL_ERROR_INDICATOR reads 1.
    write_and_apply_configuration(link, serial, SERIAL_SPEED_ZERO)

    # 2. Without changing the configuration write CHANNEL_CONTROL = 0x11 (enable, clear
    #    error). Read CHANNEL_STATUS.
    request_error_clear(link, serial)
    state_with_cause_present = read_channel_state(link, serial)

    # 3. Write and apply 9600 baud. Write CHANNEL_CONTROL = 0x11. Read CHANNEL_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    request_error_clear(link, serial)
    state_with_cause_gone = read_channel_state(link, serial)

    # Checks
    check.equal("CFG-027", state_with_cause_present.error, True, "error flag, cause still there")
    check.one_of(
        "CFG-027",
        state_with_cause_present.health,
        (HEALTH_NOT_READY, HEALTH_CHANNEL_ERROR),
        "HEALTH_STATUS, cause still there",
    )
    check.equal("CFG-008", state_with_cause_gone.error, False, "error flag, cause gone")
    check.equal("CFG-008", state_with_cause_gone.health, HEALTH_READY, "HEALTH_STATUS, cause gone")
