# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: storing and locking the manufacturing configuration (the commit) and what it protects.

Test spec: TS-WIRE-CFG-023 to 037, 039 and 040.

**These tests lock the Device, and a lock cannot be undone.**  The program assumes a Device with
no way back into manufacturing mode once MANUF_CONFIG_LOCKED is 1 (decision 2026-11-26).  Every
test carries `manufacturing_lock_allowed`, so it runs on the simulator or with
`--allow-manufacturing-lock` and skips everywhere else, and `unlocked_device`, so it skips on
a unit that an earlier test has locked.  `unlocked_device` reads MANUF_CONFIG_LOCKED, which
needs Channel 0 and every channel locked, so a unit that was locked in part passes it.  The tests
that start from "nothing is committed" also carry `NOTHING_COMMITTED`, which skips on such a
unit.  The simulator builds a new Device for every test, so there every test starts unlocked.
On a real unit a case that commits uses the unit up: run them for a release, one such
case per unit that can be thrown away.  A test cannot put a lock back, so none of them tries.
The tests that only store an image without locking it (034 to 037) put the original image back.

Errata 1 issue 7 makes the commit a global trigger in CONFIG_CONTROL bit 4
(MANUF_CONFIG_LOCK_COMMIT).  CONFIG_CONTROL bit 3 (MANUF_CONFIG_LOCK_REQUEST) now only selects
Channel 0, the way CHANNEL_CONTROL bit 3 selects a channel, and it reads 1 until the commit.
MANUF_CONFIG_LOCKED needs Channel 0 and every channel locked.

"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    CONFIGURATION_LOCKED,
    CONTROL_LOCK_REQUEST,
    MANUF_CONFIG_LOCK_COMMIT,
    MANUF_CONFIG_LOCK_REQUEST,
    MANUF_CONFIG_LOCKED,
    RUNTIME_CONFIG_SUPPORTED,
    read_channel_list,
    write_default_configuration,
)
from utils.obmf.configuration import (
    MANUF_CONFIG_VALID,
    RUNTIME_CONFIG_APPLIED,
    SERIAL_9600,
    SERIAL_19200,
    SERIAL_SPEED_ZERO,
    apply_channel0_configuration_and_persist,
    apply_configuration_and_settle,
    commit_channels,
    commit_every_channel,
    commit_selected_channels,
    is_set,
    read_channel_control,
    read_channel_state,
    read_configuration,
    read_every_configuration,
    read_gpio_entry,
    request_persist_on_apply,
    select_channel0_for_commit,
    select_for_commit,
    set_runtime_config_disable,
    unused_gpio_index,
    with_gpio_index,
    write_and_apply_configuration,
    write_gpio_entry,
)
from utils.obmf.discovery import (
    apply_channel0_configuration,
    pad_device_name,
    power_cycle,
    read_config_control,
    read_config_status,
    read_device_name,
    write_device_name,
)
from utils.obmf.gpio import find_gpio_channel
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

OBMF_QA_NAME = pad_device_name(b"OBMF-QA-NAME")
PERSIST_ON_APPLY_BIT = 1 << 1
COMMIT_REQUIREMENTS = ("serial_channel", "manufacturing_lock_allowed", "unlocked_device")
# Skips when an earlier commit left anything locked or MANUF_CONFIG_VALID set (see the docstring).
NOTHING_COMMITTED = pytest.mark.usefixtures("uncommitted_device")


def locked_channels(link: WireInterface) -> dict[int, bool]:
    """CONFIGURATION_LOCKED of every listed channel, by channel number."""
    return {
        c.number: read_channel_state(link, c).configuration_locked for c in read_channel_list(link)
    }


