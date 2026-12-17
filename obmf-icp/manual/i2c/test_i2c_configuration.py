# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: configuration data, capability bits and the control register.

Test spec: TS-WIRE-I2CC-001, 002, 003, 004, 005, 006, 027, 032, 043, 047, 048.

The configuration data is 7 bytes (OBMF-ICP 1.0.0 Table 79 with Errata 1 issue 9): speed code,
options (read-only), glitch filter width, SCL and SDA low timeout, arbitration retries.
``configure_i2c`` writes the fields a test names, keeps the others, and applies.

Only the cases that need equipment are here.
The others are in ``wire/i2c/test_i2c_configuration.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cSettings
from utils.obmf.channel0 import enable_channel
from utils.obmf.configuration import read_channel_state, reset_channel_and_time
from utils.obmf.i2c import I2cControllerChannel, i2c_read
from utils.obmf.i2c_memory import MEMORY_ADDRESS
from utils.obmf.i2c_registers import (
    CONTROL_AUTO_BUS_RECOVERY_ENABLE,
    CONTROL_RESERVED,
    CONTROL_SCL_OVERRIDE_ENABLE,
    CONTROL_SCL_STATE,
    CONTROL_SDA_OVERRIDE_ENABLE,
    CONTROL_SDA_STATE,
    CONTROL_TRIGGER_BUS_RECOVERY,
    OPTION_AUTO_BUS_RECOVERY,
    OPTION_BUS_OVERRIDE,
    OPTION_BUS_RECOVERY,
    SPEED_KHZ,
    STATUS_BUS_RECOVERY_FAILED,
    STATUS_BUS_RECOVERY_SUCCESS,
    STATUS_RESERVED,
    clear_i2c_status,
    configure_i2c,
    read_i2c_configuration,
    read_i2c_control,
    read_i2c_status,
    read_options,
    trigger_bus_recovery,
    wait_for_recovery_result,
    write_i2c_control,
)
from utils.obmf.messages import Status
from utils.stimulus import I2cAnalyser, I2cFixture
from utils.usb.usb import WireInterface

HEALTH_NORMAL = 1  # HEALTH_STATUS of a channel that works
RELEASED = CONTROL_SDA_STATE | CONTROL_SCL_STATE  # both state bits 1, no override enabled


