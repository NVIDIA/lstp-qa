# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: bus recovery, automatic recovery and manual bus override.

Test spec: TS-WIRE-I2CC-034, 035, 036, 037, 038, 039, 040, 041, 049.

Bus recovery (OBMF-ICP 1.0.0 Table 69, Errata 1 issue 9): the Host writes 1 to
TRIGGER_BUS_RECOVERY, the Device clocks SCL nine times at no more than 100 kHz and reports
BUS_RECOVERY_SUCCESS (status bit 3) or BUS_RECOVERY_FAILED (bit 2).  The status bits are sticky:
CLEAR_STATUS (control bit 3) clears them.  The fixture's ``hold_sda_low(recoverable=True)`` is a
target that lets go of SDA after the ninth clock; ``recoverable=False`` is a line nothing frees.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cDevice, I2cSettings
from utils.obmf.i2c import BUS_BUSY, BUS_TIMEOUT, I2cControllerChannel, i2c_read
from utils.obmf.i2c_memory import EEPROM_PATTERN, MEMORY_ADDRESS, point_at
from utils.obmf.i2c_registers import (
    CONTROL_AUTO_BUS_RECOVERY_ENABLE,
    CONTROL_SCL_OVERRIDE_ENABLE,
    CONTROL_SCL_STATE,
    CONTROL_SDA_OVERRIDE_ENABLE,
    CONTROL_SDA_STATE,
    CONTROL_TRIGGER_BUS_RECOVERY,
    STATUS_BUS_RECOVERY_FAILED,
    STATUS_BUS_RECOVERY_SUCCESS,
    clear_i2c_status,
    configure_i2c,
    read_i2c_control,
    read_i2c_status,
    set_control_bits,
    trigger_bus_recovery,
    wait_for_recovery_result,
    wait_for_recovery_to_end,
    write_i2c_control,
)
from utils.obmf.messages import Status
from utils.params import APPLY_DEADLINE_S
from utils.stimulus import I2cAnalyser, I2cFixture
from utils.usb.usb import WireInterface

TIMEOUT_MS = 10  # SDA low timeout of the cases that need the Device to give up quickly
MAX_RECOVERY_KHZ = 100
RECOVERY_PULSES = 9


def failed(status: int) -> bool:
    return bool(status & STATUS_BUS_RECOVERY_FAILED)


def succeeded(status: int) -> bool:
    return bool(status & STATUS_BUS_RECOVERY_SUCCESS)


