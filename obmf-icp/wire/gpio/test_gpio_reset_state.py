# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: the level of an output pin after every kind of Device Reset.

Test spec: TS-WIRE-RAS-012, 013, 014, 015.

The spec names the pins A to E.  Here they are outputs taken from ``pins.outputs``, one per case,
so a case that commits a pin leaves the others alone.  **A commit cannot be undone**: every test
carries ``manufacturing_lock_allowed`` and ``unlocked_device``, as the GPIO default-output tests
do (``test_gpio_default_outputs.py``).

A pin that nothing drives follows its pull, so a case that has to tell undriven from driven reads
the pad twice, pulled up and pulled down (see ``pad_state`` in ``utils/stimulus.py``).  The bench
supplies the pulls, either as a wired loopback input or as fitted resistors.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import enable_channel
from utils.obmf.faults import Reset, reset_device_by
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_commands import send_set_values
from utils.obmf.gpio_config import (
    BIAS_PULL_DOWN,
    BIAS_PULL_UP,
    DEFAULT_HI_Z,
    DEFAULT_HIGH,
    DEFAULT_LOW,
    DIRECTION_DISABLED,
    GPIO_DEFAULT_OUTPUT,
    GPIO_DIRECTION,
    GPIO_OUTPUT_PERSIST_STATE,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.obmf.reset_kinds import resets_available, skip_when_power_cycle_was_left_out
from utils.stimulus import PadLevel, PadMonitor, PowerSwitch
from utils.usb.usb import WireInterface

PULLED_UP_THEN_DOWN = [PadLevel.HIGH, PadLevel.LOW]  # what an undriven pad reads


def pad_through_each_pull(
    link: WireInterface, gpio: GpioChannel, pad_monitor: PadMonitor, pin: int
) -> list[PadLevel]:
    """Read the pad of ``pin`` with a pull-up, then with a pull-down.

    An undriven pad reads ``PULLED_UP_THEN_DOWN``; a driven pad reads the same level twice.  It
    applies the configuration to set each pull, so it is for a pin whose default is also what the
    pin has after the apply (Hi-Z, or disabled).
    """
    configuration = GpioConfiguration(link, gpio)
    readings = []
    for bias in (BIAS_PULL_UP, BIAS_PULL_DOWN):
        pad_monitor.prepare_to_sense(configuration, [pin], bias)
        configuration.apply()
        readings.append(pad_monitor.level(pin))
    return readings


# TS-WIRE-RAS-012  GPIO default level on reset  [Mandatory]
# Covers: RAS-009
# Needs: usb-host, pad-monitor, power-cycle (for the power-cycle step; the others run without it)
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_gpio_default_level_on_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    optional_power_switch: PowerSwitch | None,
    check: Checks,
):
    # Setup
    #   The persistent image has pin A (default Low) and pin B (default High), both with
    #   GPIO_OUTPUT_PERSIST_STATE 0x00.  The pad monitor reads both pins.
    configuration.set(pins.a, GPIO_DEFAULT_OUTPUT, DEFAULT_LOW)
    configuration.set(pins.b, GPIO_DEFAULT_OUTPUT, DEFAULT_HIGH)
    configuration.set(pins.a, GPIO_OUTPUT_PERSIST_STATE, 0)
    configuration.set(pins.b, GPIO_OUTPUT_PERSIST_STATE, 0)
    configuration.apply()
    configuration.commit()
    after_each_reset = []
    kinds = resets_available(optional_power_switch)

    for kind in kinds:
        # Steps
        # 1. Send Set Values to drive pin A High and pin B Low.
        send_set_values(link, gpio, [(pins.a, 1), (pins.b, 0)])

        # 2. Reset the Device. Read both pads before sending any other request.
        reset_device_by(kind, link, optional_power_switch)
        pads = (pad_monitor.level(pins.a), pad_monitor.level(pins.b))
        stored = GpioConfiguration(link, gpio)
        defaults = (
            stored.get(pins.a, GPIO_DEFAULT_OUTPUT),
            stored.get(pins.b, GPIO_DEFAULT_OUTPUT),
        )
        after_each_reset.append((kind.value, pads, defaults))
        enable_channel(link, gpio)  # a reset leaves the channel disabled; step 1 needs it on

        # 3. The loop repeats steps 1 and 2 with the next kind of reset.

    # Checks
    expected = [
        (kind.value, (PadLevel.LOW, PadLevel.HIGH), (DEFAULT_LOW, DEFAULT_HIGH)) for kind in kinds
    ]
    check.equal(
        "RAS-009",
        after_each_reset,
        expected,
        "(reset, (pad of A, pad of B), (GPIO_DEFAULT_OUTPUT of A, of B))",
    )
    skip_when_power_cycle_was_left_out(optional_power_switch)