# TS-WIRE-I2CC-002  Speed code sets the SCL clock  [Mandatory when present]
# Covers: I2CC-001
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_speed_code_sets_the_scl_clock(
    link: WireInterface,
    i2c: I2cControllerChannel,
    i2c_settings: I2cSettings,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50
    #   (fixtures `i2c`, `memory`).

    for code in i2c_settings.speed_codes:
        # Steps
        # 1. For each speed code n that the device config lists:
        #    write n to CONFIGURATION_DATA offset 0x00 and set APPLY_CONFIGURATION.
        configure_i2c(link, i2c, speed_code=code)

        # 2. Read CHANNEL_STATUS and offset 0x00.
        state = read_channel_state(link, i2c)
        speed_code_read_back = read_i2c_configuration(link, i2c).speed_code

        # 3. Send command 0 to 0x50 with Read Length 4 and measure SCL on the bus.
        i2c_analyser.clear()
        read = i2c_read(link, i2c, MEMORY_ADDRESS, 4)
        scl_khz = i2c_analyser.scl_khz()

        # Checks
        where = f"speed code {code}"
        check.true("I2CC-001", state.configuration_valid, f"CONFIGURATION_VALID, {where}")
        check.true("I2CC-001", not state.error, f"CHANNEL_ERROR_INDICATOR 0, {where}")
        check.equal("I2CC-001", state.health, HEALTH_NORMAL, f"HEALTH_STATUS, {where}")
        check.equal("I2CC-001", speed_code_read_back, code, f"offset 0x00, {where}")
        check.equal("I2CC-001", read.status, Status.SUCCESS, f"status of the read, {where}")
        check.at_most("I2CC-001", scl_khz, SPEED_KHZ[code], f"SCL in kHz, {where}")


# TS-WIRE-I2CC-005  Unsupported features ignore their control bits  [Mandatory when present]
# Covers: I2CC-064
# Run: manual
# Needs: usb-host, i2c-fixture, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_unsupported_features_ignore_their_control_bits(
    link: WireInterface,
    i2c: I2cControllerChannel,
    i2c_fixture: I2cFixture,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50; the i2c-fixture is
    #   connected to the bus (fixtures `i2c`, `memory`, `i2c_fixture`).
    control_bits_of = {
        OPTION_BUS_RECOVERY: CONTROL_TRIGGER_BUS_RECOVERY,
        OPTION_AUTO_BUS_RECOVERY: CONTROL_AUTO_BUS_RECOVERY_ENABLE,
        OPTION_BUS_OVERRIDE: CONTROL_SDA_OVERRIDE_ENABLE | CONTROL_SCL_OVERRIDE_ENABLE,
    }
    options = read_options(link, i2c)
    unsupported = [option for option in control_bits_of if not options & option]
    if not unsupported:
        pytest.skip("every capability bit reads 1: there is no unsupported feature to run")

    recovery_status_bits = STATUS_BUS_RECOVERY_FAILED | STATUS_BUS_RECOVERY_SUCCESS
    statuses_read = []
    read_with_override_enable = None
    for option in unsupported:
        # Steps
        # 1. For each capability bit that reads 0, write the matching control bit
        #    (the override enables with the state bits at 0). Read I2C_CONTROLLER_STATUS.
        write_i2c_control(link, i2c, control_bits_of[option])
        statuses_read.append(read_i2c_status(link, i2c))

        # 2. Hold SDA low with the fixture and send command 0 to 0x50 with Read Length 1;
        #    release SDA and send it again. Read I2C_CONTROLLER_STATUS after each.
        i2c_fixture.hold_sda_low()
        i2c_read(link, i2c, MEMORY_ADDRESS, 1)
        statuses_read.append(read_i2c_status(link, i2c))
        i2c_fixture.release_sda()
        read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
        statuses_read.append(read_i2c_status(link, i2c))
        if option == OPTION_BUS_OVERRIDE:
            read_with_override_enable = read

        write_i2c_control(link, i2c, RELEASED)
        clear_i2c_status(link, i2c)

    # Checks
    for status in statuses_read:
        check.equal("I2CC-064", status & recovery_status_bits, 0, "status bits 2 and 3")
    check.equal("I2CC-064", i2c_analyser.clock_pulses().count, 0, "recovery pulses on the bus")
    if read_with_override_enable is not None:
        check.equal(
            "I2CC-064",
            read_with_override_enable.status,
            Status.SUCCESS,
            "read with an override enable set",
        )


# TS-WIRE-I2CC-006  Reserved register bits read as 0  [Mandatory when present]
# Covers: I2CC-026, I2CC-027
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.usefixtures("memory")
def test_reserved_register_bits_read_as_0(
    link: WireInterface,
    i2c: I2cControllerChannel,
    i2c_settings: I2cSettings,
    i2c_fixture: I2cFixture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50; the i2c-fixture is
    #   connected to the bus (fixtures `i2c`, `memory`, `i2c_fixture`).

    # Steps
    # 1. Write I2C_CONTROLLER_CONTROL 0x00, then 0x7F, with bit 7 at 0. Read it after each write.
    control_after_each_write = []
    for value in (0x00, 0x7F):
        write_i2c_control(link, i2c, value)
        control_after_each_write.append(read_i2c_control(link, i2c))
    write_i2c_control(link, i2c, RELEASED)

    # 2. Read I2C_CONTROLLER_STATUS after a channel reset, an SDA timeout, an SCL timeout,
    #    a successful recovery and a failed recovery, for every fault the Device supports.
    samples = {}
    reset_channel_and_time(link, i2c)
    enable_channel(link, i2c)
    samples["channel reset"] = read_i2c_status(link, i2c)

    i2c_fixture.hold_sda_low()
    i2c_read(link, i2c, MEMORY_ADDRESS, 1)
    samples["SDA timeout"] = read_i2c_status(link, i2c)
    i2c_fixture.release_sda()

    i2c_fixture.hold_scl_low()
    i2c_read(link, i2c, MEMORY_ADDRESS, 1)
    samples["SCL timeout"] = read_i2c_status(link, i2c)
    i2c_fixture.release_scl()

    if i2c_settings.bus_recovery:
        clear_i2c_status(link, i2c)
        i2c_fixture.hold_sda_low(recoverable=True)
        trigger_bus_recovery(link, i2c)
        wait_for_recovery_result(link, i2c)
        samples["successful recovery"] = read_i2c_status(link, i2c)
        i2c_fixture.release_sda()

        clear_i2c_status(link, i2c)
        i2c_fixture.hold_sda_low(recoverable=False)
        trigger_bus_recovery(link, i2c)
        wait_for_recovery_result(link, i2c)
        samples["failed recovery"] = read_i2c_status(link, i2c)
        i2c_fixture.release_sda()

    # Checks
    for control in control_after_each_write:
        check.equal("I2CC-026", control & CONTROL_RESERVED, 0, "I2C_CONTROLLER_CONTROL bit 7")
    for after, status in samples.items():
        check.equal("I2CC-027", status & STATUS_RESERVED, 0, f"status bits 7:4 after {after}")