# TS-WIRE-I2CC-034  Bus recovery frees SDA  [Mandatory when present]
# Covers: I2CC-013, I2CC-067
# Run: manual
# Needs: usb-host, i2c-fixture, i2c-analyser
@pytest.mark.requires("bus_recovery")
def test_bus_recovery_frees_sda(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    bus_timeouts_set: int,
    i2c_fixture: I2cFixture,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus and frees SDA after
    #   the ninth clock.  A read with SDA held low returns the timeout status.
    point_at(link, i2c, memory, 0)

    # Steps
    # 1. Make the fixture hold SDA low. Write 1 to I2C_CONTROLLER_CONTROL bit 2
    #    (TRIGGER_BUS_RECOVERY) and record SCL on the bus.
    i2c_fixture.hold_sda_low(recoverable=True)
    i2c_analyser.clear()
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_result(link, i2c)
    pulses = i2c_analyser.clock_pulses()

    # 2. Read I2C_CONTROLLER_STATUS and the SDA level. Send command 0 to 0x50 with Read Length 2.
    status = read_i2c_status(link, i2c)
    sda_is_high = i2c_analyser.sda_is_high()
    read = i2c_read(link, i2c, MEMORY_ADDRESS, 2)

    # Checks
    check.true("I2CC-013", succeeded(status), "BUS_RECOVERY_SUCCESS (status bit 3)")
    check.true("I2CC-013", not failed(status), "BUS_RECOVERY_FAILED (status bit 2) is 0")
    check.true("I2CC-013", sda_is_high, "SDA is high")
    check.equal("I2CC-013", read.status, Status.SUCCESS, "status of the read")
    check.equal("I2CC-013", read.data, EEPROM_PATTERN[:2], "data of the read")
    check.equal("I2CC-067", pulses.count, RECOVERY_PULSES, "SCL pulses after the trigger")
    check.at_most("I2CC-067", pulses.khz, MAX_RECOVERY_KHZ, "frequency of the pulses in kHz")


# TS-WIRE-I2CC-035  Recovery failure is reported  [Mandatory when present]
# Covers: I2CC-059
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_recovery")
@pytest.mark.usefixtures("memory")
def test_recovery_failure_is_reported(
    link: WireInterface,
    i2c: I2cControllerChannel,
    bus_timeouts_set: int,
    i2c_fixture: I2cFixture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture holds SDA low for good.
    i2c_fixture.hold_sda_low(recoverable=False)

    # Steps
    # 1. Write 1 to TRIGGER_BUS_RECOVERY. Read I2C_CONTROLLER_STATUS.
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_result(link, i2c)
    status = read_i2c_status(link, i2c)

    # 2. Send command 0 to 0x50 with Read Length 1.
    read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    check.true("I2CC-059", failed(status), "BUS_RECOVERY_FAILED (status bit 2)")
    check.true("I2CC-059", not succeeded(status), "BUS_RECOVERY_SUCCESS (status bit 3) is 0")
    check.equal("I2CC-059", read.status, bus_timeouts_set, "status of the read")


# TS-WIRE-I2CC-036  Last recovery outcome replaces the previous one  [Mandatory when present]
# Covers: I2CC-060
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_recovery")
@pytest.mark.usefixtures("memory")
def test_last_recovery_outcome_replaces_the_previous_one(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   The result bits are not cleared between the attempts, so the test waits for the end of
    #   each attempt through TRIGGER_BUS_RECOVERY, which reads 0 once it has run.
    statuses = []

    # Steps
    # 1. Hold SDA low for good and trigger a recovery. Read I2C_CONTROLLER_STATUS.
    i2c_fixture.hold_sda_low(recoverable=False)
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_to_end(link, i2c)
    statuses.append(read_i2c_status(link, i2c))
    i2c_fixture.release_sda()

    # 2. Make the fixture free SDA after the ninth clock and trigger a recovery. Read the status.
    i2c_fixture.hold_sda_low(recoverable=True)
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_to_end(link, i2c)
    statuses.append(read_i2c_status(link, i2c))
    i2c_fixture.release_sda()

    # 3. Hold SDA low for good again and trigger a recovery. Read the status.
    i2c_fixture.hold_sda_low(recoverable=False)
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_to_end(link, i2c)
    statuses.append(read_i2c_status(link, i2c))

    # Checks
    outcomes = [
        ("failed" if failed(s) else "") + ("successful" if succeeded(s) else "") for s in statuses
    ]
    check.equal(
        "I2CC-060",
        outcomes,
        ["failed", "successful", "failed"],
        "recovery outcome after each attempt",
    )


# TS-WIRE-I2CC-037  CLEAR_STATUS clears the recovery status bits  [Mandatory when present]
# Covers: I2CC-028
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_recovery")
@pytest.mark.usefixtures("memory")
def test_clear_status_clears_the_recovery_status_bits(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.

    # Steps
    # 1. Make the fixture free SDA after the ninth clock, trigger a recovery, write 1 to
    #    I2C_CONTROLLER_CONTROL bit 3 (CLEAR_STATUS), read the status.
    i2c_fixture.hold_sda_low(recoverable=True)
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_result(link, i2c)
    clear_i2c_status(link, i2c)
    status_after_success = read_i2c_status(link, i2c)
    i2c_fixture.release_sda()

    # 2. Hold SDA low for good, trigger a recovery, write 1 to bit 3, read the status.
    i2c_fixture.hold_sda_low(recoverable=False)
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_result(link, i2c)
    clear_i2c_status(link, i2c)
    status_after_failure = read_i2c_status(link, i2c)

    # Checks
    check.true(
        "I2CC-028", not succeeded(status_after_success), "status bit 3 after the first clear"
    )
    check.true("I2CC-028", not failed(status_after_failure), "status bit 2 after the second clear")


# TS-WIRE-I2CC-038  Automatic bus recovery starts without a request  [Mandatory when present]
# Covers: I2CC-014
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("auto_bus_recovery", "bus_timeouts")
def test_automatic_bus_recovery_starts_without_a_request(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_fixture: I2cFixture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   SDA_LOW_TIMEOUT_MS is written as 10 and applied.  AUTO_BUS_RECOVERY_ENABLE (control bit 4)
    #   is set.
    configure_i2c(link, i2c, sda_timeout_ms=TIMEOUT_MS)
    set_control_bits(link, i2c, CONTROL_AUTO_BUS_RECOVERY_ENABLE)
    point_at(link, i2c, memory, 0)

    # Steps
    # 1. Make the fixture hold SDA low and free it after the ninth clock.
    i2c_fixture.hold_sda_low(recoverable=True)

    # 2. Send command 0 to 0x50 with Read Length 1. Do not write TRIGGER_BUS_RECOVERY.
    first_read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # 3. Read I2C_CONTROLLER_STATUS until bit 2 or bit 3 is set or APPLY_DEADLINE pass.
    #    Send command 0 again.
    seconds_to_result = wait_for_recovery_result(link, i2c)
    second_read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    check.equal("I2CC-014", first_read.status, BUS_TIMEOUT, "status of the first read")
    check.at_most(
        "I2CC-014", seconds_to_result, APPLY_DEADLINE_S, "seconds until status bit 2 or 3 is set"
    )
    check.equal("I2CC-014", second_read.status, Status.SUCCESS, "status of the second read")


# TS-WIRE-I2CC-039  No automatic recovery while it is disabled  [Mandatory when present]
# Covers: I2CC-039
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("auto_bus_recovery", "bus_timeouts")
@pytest.mark.usefixtures("memory")
def test_no_automatic_recovery_while_it_is_disabled(
    link: WireInterface,
    i2c: I2cControllerChannel,
    i2c_settings: I2cSettings,
    i2c_fixture: I2cFixture,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   SDA_LOW_TIMEOUT_MS is written as 10 and applied.  AUTO_BUS_RECOVERY_ENABLE stays at 0.
    configure_i2c(link, i2c, sda_timeout_ms=TIMEOUT_MS)
    clear_i2c_status(link, i2c)

    # Steps
    # 1. Make the fixture hold SDA low. Send command 0 to 0x50 with Read Length 1, twice.
    #    Read I2C_CONTROLLER_STATUS.
    i2c_fixture.hold_sda_low(recoverable=True)
    reads = [i2c_read(link, i2c, MEMORY_ADDRESS, 1) for _ in range(2)]
    status = read_i2c_status(link, i2c)

    # 2. Write 1 to TRIGGER_BUS_RECOVERY when the Device supports it. Read the status.
    sda_high_after_trigger = None
    if i2c_settings.bus_recovery:
        trigger_bus_recovery(link, i2c)
        wait_for_recovery_result(link, i2c)
        sda_high_after_trigger = i2c_analyser.sda_is_high()

    # Checks
    for number, read in enumerate(reads, start=1):
        check.equal("I2CC-039", read.status, BUS_TIMEOUT, f"status of read {number}")
    check.equal(
        "I2CC-039",
        status & (STATUS_BUS_RECOVERY_FAILED | STATUS_BUS_RECOVERY_SUCCESS),
        0,
        "status bits 2 and 3",
    )
    if sda_high_after_trigger is not None:
        check.true("I2CC-039", sda_high_after_trigger, "SDA is high after the trigger")


# TS-WIRE-I2CC-040  Manual override drives SDA and SCL  [Mandatory when present]
# Covers: I2CC-015, I2CC-062
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.requires("bus_override")
@pytest.mark.usefixtures("memory")
def test_manual_override_drives_sda_and_scl(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    runs = {
        "SDA": (
            "I2CC-015",
            CONTROL_SDA_OVERRIDE_ENABLE,
            CONTROL_SDA_STATE,
            i2c_analyser.sda_is_high,
        ),
        "SCL": (
            "I2CC-062",
            CONTROL_SCL_OVERRIDE_ENABLE,
            CONTROL_SCL_STATE,
            i2c_analyser.scl_is_high,
        ),
    }
    for line, (requirement, enable, state, line_is_high) in runs.items():
        # Steps
        # 1. Write I2C_CONTROLLER_CONTROL with SDA_OVERRIDE_ENABLE 1 and SDA_STATE 0.
        #    Send command 0 to 0x50 with Read Length 1. Write SDA_STATE 1 and send it again.
        # 2. Repeat with SCL_OVERRIDE_ENABLE and SCL_STATE in place of the SDA bits.
        write_i2c_control(link, i2c, enable)
        low_level_is_high = line_is_high()
        read_while_low = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
        write_i2c_control(link, i2c, enable | state)
        released_level_is_high = line_is_high()
        read_while_released = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
        write_i2c_control(link, i2c, CONTROL_SDA_STATE | CONTROL_SCL_STATE)

        # Checks
        check.true(requirement, not low_level_is_high, f"{line} is low with {line}_STATE 0")
        check.one_of(
            requirement,
            read_while_low.status,
            (BUS_BUSY, BUS_TIMEOUT),
            f"status of the read with {line}_STATE 0",
        )
        check.true(requirement, released_level_is_high, f"{line} is released with {line}_STATE 1")
        check.equal(
            requirement,
            read_while_released.status,
            Status.SUCCESS,
            f"status of the read with {line}_STATE 1",
        )


# TS-WIRE-I2CC-041  Override state is ignored while disabled  [Mandatory when present]
# Covers: I2CC-063
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.requires("bus_override")
def test_override_state_is_ignored_while_disabled(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    point_at(link, i2c, memory, 0)

    # Steps
    # 1. With both override enables at 0, write SDA_STATE 0 and SCL_STATE 0.
    write_i2c_control(link, i2c, 0x00)

    # 2. Read both line levels. Send command 0 to 0x50 with Read Length 1.
    sda_is_high, scl_is_high = i2c_analyser.sda_is_high(), i2c_analyser.scl_is_high()
    read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    check.true("I2CC-063", sda_is_high, "SDA is high")
    check.true("I2CC-063", scl_is_high, "SCL is high")
    check.equal("I2CC-063", read.status, Status.SUCCESS, "status of the read")
    check.equal("I2CC-063", read.data, EEPROM_PATTERN[:1], "data of the read")


# TS-WIRE-I2CC-049  TRIGGER_BUS_RECOVERY reads back as 0  [Recommended]
# Covers: I2CC-061
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_recovery")
def test_trigger_bus_recovery_reads_back_as_0(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).
    #   The i2c-fixture is connected to the bus.
    i2c_fixture.hold_sda_low(recoverable=True)

    # Steps
    # 1. Write 1 to TRIGGER_BUS_RECOVERY and wait until I2C_CONTROLLER_STATUS bit 2 or bit 3 is
    #    set or APPLY_DEADLINE pass.
    trigger_bus_recovery(link, i2c)
    wait_for_recovery_result(link, i2c)

    # 2. Read I2C_CONTROLLER_CONTROL.
    control = read_i2c_control(link, i2c)

    # Checks
    check.equal(
        "I2CC-061", control & CONTROL_TRIGGER_BUS_RECOVERY, 0, "TRIGGER_BUS_RECOVERY (bit 2)"
    )
