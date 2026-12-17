# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, reliability: what a Device Reset takes away from the runtime state.

Test spec: TS-WIRE-RAS-011, 022.

A "Device Reset" is any event that makes the Device enumerate again (the specification does not
define the term; this is the suite's reading).
The tests use the three kinds in ``Reset``: a USB port reset, a USB bus reset and a power cycle.
On a bench with no power switch the port and bus resets still run, and their checks are reported;
the test is then skipped with a message that the power-cycle part did not run, it is not passed
(``utils/obmf/reset_kinds.py``).

The cases that reset the GPIO outputs are in ``wire/gpio/test_gpio_reset_state.py``, because the
pin fixtures live there.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import ERRATA1_HEADER, read_register, write_register
from utils.obmf.configuration import (
    SERIAL_9600,
    apply_sets_runtime_config_applied,
    read_configuration,
    read_runtime_config_applied,
    write_and_apply_configuration,
)
from utils.obmf.faults import reset_device_by
from utils.obmf.i2c import i2c_write_read
from utils.obmf.i2c_registers import (
    CONTROL_SCL_OVERRIDE_ENABLE,
    CONTROL_SDA_OVERRIDE_ENABLE,
    read_i2c_control,
    write_i2c_control,
)
from utils.obmf.multichannel import DataChannel, DataChannels
from utils.obmf.reset_kinds import resets_available, skip_when_power_cycle_was_left_out
from utils.obmf.serial import transmit
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

SERIAL_RX_OVERRIDE, SERIAL_TX_OVERRIDE = 0x04, 0x08  # SERIAL_CONTROL bits 2 and 3
I2C_OVERRIDES = CONTROL_SDA_OVERRIDE_ENABLE | CONTROL_SCL_OVERRIDE_ENABLE
EEPROM_START = 0  # offset the I2C write-then-read uses


def read_serial_control(link: WireInterface, channels: DataChannels) -> int:
    """SERIAL_CONTROL of the Serial channel."""
    address = channels.serial.base + ERRATA1_HEADER.specific_control
    return read_register(link, address, 1)[0]


def hold_serial_tx_low(link: WireInterface, channels: DataChannels) -> None:
    """Write SERIAL_CONTROL = 0x08: TX_OVERRIDE_ENABLE with TX_STATE 0."""
    address = channels.serial.base + ERRATA1_HEADER.specific_control
    write_register(link, address, bytes([SERIAL_TX_OVERRIDE]))


# TS-WIRE-RAS-011  Runtime configuration discarded on reset  [Mandatory]
# Covers: RAS-011
# Needs: usb-host, power-cycle (for the power-cycle step; the others run without it)
def test_runtime_configuration_discarded_on_reset(
    link: WireInterface,
    channels: DataChannels,
    optional_power_switch: PowerSwitch | None,
    check: Checks,
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    #   The Serial configuration the Device holds now is the persistent image, because the
    #   default configuration was written at runtime and a reset takes it back to this one.
    persistent_image = read_configuration(link, channels.serial)
    after_each_reset = []
    kinds = resets_available(optional_power_switch)

    for kind in kinds:
        # Steps
        # 1. Write a non-default Serial configuration (speed 9600), set APPLY_CONFIGURATION and
        #    check that RUNTIME_CONFIG_APPLIED reads 1.
        write_and_apply_configuration(link, channels.serial, SERIAL_9600)
        #    Errata 1 issue 7: an apply to an unlocked channel of a Device that can lock does
        #    not set the bit, so the reading is only required when this Device sets it.
        if apply_sets_runtime_config_applied(link):
            assert read_runtime_config_applied(link), "the apply did not set RUNTIME_CONFIG_APPLIED"

        # 2. Reset the Device. Read CONFIG_STATUS and the Serial CONFIGURATION_DATA.
        reset_device_by(kind, link, optional_power_switch)
        after_each_reset.append(
            (
                kind.value,
                read_runtime_config_applied(link),
                read_configuration(link, channels.serial) == persistent_image,
            )
        )

        # 3. The loop repeats steps 1 and 2 with the next kind of reset.

    # Checks
    expected = [(kind.value, False, True) for kind in kinds]
    check.equal(
        "RAS-011",
        after_each_reset,
        expected,
        "(reset, RUNTIME_CONFIG_APPLIED, Serial configuration equals the persistent image)",
    )
    skip_when_power_cycle_was_left_out(optional_power_switch)


# TS-WIRE-RAS-022  Line overrides released by reset  [Mandatory when present]
# Covers: RAS-017
# Needs: usb-host, power-cycle (for the power-cycle step; the others run without it)
# Gate: the Device lists an I2C Controller channel with a bus override, and the device config says
# the Serial channel offers line override.
@pytest.mark.requires("i2c_controller_channel", "bus_override", "serial_line_override")
def test_line_overrides_released_by_reset(
    link: WireInterface,
    channels: DataChannels,
    optional_power_switch: PowerSwitch | None,
    check: Checks,
):
    # Setup
    #   I2C Controller and Serial are enabled.
    after_each_reset = []
    kinds = resets_available(optional_power_switch)

    for kind in kinds:
        # Steps
        # 1. Hold SDA low with I2C_CONTROLLER_CONTROL = 0x20 and Serial TX low with the Serial
        #    control byte = 0x08.
        write_i2c_control(link, channels.i2c, CONTROL_SDA_OVERRIDE_ENABLE)
        hold_serial_tx_low(link, channels)

        # 2. Reset the Device. Read both control bytes, enable the channels and send one I2C
        #    write-then-read and one Serial transmit.
        reset_device_by(kind, link, optional_power_switch)
        i2c_overrides = read_i2c_control(link, channels.i2c) & I2C_OVERRIDES
        serial_overrides = read_serial_control(link, channels) & (
            SERIAL_RX_OVERRIDE | SERIAL_TX_OVERRIDE
        )
        channels.enable(link, DataChannel.I2C)
        channels.enable(link, DataChannel.SERIAL)
        i2c_answer = i2c_write_read(
            link, channels.i2c, channels.memory.address, bytes([EEPROM_START]), 4
        )
        serial_answer = transmit(link, channels.serial, b"x")
        after_each_reset.append(
            (kind.value, i2c_overrides, serial_overrides, i2c_answer.status, serial_answer.status)
        )

        # 3. The loop repeats steps 1 and 2 with the next kind of reset.

    # Checks
    expected = [(kind.value, 0, 0, 0x00, 0x00) for kind in kinds]
    check.equal(
        "RAS-017",
        after_each_reset,
        expected,
        "(reset, I2C override bits, Serial override bits, I2C status, Serial status)",
    )
    skip_when_power_cycle_was_left_out(optional_power_switch)