# TS-WIRE-RAS-013  Persisted output keeps its level  [Mandatory]
# Covers: RAS-018
# Needs: usb-host, pad-monitor, power-cycle (for the power-cycle step; the others run without it)
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_persisted_output_keeps_its_level(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    optional_power_switch: PowerSwitch | None,
    check: Checks,
):
    # Setup
    #   The persistent image has one output pin with GPIO_OUTPUT_PERSIST_STATE 0x01 and default
    #   Low.  The pad monitor reads it.
    persisted = pins.a
    configuration.set(persisted, GPIO_DEFAULT_OUTPUT, DEFAULT_LOW)
    configuration.set(persisted, GPIO_OUTPUT_PERSIST_STATE, 1)
    configuration.apply()
    configuration.commit()
    after_each_reset = []
    kinds = resets_available(optional_power_switch)

    for kind in kinds:
        # Steps
        # 1. Send Set Values to drive the pin High.
        send_set_values(link, gpio, [(persisted, 1)])

        # 2. Reset the Device. Read the pad before sending any other request.
        reset_device_by(kind, link, optional_power_switch)
        after_each_reset.append((kind.value, pad_monitor.level(persisted)))
        enable_channel(link, gpio)  # a reset leaves the channel disabled; step 1 needs it on

        # 3. The loop repeats steps 1 and 2 with the next kind of reset.

    # Checks
    check.equal(
        "RAS-018",
        after_each_reset,
        [(kind.value, PadLevel.HIGH) for kind in kinds],
        "(reset, pad of the persisted output)",
    )
    skip_when_power_cycle_was_left_out(optional_power_switch)


# TS-WIRE-RAS-014  Hi-Z default after reset  [Mandatory]
# Covers: RAS-020
# Needs: usb-host, pad-monitor, power-cycle
# Gate: the Device accepts GPIO_DEFAULT_OUTPUT 0x02 (Hi-Z); runtime configuration (the pulls are
#       applied after the commit).
@pytest.mark.requires(
    "manufacturing_lock_allowed", "unlocked_device", "hi_z_default", "runtime_config_supported"
)
def test_hi_z_default_after_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    power_switch: PowerSwitch,
    check: Checks,
):
    # Setup
    #   The persistent image has one output pin with GPIO_OUTPUT_PERSIST_STATE 0x00 and
    #   GPIO_DEFAULT_OUTPUT 0x02.  The pad is read once with a pull-down and once with a pull-up.
    hi_z_pin = pins.a
    configuration.set(hi_z_pin, GPIO_DEFAULT_OUTPUT, DEFAULT_HI_Z)
    configuration.set(hi_z_pin, GPIO_OUTPUT_PERSIST_STATE, 0)
    configuration.apply()
    configuration.commit()

    # Steps
    # 1. Send Set Values to drive the pin High.
    send_set_values(link, gpio, [(hi_z_pin, 1)])

    # 2. Reset the Device by power cycle. With the pull-down fitted, read the pad.
    # 3. Repeat steps 1 and 2 with the pull-up fitted.
    #    ``pad_through_each_pull`` does both pulls; the pad follows the pull when the Device
    #    does not drive it.
    reset_device_by(Reset.POWER_CYCLE, link, power_switch)
    readings = pad_through_each_pull(link, gpio, pad_monitor, hi_z_pin)

    # Checks
    check.equal(
        "RAS-020",
        readings,
        PULLED_UP_THEN_DOWN,
        "pad with the pull-up, then with the pull-down: High then Low means undriven",
    )


# TS-WIRE-RAS-015  Disabled pin stays inactive  [Mandatory]
# Covers: RAS-021
# Needs: usb-host, pad-monitor, power-cycle
# Gate: runtime configuration (the pulls are applied after the commit).
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device", "runtime_config_supported")
def test_disabled_pin_stays_inactive(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    power_switch: PowerSwitch,
    check: Checks,
):
    # Setup
    #   The persistent image has one pin with GPIO_DIRECTION 0x02 (disabled), default High and
    #   GPIO_OUTPUT_PERSIST_STATE 0x01: everything that could make the Device drive it is set.
    disabled_pin = pins.a
    configuration.set(disabled_pin, GPIO_DIRECTION, DIRECTION_DISABLED)
    configuration.set(disabled_pin, GPIO_DEFAULT_OUTPUT, DEFAULT_HIGH)
    configuration.set(disabled_pin, GPIO_OUTPUT_PERSIST_STATE, 1)
    configuration.apply()
    configuration.commit()

    # Steps
    # 1. Reset the Device by power cycle. With the pull-down fitted, read the pin.
    # 2. Repeat step 1 with the pull-up fitted.
    reset_device_by(Reset.POWER_CYCLE, link, power_switch)
    readings = pad_through_each_pull(link, gpio, pad_monitor, disabled_pin)

    # Checks
    check.equal(
        "RAS-021",
        readings,
        PULLED_UP_THEN_DOWN,
        "pad with the pull-up, then with the pull-down: High then Low means undriven",
    )
