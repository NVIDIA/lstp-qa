# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: what a runtime configuration does to the status bits, and what a reset undoes.

Test spec: TS-WIRE-CFG-008 to 016.

The tests that power-cycle the Device take the `power_switch` fixture, so they skip on a bench
without one.  CFG-009 also resets the USB port, which needs no switch: it takes
`optional_power_switch`, runs that part, and is skipped after its checks when it has no switch.
A test that changes a channel puts it back at the end, also when it fails.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    CONTROL_CLEAR_ERROR,
    CONTROL_ENABLE,
    MANUF_CONFIG_LOCKED,
    read_channel_list,
    read_register,
    write_register,
)
from utils.obmf.configuration import (
    CONTROL_RESET,
    HEALTH_READY,
    MANUF_CONFIG_VALID,
    SERIAL_9600,
    SERIAL_19200,
    SERIAL_115200,
    apply_configuration_and_settle,
    apply_sets_runtime_config_applied,
    commit_channels,
    control_reads_after_write,
    is_set,
    read_channel_control,
    read_channel_state,
    read_configuration,
    read_only_fields,
    read_runtime_config_applied,
    reset_channel_and_time,
    wait_for_reset_done,
    write_and_apply_configuration,
    write_channel_control,
)
from utils.obmf.discovery import power_cycle, read_channel_headers, read_config_status
from utils.obmf.registers import acknowledge_channel_resets, snapshot_registers
from utils.obmf.reset_kinds import skip_when_power_cycle_was_left_out
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.params import APPLY_DEADLINE_S
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

HEALTH_VALUES = (0, 1, 2, 3, 15)  # HEALTH_STATUS values that Table 65 defines
CHANNEL_CONTROL_BITS = 0x1F  # bits 4:0 of CHANNEL_CONTROL
ALTERNATING_ROUNDS = 50
READS_AFTER_TRIGGER = 11  # immediately after the write, and 10 more
UNSET_BYTE = b"\xff"