# TS-WIRE-CFG-023  Lock selection bits  [Mandatory when present]
# Covers: CFG-034, CFG-035, CFG-036
# Needs: usb-host
@pytest.mark.requires(*COMMIT_REQUIREMENTS, "several_channels")
def test_lock_selection_bits(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.
    serial = find_serial_channel(link)
    others = [channel for channel in read_channel_list(link) if channel.number != serial.number]

    # Steps
    # 1. Write CHANNEL_CONTROL bit 3 = 1 on one channel. Perform 10 reads of Channel 0 and one
    #    apply on another channel. Read CHANNEL_CONTROL of the selected channel.
    select_for_commit(link, [serial])
    selection_reads = []
    for _ in range(10):
        read_config_status(link)
        selection_reads.append(read_channel_control(link, serial) & CONTROL_LOCK_REQUEST)
    apply_configuration_and_settle(link, others[0])
    selection_reads.append(read_channel_control(link, serial) & CONTROL_LOCK_REQUEST)

    # 2. Write CONFIG_CONTROL bit 4 = 1 (the global commit). Read CONFIG_CONTROL immediately and
    #    10 more times.
    commit_selected_channels(link)
    commit_bit_reads = [read_config_control(link) & MANUF_CONFIG_LOCK_COMMIT for _ in range(11)]

    # 3. Read CHANNEL_CONTROL of every channel.
    selections_after_commit = {
        channel.number: read_channel_control(link, channel) & CONTROL_LOCK_REQUEST
        for channel in read_channel_list(link)
    }

    # Checks
    check.equal("CFG-035", set(selection_reads), {CONTROL_LOCK_REQUEST}, "bit 3 before the commit")
    check.equal("CFG-034", set(commit_bit_reads), {0}, "CONFIG_CONTROL bit 4, 11 reads")
    check.equal("CFG-036", set(selections_after_commit.values()), {0}, "bit 3 after the commit")


# TS-WIRE-CFG-024  Commit locks the selected channel  [Mandatory when present]
# Covers: CFG-013, CFG-037
# Needs: usb-host
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_commit_locks_the_selected_channel(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked. MANUF_CONFIG_VALID reads 0.
    write_default_configuration(link)
    serial = find_serial_channel(link)

    # Steps
    # 1. Apply 19200 baud on the Serial channel. Write CHANNEL_CONTROL = 0x09 (enable, lock
    #    request) on it.
    write_and_apply_configuration(link, serial, SERIAL_19200)
    select_for_commit(link, [serial])

    # 2. Write CONFIG_CONTROL bit 4 = 1. Read the header of every channel and CONFIG_STATUS.
    commit_selected_channels(link)
    locked = locked_channels(link)
    status_after_commit = read_config_status(link)
    manufacturing_valid = status_after_commit & MANUF_CONFIG_VALID

    # Checks
    check.equal(
        "CFG-013", locked[serial.number], True, "CONFIGURATION_LOCKED of the Serial channel"
    )
    others_locked = [
        number for number, is_locked in locked.items() if number != serial.number and is_locked
    ]
    check.equal("CFG-013", others_locked, [], "other channels that report CONFIGURATION_LOCKED")
    check.equal(
        "CFG-013",
        status_after_commit & CONFIGURATION_LOCKED,
        0,
        "CONFIGURATION_LOCKED of Channel 0, which was not selected",
    )
    check.equal("CFG-037", manufacturing_valid, MANUF_CONFIG_VALID, "MANUF_CONFIG_VALID")


# TS-WIRE-CFG-025  Commit with nothing selected locks nothing  [Mandatory when present]
# Covers: CFG-038
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_commit_with_nothing_selected_locks_nothing(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode. Neither Channel 0 nor a channel is locked or
    #   selected.
    channels = read_channel_list(link)

    # Steps
    # 1. Record the configuration data of every channel.
    data_before = read_every_configuration(link, channels)

    # 2. Write CONFIG_CONTROL bit 4 = 1. Read CONFIG_STATUS and the header of every channel.
    commit_selected_channels(link)
    status_after_commit = read_config_status(link)
    locked_after_commit = locked_channels(link)

    # 3. Power-cycle the Device and wait for enumeration. Read the configuration data of every
    #    channel.
    power_cycle(link, power_switch)
    data_after = read_every_configuration(link, read_channel_list(link))

    # Checks
    check.true(
        "CFG-038", not is_set(status_after_commit, MANUF_CONFIG_LOCKED), "MANUF_CONFIG_LOCKED"
    )
    check.true("CFG-038", not is_set(status_after_commit, MANUF_CONFIG_VALID), "MANUF_CONFIG_VALID")
    check.equal("CFG-038", any(locked_after_commit.values()), False, "any CONFIGURATION_LOCKED")
    check.equal("CFG-038", data_after, data_before, "configuration data after the power cycle")


# TS-WIRE-CFG-026  Global lock follows the last item  [Mandatory when present]
# Covers: CFG-014, CFG-039
# Needs: usb-host
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_global_lock_follows_the_last_item(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.  Errata 1 issue 7: Channel 0
    #   counts as an item next to the channels.
    channels = read_channel_list(link)
    all_but_one, last = channels[:-1], channels[-1]

    # Steps
    # 1. Select every channel except one, leave Channel 0 unselected, and commit.
    #    Read CONFIG_STATUS.
    commit_channels(link, all_but_one)
    status_with_channel0_open = read_config_status(link)

    # 2. Select Channel 0 and commit. Read CONFIG_STATUS.
    select_channel0_for_commit(link)
    commit_selected_channels(link)
    status_with_one_channel_open = read_config_status(link)

    # 3. Select the remaining channel and commit. Read CONFIG_STATUS.
    commit_channels(link, [last])
    status_with_all_locked = read_config_status(link)

    # Checks
    check.equal(
        "CFG-039",
        status_with_channel0_open & MANUF_CONFIG_LOCKED,
        0,
        "MANUF_CONFIG_LOCKED, Channel 0 and one channel open",
    )
    check.equal(
        "CFG-039",
        status_with_one_channel_open & MANUF_CONFIG_LOCKED,
        0,
        "MANUF_CONFIG_LOCKED, one channel open",
    )
    check.equal(
        "CFG-014",
        status_with_all_locked & MANUF_CONFIG_LOCKED,
        MANUF_CONFIG_LOCKED,
        "MANUF_CONFIG_LOCKED, everything committed",
    )
    check.equal(
        "CFG-014",
        status_with_all_locked & MANUF_CONFIG_VALID,
        MANUF_CONFIG_VALID,
        "MANUF_CONFIG_VALID, everything committed",
    )


# TS-WIRE-CFG-027  Partial lock  [Mandatory when present]
# Covers: CFG-017, CFG-044
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS, "gpio_channel")
def test_partial_lock(link: WireInterface, power_switch: PowerSwitch, check: Checks) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked. It lists a Serial and a GPIO
    #   channel.
    serial = find_serial_channel(link)
    gpio = find_gpio_channel(link)
    gpio_before = read_configuration(link, gpio)

    # Steps
    # 1. Record the GPIO configuration data as G0. Apply 19200 baud on the Serial channel and a
    #    changed GPIO_INDEX on the GPIO channel. Select Serial only and commit.
    write_and_apply_configuration(link, serial, SERIAL_19200)
    apply_changed_gpio_index(link, gpio)
    commit_channels(link, [serial])

    # 2. Power-cycle the Device and wait for enumeration. Read both configuration areas and
    #    CHANNEL_STATUS of both channels.
    power_cycle(link, power_switch)
    serial, gpio = find_serial_channel(link), find_gpio_channel(link)
    serial_after_first_commit = read_configuration(link, serial)
    gpio_after_first_commit = read_configuration(link, gpio)
    gpio_locked_after_first_commit = read_channel_state(link, gpio).configuration_locked

    # 3. Apply the changed GPIO configuration again, select GPIO and commit. Power-cycle the
    #    Device. Read both configuration areas and both CHANNEL_STATUS values.
    apply_changed_gpio_index(link, gpio)
    changed_gpio = read_configuration(link, gpio)
    commit_channels(link, [gpio])
    power_cycle(link, power_switch)
    serial, gpio = find_serial_channel(link), find_gpio_channel(link)
    serial_after_second_commit = read_configuration(link, serial)
    gpio_after_second_commit = read_configuration(link, gpio)
    gpio_locked_after_second_commit = read_channel_state(link, gpio).configuration_locked

    # Checks
    check.equal("CFG-017", serial_after_first_commit, SERIAL_19200, "Serial after the first commit")
    check.equal("CFG-017", gpio_after_first_commit, gpio_before, "GPIO after the first commit")
    check.equal("CFG-017", gpio_locked_after_first_commit, False, "GPIO CONFIGURATION_LOCKED")
    check.equal("CFG-044", gpio_locked_after_second_commit, True, "GPIO CONFIGURATION_LOCKED")
    check.equal("CFG-044", gpio_after_second_commit, changed_gpio, "GPIO after the second commit")
    check.equal(
        "CFG-044", serial_after_second_commit, SERIAL_19200, "Serial after the second commit"
    )


# TS-WIRE-CFG-028  Committed configuration survives a power cycle  [Mandatory when present]
# Covers: CFG-015, CFG-041, CFG-042
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_committed_configuration_survives_a_power_cycle(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.
    serial = find_serial_channel(link)

    # Steps
    # 1. Apply 19200 baud on the Serial channel, select it and commit it. Read CONFIG_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_19200)
    commit_channels(link, [serial])

    # 2. Power-cycle the Device and wait for enumeration. Read CONFIG_SIZE bytes of the Serial
    #    CONFIGURATION_DATA, CHANNEL_STATUS and CONFIG_STATUS.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    serial_after_first_cycle = read_configuration(link, serial)
    serial_locked = read_channel_state(link, serial).configuration_locked
    status_after_first_cycle = read_config_status(link)

    # 3. Select every other channel and Channel 0, commit, power-cycle again and read
    #    CONFIG_STATUS.
    others = [channel for channel in read_channel_list(link) if channel.number != serial.number]
    commit_channels(link, others, channel0=True)
    power_cycle(link, power_switch)
    status_after_second_cycle = read_config_status(link)

    # Checks
    check.equal("CFG-015", serial_after_first_cycle, SERIAL_19200, "Serial bytes after the cycle")
    check.equal("CFG-041", serial_locked, True, "CONFIGURATION_LOCKED of the Serial channel")
    check.equal(
        "CFG-041",
        status_after_first_cycle & MANUF_CONFIG_VALID,
        MANUF_CONFIG_VALID,
        "MANUF_CONFIG_VALID",
    )
    check.equal(
        "CFG-042",
        status_after_second_cycle & MANUF_CONFIG_LOCKED,
        MANUF_CONFIG_LOCKED,
        "MANUF_CONFIG_LOCKED",
    )
    check.equal(
        "CFG-042",
        status_after_second_cycle & MANUF_CONFIG_VALID,
        MANUF_CONFIG_VALID,
        "MANUF_CONFIG_VALID",
    )


# TS-WIRE-CFG-029  Commit stores the Channel 0 configuration  [Mandatory when present]
# Covers: CFG-050, CFG-059
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_commit_stores_the_channel0_configuration(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.

    # Steps
    # 1. Write OBMF-QA-NAME (NUL-padded to 32 bytes) at 0x06 and write CONFIG_CONTROL bit 2 = 1.
    #    Write CONFIG_CONTROL bit 0 = 1 (RUNTIME_CONFIG_DISABLE).
    write_device_name(link, OBMF_QA_NAME)
    apply_channel0_configuration(link)
    set_runtime_config_disable(link, True)

    # 2. Select Channel 0 with CONFIG_CONTROL bit 3 = 1 (keeping bit 0 = 1) and write
    #    CONFIG_CONTROL bit 4 = 1.
    select_channel0_for_commit(link, runtime_config_disable=True)
    commit_selected_channels(link)

    # 3. Power-cycle the Device and wait for enumeration. Read 32 bytes at 0x06 and CONFIG_STATUS.
    power_cycle(link, power_switch)
    name_after_cycle = read_device_name(link)
    status_after_cycle = read_config_status(link)

    # Checks
    check.equal("CFG-059", name_after_cycle, OBMF_QA_NAME, "OBMF_DEVICE_NAME after the cycle")
    check.equal(
        "CFG-050",
        status_after_cycle & RUNTIME_CONFIG_SUPPORTED,
        0,
        "CONFIG_STATUS bit 2 after the cycle, RUNTIME_CONFIG_DISABLE having been committed",
    )


# TS-WIRE-CFG-030  Locked image cannot be changed  [Mandatory when present]
# Covers: CFG-016, CFG-057
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_locked_image_cannot_be_changed(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   Channel 0 and every channel are committed with the Serial channel at 19200 baud and with
    #   RUNTIME_CONFIG_DISABLE 0.
    serial = find_serial_channel(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    commit_every_channel(link)

    # Steps
    # 1. Write 9600 baud on the Serial channel, apply it, select the channel and write
    #    CONFIG_CONTROL bit 4 = 1.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    commit_channels(link, [serial])

    # 2. Power-cycle the Device and read the Serial configuration bytes.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    read_after_commit = read_configuration(link, serial)

    # 3. Write CONFIG_CONTROL bit 1 = 1. Apply 9600 baud. Power-cycle the Device and read the
    #    bytes.
    request_persist_on_apply(link)
    write_and_apply_configuration(link, serial, SERIAL_9600)
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    read_after_persist = read_configuration(link, serial)

    # Checks
    check.equal("CFG-016", read_after_commit, SERIAL_19200, "bytes after the second commit")
    check.equal("CFG-057", read_after_persist, SERIAL_19200, "bytes after persist on apply")


# TS-WIRE-CFG-031  Persist on apply keeps a locked channel image  [Mandatory when present]
# Covers: CFG-058
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_persist_on_apply_keeps_a_locked_channel_image(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   Only the Serial channel is committed, at 19200 baud. MANUF_CONFIG_LOCKED reads 0.
    serial = find_serial_channel(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    commit_channels(link, [serial])

    # Steps
    # 1. Write CONFIG_CONTROL bit 1 = 1. Apply 9600 baud on the Serial channel.
    request_persist_on_apply(link)
    write_and_apply_configuration(link, serial, SERIAL_9600)

    # 2. Power-cycle the Device and wait for enumeration. Read the Serial configuration bytes.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    read_after_cycle = read_configuration(link, serial)

    # Checks
    check.equal("CFG-058", read_after_cycle, SERIAL_19200, "bytes after the power cycle")


# TS-WIRE-CFG-032  Runtime override after lock  [Mandatory when present]
# Covers: CFG-043
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS, "runtime_config_supported")
def test_runtime_override_after_lock(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   CONFIG_STATUS bit 2 reads 1. Channel 0 and every channel are committed with the Serial
    #   channel at 19200 baud and with RUNTIME_CONFIG_DISABLE 0.
    serial = find_serial_channel(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    commit_every_channel(link)

    # Steps
    # 1. Write 9600 baud on the Serial channel and apply it. Read CHANNEL_STATUS, CONFIG_STATUS
    #    and the configuration bytes.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    state_after_override = read_channel_state(link, serial)
    runtime_applied_after_override = read_config_status(link) & RUNTIME_CONFIG_APPLIED
    read_after_override = read_configuration(link, serial)

    # 2. Power-cycle the Device and wait for enumeration. Read the configuration bytes.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    read_after_cycle = read_configuration(link, serial)

    # Checks
    check.equal("CFG-043", state_after_override.configuration_valid, True, "CONFIGURATION_VALID")
    check.equal("CFG-043", read_after_override, SERIAL_9600, "bytes after the override")
    check.equal("CFG-043", read_after_cycle, SERIAL_19200, "bytes after the power cycle")
    check.equal(
        "CFG-043",
        runtime_applied_after_override,
        RUNTIME_CONFIG_APPLIED,
        "RUNTIME_CONFIG_APPLIED after an apply to a locked channel",
    )


# TS-WIRE-CFG-033  Runtime configuration disable after lock  [Mandatory when present]
# Covers: CFG-051, CFG-052
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_runtime_config_disable_after_lock(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   Channel 0 and every channel are committed with RUNTIME_CONFIG_DISABLE = 1 (CONFIG_STATUS
    #   bit 2 and CHANNEL_STATUS bit 8 then read 0) and the Serial channel at 19200 baud.  The
    #   Device is then power-cycled, so that RUNTIME_CONFIG_APPLIED starts from its boot value and
    #   not from the apply that set up the image.
    serial = find_serial_channel(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    commit_every_channel(link, runtime_config_disable=True)
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)

    # Steps
    # 1. Read CONFIG_STATUS bit 2 as s.  Write CONFIG_CONTROL bit 0 = s (s = 0: turn the disable
    #    off, which a write of 0 does on an item that accepts it) and read CONFIG_STATUS again.
    supported_before = read_config_status(link) & RUNTIME_CONFIG_SUPPORTED
    set_runtime_config_disable(link, bool(supported_before))
    supported_after_write = read_config_status(link) & RUNTIME_CONFIG_SUPPORTED

    # 2. Write 9600 baud on the Serial channel and apply it. Read the configuration bytes and
    #    CONFIG_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    read_after_apply = read_configuration(link, serial)
    runtime_applied = read_config_status(link) & RUNTIME_CONFIG_APPLIED

    # 3. Read the device name as N0. Write OBMF-QA-NAME at 0x06, write CONFIG_CONTROL bit 2 = 1
    #    and read the name.
    name_before = read_device_name(link)
    write_device_name(link, OBMF_QA_NAME)
    apply_channel0_configuration(link)
    name_after = read_device_name(link)

    # Checks
    check.equal(
        "CFG-051",
        supported_after_write,
        supported_before,
        "CONFIG_STATUS bit 2 after a write to RUNTIME_CONFIG_DISABLE of a locked Channel 0",
    )
    check.equal("CFG-052", read_after_apply, SERIAL_19200, "Serial bytes after the apply")
    check.equal("CFG-052", runtime_applied, 0, "RUNTIME_CONFIG_APPLIED")
    check.equal("CFG-052", name_after, name_before, "device name after the apply")


# TS-WIRE-CFG-034  Persist on apply stores the image  [Mandatory when present]
# Covers: CFG-054, CFG-055
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_persist_on_apply_stores_the_image(
    link: WireInterface,
    power_switch: PowerSwitch,
    persistent_serial: tuple[SerialChannel, bytes],
    check: Checks,
) -> None:
    # Setup
    serial, _ = persistent_serial

    # Steps
    # 1. Write CONFIG_CONTROL bit 1 = 1. Apply 19200 baud on the Serial channel. Read
    #    CONFIG_CONTROL.
    request_persist_on_apply(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    persist_bit_after_apply = read_config_control(link) & PERSIST_ON_APPLY_BIT

    # 2. Apply 9600 baud without setting the bit.
    write_and_apply_configuration(link, serial, SERIAL_9600)

    # 3. Power-cycle the Device and wait for enumeration. Read the Serial configuration bytes
    #    and CHANNEL_STATUS.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link, serial.number)
    read_after_cycle = read_configuration(link, serial)
    locked_after_cycle = read_channel_state(link, serial).configuration_locked

    # Checks
    check.equal("CFG-055", persist_bit_after_apply, 0, "CONFIG_CONTROL bit 1 after the apply")
    check.equal("CFG-055", read_after_cycle, SERIAL_19200, "bytes after the power cycle")
    check.equal("CFG-054", locked_after_cycle, False, "CONFIGURATION_LOCKED after the cycle")


# TS-WIRE-CFG-035  Persist on apply stores the Channel 0 configuration  [Mandatory when present]
# Covers: CFG-063
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_persist_on_apply_stores_the_channel0_configuration(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked. The stored name is replaced, so
    #   the test stores the original name again at the end.

    # Steps
    # 1. Record OBMF_DEVICE_NAME as N. Write OBMF-QA-NAME (NUL-padded to 32 bytes) at 0x06.
    original_name = read_device_name(link)
    try:
        write_device_name(link, OBMF_QA_NAME)

        # 2. Write CONFIG_CONTROL bit 1 = 1, then write CONFIG_CONTROL bit 2 = 1.
        apply_channel0_configuration_and_persist(link)

        # 3. Power-cycle the Device and wait for enumeration. Read 32 bytes at 0x06 and
        #    CONFIG_STATUS.
        power_cycle(link, power_switch)
        name_after_cycle = read_device_name(link)
        locked_after_cycle = read_config_status(link) & MANUF_CONFIG_LOCKED
    finally:
        # 4. Write N at 0x06, write CONFIG_CONTROL bit 1 = 1, then write CONFIG_CONTROL bit 2 = 1.
        write_device_name(link, original_name)
        apply_channel0_configuration_and_persist(link)

    # Checks
    check.equal("CFG-063", name_after_cycle, OBMF_QA_NAME, "OBMF_DEVICE_NAME after the cycle")
    check.equal("CFG-063", locked_after_cycle, 0, "MANUF_CONFIG_LOCKED after the cycle")


# TS-WIRE-CFG-036  Persist on apply clears on reset  [Mandatory when present]
# Covers: CFG-064
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_persist_on_apply_clears_on_reset(
    link: WireInterface,
    power_switch: PowerSwitch,
    persistent_serial: tuple[SerialChannel, bytes],
    check: Checks,
) -> None:
    # Setup
    serial, serial_before = persistent_serial

    # Steps
    # 1. Record the Serial configuration bytes as A (read in Setup). Write CONFIG_CONTROL
    #    bit 1 = 1 and do not apply.
    request_persist_on_apply(link)

    # 2. Power-cycle the Device and wait for enumeration.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link, serial.number)

    # 3. Apply 19200 baud on the Serial channel without setting the bit.
    write_and_apply_configuration(link, serial, SERIAL_19200)

    # 4. Power-cycle the Device and wait for enumeration. Read the Serial configuration
    #    bytes.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link, serial.number)
    serial_after_cycle = read_configuration(link, serial)

    # Checks
    check.equal("CFG-064", serial_after_cycle, serial_before, "Serial bytes after the cycle")


# TS-WIRE-CFG-037  Rejected apply is not saved  [Mandatory when present]
# Covers: CFG-065
# Needs: usb-host, power-cycle
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_rejected_apply_is_not_saved(
    link: WireInterface,
    power_switch: PowerSwitch,
    persistent_serial: tuple[SerialChannel, bytes],
    check: Checks,
) -> None:
    # Setup
    serial, serial_before = persistent_serial

    # Steps
    # 1. Record the Serial configuration bytes as A (read in Setup). Write CONFIG_CONTROL
    #    bit 1 = 1.
    request_persist_on_apply(link)

    # 2. Apply 0 baud (UART_SPEED_HZ = 0), which the channel rejects.
    write_and_apply_configuration(link, serial, SERIAL_SPEED_ZERO)

    # 3. Power-cycle the Device and wait for enumeration. Read the Serial configuration
    #    bytes and CHANNEL_STATUS.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link, serial.number)
    serial_after_cycle = read_configuration(link, serial)
    state_after_cycle = read_channel_state(link, serial)

    # Checks
    check.equal("CFG-065", serial_after_cycle, serial_before, "Serial bytes after the cycle")
    check.equal("CFG-065", state_after_cycle.configuration_valid, True, "CONFIGURATION_VALID")


def apply_changed_gpio_index(link: WireInterface, gpio) -> None:
    """Move the first GPIO entry to a GPIO_INDEX that no entry uses, and apply it."""
    first_entry = read_gpio_entry(link, gpio, 0)
    unused_index = unused_gpio_index(link, gpio)
    write_gpio_entry(link, gpio, 0, with_gpio_index(first_entry, unused_index))
    apply_configuration_and_settle(link, gpio)


# TS-WIRE-CFG-039  Channel 0 lock selection  [Mandatory when present]
# Covers: CFG-066
# Needs: usb-host
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_channel0_lock_selection(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.  This test locks Channel 0 and
    #   cannot undo it.

    # Steps
    # 1. Write CONFIG_CONTROL bit 3 = 1.  Read CONFIG_CONTROL 10 times and CONFIG_STATUS once.
    select_channel0_for_commit(link)
    selection_reads = [read_config_control(link) & MANUF_CONFIG_LOCK_REQUEST for _ in range(10)]
    locked_before_commit = read_config_status(link) & CONFIGURATION_LOCKED

    # 2. Write CONFIG_CONTROL bit 4 = 1.  Read CONFIG_CONTROL.
    commit_selected_channels(link)
    selection_after_commit = read_config_control(link) & MANUF_CONFIG_LOCK_REQUEST

    # Checks
    check.equal(
        "CFG-066", set(selection_reads), {MANUF_CONFIG_LOCK_REQUEST}, "bit 3 before the commit"
    )
    check.equal("CFG-066", locked_before_commit, 0, "CONFIG_STATUS bit 6 before the commit")
    check.equal("CFG-066", selection_after_commit, 0, "bit 3 after the commit")


# TS-WIRE-CFG-040  Commit locks Channel 0  [Mandatory when present]
# Covers: CFG-067
# Needs: usb-host
@NOTHING_COMMITTED
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_commit_locks_channel0(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.  No channel is locked or
    #   selected.  This test locks Channel 0 and cannot undo it.

    # Steps
    # 1. Write CONFIG_CONTROL bit 3 = 1, then CONFIG_CONTROL bit 4 = 1.  Read CONFIG_STATUS.
    select_channel0_for_commit(link)
    commit_selected_channels(link)
    status = read_config_status(link)

    # Checks
    check.equal("CFG-067", status & CONFIGURATION_LOCKED, CONFIGURATION_LOCKED, "bit 6")
    check.equal("CFG-067", status & MANUF_CONFIG_LOCKED, 0, "MANUF_CONFIG_LOCKED, bit 1")