# TS-WIRE-CFG-008  Runtime configuration status after boot and apply  [Mandatory]
# Covers: CFG-006, CFG-024
# Needs: usb-host, power-cycle
@pytest.mark.requires("serial_channel")
def test_runtime_configuration_status_after_boot_and_apply(
    link: WireInterface, power_switch: PowerSwitch, runtime_configuration: None, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.

    # Steps
    # 1. Power-cycle the Device and wait for enumeration. Read CONFIG_STATUS before any write
    #    to a channel.
    power_cycle(link, power_switch)
    applied_after_boot = read_runtime_config_applied(link)

    # 2. Apply 9600 baud on the Serial channel. Read CONFIG_STATUS.
    #    Errata 1 issue 7: the bit is set by this apply only on a Device with no configuration
    #    locking. On a Device that can lock, an apply to an unlocked channel leaves it 0.
    serial = find_serial_channel(link)
    write_and_apply_configuration(link, serial, SERIAL_9600)
    applied_after_apply = read_runtime_config_applied(link)
    expected_after_apply = apply_sets_runtime_config_applied(link)

    # Checks
    check.equal("CFG-024", applied_after_boot, False, "RUNTIME_CONFIG_APPLIED after boot")
    check.equal(
        "CFG-006",
        applied_after_apply,
        expected_after_apply,
        "RUNTIME_CONFIG_APPLIED after a valid apply to a channel that is not locked",
    )


# TS-WIRE-CFG-009  Runtime configuration reverts on reset  [Mandatory]
# Covers: CFG-007, CFG-026
# Needs: usb-host, power-cycle (for step 3; steps 1 and 2 run without it)
@pytest.mark.requires("serial_channel")
def test_runtime_configuration_reverts_on_reset(
    link: WireInterface,
    optional_power_switch: PowerSwitch | None,
    runtime_configuration: None,
    check: Checks,
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    read_after_power_cycle = applied_after_power_cycle = None

    # Steps
    # 0. Reset the USB port, so that RUNTIME_CONFIG_APPLIED starts clear: writing the default
    #    configuration may have set it, and only a reset clears it.
    link.reset_port()
    serial = find_serial_channel(link)

    # 1. Record the Serial configuration bytes as A. Apply 19200 baud. Read CONFIG_STATUS.
    original = read_configuration(link, serial)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    applied_after_apply = read_runtime_config_applied(link)
    expected_after_apply = apply_sets_runtime_config_applied(link)

    # 2. Read CONFIG_STATUS before enabling Serial: the apply can set the bit again (Errata 1).
    link.reset_port()
    applied_after_bus_reset = read_runtime_config_applied(link)
    serial = find_serial_channel(link)
    read_after_bus_reset = read_configuration(link, serial)

    # 3. Repeat the change across a power cycle if the bench has a switch.
    if optional_power_switch is not None:
        write_and_apply_configuration(link, serial, SERIAL_19200)
        power_cycle(link, optional_power_switch)
        applied_after_power_cycle = read_runtime_config_applied(link)
        serial = find_serial_channel(link)
        read_after_power_cycle = read_configuration(link, serial)

    # Checks
    check.equal("CFG-007", read_after_bus_reset, original, "bytes after a USB bus reset")
    check.equal(
        "CFG-026", applied_after_apply, expected_after_apply, "RUNTIME_CONFIG_APPLIED after apply"
    )
    check.equal("CFG-026", applied_after_bus_reset, False, "RUNTIME_CONFIG_APPLIED, bus reset")
    if optional_power_switch is not None:
        check.equal("CFG-007", read_after_power_cycle, original, "bytes after a power cycle")
        check.equal(
            "CFG-026", applied_after_power_cycle, False, "RUNTIME_CONFIG_APPLIED, power cycle"
        )
    skip_when_power_cycle_was_left_out(optional_power_switch)


# TS-WIRE-CFG-010  Channel reset sets RESET_DONE and reads as zero  [Mandatory]
# Covers: CFG-009, CFG-029
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_channel_reset_sets_reset_done_and_reads_as_zero(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    #   CHANNEL_RESET is a write-1 trigger: it reads 0 on every read, the first included.
    #   CHANNEL_RESET_DONE is a status bit: the read that returns 1 clears it.
    serial = default_serial

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x03 (enable, reset) on the Serial channel.
    # 2. Read CHANNEL_CONTROL immediately and again 10 times.
    control_reads = control_reads_after_write(
        link, serial, CONTROL_ENABLE | CONTROL_RESET, count=READS_AFTER_TRIGGER
    )

    # 3. Read CHANNEL_STATUS until bit 4 reads 1 or APPLY_DEADLINE has passed.
    seconds_until_done = wait_for_reset_done(link, serial)

    # Checks
    for position, control in enumerate(control_reads, start=1):
        check.true("CFG-029", not is_set(control, CONTROL_RESET), f"bit 1, read {position}")
    check.at_most("CFG-009", seconds_until_done, APPLY_DEADLINE_S, "seconds until RESET_DONE")


# TS-WIRE-CFG-011  Channel reset keeps identity and other channels  [Mandatory]
# Covers: CFG-030, CFG-031
# Needs: usb-host
@pytest.mark.requires("serial_channel", "several_channels")
def test_channel_reset_keeps_identity_and_other_channels(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    serial = default_serial

    # Steps
    # 1. Read the header of every channel and keep it.
    headers_before = {header.number: header for header in read_channel_headers(link)}
    others = [header for header in headers_before.values() if header.number != serial.number]
    acknowledge_channel_resets(link, others)
    snapshot_before = snapshot_registers(link, others)

    # 2. Write CHANNEL_CONTROL = 0x03 on the Serial channel and read CHANNEL_STATUS until
    #    bit 4 reads 1.
    reset_channel_and_time(link, serial)

    # 3. Read the header of the Serial channel and of every other channel.
    serial_after = {header.number: header for header in read_channel_headers(link)}[serial.number]
    snapshot_after = snapshot_registers(link, others)

    # Checks
    serial_before = headers_before[serial.number]
    check.equal(
        "CFG-031", serial_after.type, serial_before.type, "CHANNEL_TYPE of the Serial channel"
    )
    check.equal("CFG-031", serial_after.number, serial_before.number, "CHANNEL_NUMBER")
    check.equal("CFG-031", serial_after.config_size, serial_before.config_size, "CONFIG_SIZE")
    check.one_of(
        "CFG-031", serial_after.health, HEALTH_VALUES, "HEALTH_STATUS of the Serial channel"
    )
    for name, registers in snapshot_before.items():
        check.equal("CFG-030", snapshot_after[name], registers, f"registers of {name}")


# TS-WIRE-CFG-012  Repeated configuration  [Mandatory]
# Covers: CFG-011
# Needs: usb-host
@pytest.mark.slow
@pytest.mark.requires("serial_channel")
def test_repeated_configuration(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    serial = default_serial
    states = []

    # Steps
    # 1. Repeat 50 times, alternating between 115200 and 9600 baud: write CONFIGURATION_DATA,
    #    apply it and read CHANNEL_STATUS.
    configurations = [SERIAL_115200, SERIAL_9600] * (ALTERNATING_ROUNDS // 2)
    for configuration in configurations:
        write_and_apply_configuration(link, serial, configuration)
        states.append(read_channel_state(link, serial))

    # 2. Read the configuration bytes after the last cycle.
    last_read_back = read_configuration(link, serial)

    # Checks
    for cycle, state in enumerate(states, start=1):
        check.true("CFG-011", state.configuration_valid, f"CONFIGURATION_VALID in cycle {cycle}")
        check.equal("CFG-011", state.health, HEALTH_READY, f"HEALTH_STATUS in cycle {cycle}")
        check.equal("CFG-011", state.error, False, f"CHANNEL_ERROR_INDICATOR in cycle {cycle}")
    check.equal("CFG-011", last_read_back, configurations[-1], "read-back after the last write")


# TS-WIRE-CFG-013  Read-only configuration fields ignore writes  [Mandatory]
# Covers: CFG-033
# Needs: usb-host
@pytest.mark.usefixtures("runtime_configuration")
def test_read_only_configuration_fields_ignore_writes(link: WireInterface, check: Checks) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    fields = read_only_fields(read_channel_list(link))
    if not fields:
        pytest.skip("no listed channel has a read-only configuration field")

    values_before, values_after = {}, {}

    # Steps
    for field in fields:
        # 1. For each listed channel read its read-only configuration fields.
        values_before[field.name] = read_register(link, field.address, field.size)

        # 2. Write 0xFF over each field, write APPLY_CONFIGURATION and read the field again.
        write_register(link, field.address, UNSET_BYTE * field.size)
        apply_configuration_and_settle(link, field.channel)
        values_after[field.name] = read_register(link, field.address, field.size)
    # 3. The runtime_configuration fixture restores all channels.

    # Checks
    for name, value in values_before.items():
        check.equal("CFG-033", values_after[name], value, f"{name} after a write")


# TS-WIRE-CFG-014  Commit is inert without manufacturing mode  [Mandatory]
# Covers: CFG-012
# Needs: usb-host, power-cycle
@pytest.mark.requires("serial_channel", "no_manufacturing_mode")
def test_commit_is_inert_without_manufacturing_mode(
    link: WireInterface, power_switch: PowerSwitch, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   CONFIG_STATUS bit 0 reads 0: the Device has no manufacturing mode.
    serial = default_serial

    # Steps
    # 1. Record the Serial configuration bytes as A. Apply 19200 baud.
    original = read_configuration(link, serial)
    write_and_apply_configuration(link, serial, SERIAL_19200)

    # 2. Write CHANNEL_CONTROL bit 3 = 1 on the Serial channel and CONFIG_CONTROL bit 4 = 1.
    #    Read CONFIG_STATUS and CHANNEL_STATUS.
    commit_channels(link, [serial])
    status_after_commit = read_config_status(link)
    channel_locked_after_commit = read_channel_state(link, serial).configuration_locked

    # 3. Power-cycle the Device and wait for enumeration. Read CONFIG_STATUS and the Serial
    #    configuration bytes.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    status_after_power_cycle = read_config_status(link)
    read_after_power_cycle = read_configuration(link, serial)

    # Checks
    for when, status in {
        "after the commit": status_after_commit,
        "after the power cycle": status_after_power_cycle,
    }.items():
        check.true(
            "CFG-012", not is_set(status, MANUF_CONFIG_LOCKED), f"MANUF_CONFIG_LOCKED {when}"
        )
        check.true("CFG-012", not is_set(status, MANUF_CONFIG_VALID), f"MANUF_CONFIG_VALID {when}")
    check.equal("CFG-012", channel_locked_after_commit, False, "CONFIGURATION_LOCKED")
    check.equal("CFG-012", read_after_power_cycle, original, "bytes after the power cycle")


# TS-WIRE-CFG-015  CLEAR_CHANNEL_ERROR reads zero after the write  [Mandatory]
# Covers: CFG-028
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_clear_channel_error_reads_zero_after_the_write(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.
    serial = default_serial

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x11 on a channel. Read CHANNEL_CONTROL.
    write_channel_control(link, serial, CONTROL_ENABLE | CONTROL_CLEAR_ERROR)
    control_after_write = read_channel_control(link, serial)

    # Checks
    check.true(
        "CFG-028", not is_set(control_after_write, CONTROL_CLEAR_ERROR), "CHANNEL_CONTROL bit 4"
    )


# TS-WIRE-CFG-016  Channel reset reapplies the persistent configuration  [Recommended]
# Covers: CFG-061
# Needs: usb-host, power-cycle
@pytest.mark.requires("serial_channel")
def test_channel_reset_reapplies_the_persistent_configuration(
    link: WireInterface, power_switch: PowerSwitch, runtime_configuration: None, check: Checks
) -> None:
    # Setup
    #   Every listed channel is enabled with its default configuration.

    # Steps
    # 1. Power-cycle the Device. Record the Serial configuration bytes as A.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    persistent = read_configuration(link, serial)

    # 2. Apply 19200 baud as a runtime change.
    write_and_apply_configuration(link, serial, SERIAL_19200)

    # 3. Write CHANNEL_CONTROL = 0x03 and read CHANNEL_STATUS until bit 4 reads 1. Read the
    #    configuration bytes and CHANNEL_STATUS.
    reset_channel_and_time(link, serial)
    read_after_reset = read_configuration(link, serial)
    state_after_reset = read_channel_state(link, serial)

    # Checks
    check.equal("CFG-061", read_after_reset, persistent, "configuration bytes after the reset")
    check.equal("CFG-061", state_after_reset.configuration_valid, True, "CONFIGURATION_VALID")
