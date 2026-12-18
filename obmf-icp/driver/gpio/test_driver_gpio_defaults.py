# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, GPIO channel: default outputs and persistence across a reset, through the driver.

Test spec: TS-DRV-GPIO-005, 009, 013.

The Device's configuration is changed over the wire with the driver unbound
(`configure_gpio_entry`), and the fixture `shipped_gpio_configuration` puts it back.  Binding the
driver again registers a new gpiochip, so the tests look it up again (`find_gpiochip`).  A
"device reset" is any event that causes USB re-enumeration (the specification does not define the
term; this is the suite's reading).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.driver import rebind_driver, reset_usb_port
from utils.gpio.lines import DriverPins, configure_gpio_entry, find_gpiochip
from utils.gpio.tools import gpioset_running
from utils.obmf.gpio_config import (
    DEFAULT_HIGH,
    DEFAULT_LOW,
    GPIO_DEFAULT_OUTPUT,
    GPIO_OUTPUT_PERSIST_STATE,
)
from utils.stimulus import PadLevel, PadMonitor, PowerSwitch
from utils.usb.usb import UsbLocation


# TS-DRV-GPIO-005  Default outputs after the driver binds  [Mandatory when present]
# Covers: GPIO-007
# Needs: linux-driver, gpio-tools, pad-monitor
@pytest.mark.usefixtures("shipped_gpio_configuration")
def test_default_outputs_after_the_driver_binds(
    bound_location: UsbLocation, pins: DriverPins, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   The Device is configured with GPIO_DEFAULT_OUTPUT High for A and Low for B.
    #   The driver is unloaded.
    configure_gpio_entry(bound_location, pins.a, GPIO_DEFAULT_OUTPUT, DEFAULT_HIGH)
    configure_gpio_entry(bound_location, pins.b, GPIO_DEFAULT_OUTPUT, DEFAULT_LOW)

    # Steps
    # 1. Load the driver. Wait for the gpiochip to appear.
    rebind_driver(bound_location)
    find_gpiochip(bound_location)

    # 2. Read the pads of A and B. Do not run any gpio tool before the read.
    pad_of_a = pad_monitor.level(pins.a.index)
    pad_of_b = pad_monitor.level(pins.b.index)

    # Checks
    check.equal("GPIO-007", pad_of_a, PadLevel.HIGH, "pad of A after the driver is bound")
    check.equal("GPIO-007", pad_of_b, PadLevel.LOW, "pad of B after the driver is bound")


# TS-DRV-GPIO-009  Default output after a device reset through the driver  [Mandatory when present]
# Covers: GPIO-041
# Needs: linux-driver, gpio-tools, pad-monitor, power-cycle
# The specification does not define a device reset; the suite takes any event that causes USB
# re-enumeration.  The wire case TS-WIRE-GPIO-012 also covers the port reset.
@pytest.mark.usefixtures("shipped_gpio_configuration")
def test_default_output_after_a_device_reset_through_the_driver(
    bound_location: UsbLocation,
    pins: DriverPins,
    pad_monitor: PadMonitor,
    power_switch: PowerSwitch,
    check: Checks,
) -> None:
    # Setup
    #   A has GPIO_DEFAULT_OUTPUT High and GPIO_OUTPUT_PERSIST_STATE 0.
    configure_gpio_entry(bound_location, pins.a, GPIO_DEFAULT_OUTPUT, DEFAULT_HIGH)
    configure_gpio_entry(bound_location, pins.a, GPIO_OUTPUT_PERSIST_STATE, 0)

    # Steps
    # 1. Run gpioset for A=0 and keep it running. Read the pad of A.
    chip = find_gpiochip(bound_location)  # the driver registered a new one after the writes
    with gpioset_running(chip, {pins.a.name: 0}):
        assert pad_monitor.level(pins.a.index) == PadLevel.LOW, "gpioset A=0 left the pad High"

        # 2. Power cycle the Device while gpioset still runs: if the pad were High already
        #    because gpioset had let go of the line, the check below would prove nothing.
        power_switch.cycle()

    # 2. (continued) Unload and load the driver. Wait for the gpiochip.
    rebind_driver(bound_location)
    find_gpiochip(bound_location)

    # 3. Read the pad of A before any tool runs.
    pad_of_a = pad_monitor.level(pins.a.index)

    # Checks
    check.equal("GPIO-041", pad_of_a, PadLevel.HIGH, "pad of A: the default, not what gpioset set")


# TS-DRV-GPIO-013  Output persistence across a device reset through the driver  [Optional]
# Covers: GPIO-012
# Needs: linux-driver, gpio-tools, pad-monitor
# Whether the driver itself releases the line when gpioset exits is a driver decision; this case
# expects the pad to stay Low because the Device persists it.  The absence of a glitch is the
# wire case.
@pytest.mark.usefixtures("shipped_gpio_configuration")
def test_output_persistence_across_a_device_reset_through_the_driver(
    bound_location: UsbLocation, pins: DriverPins, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A has GPIO_OUTPUT_PERSIST_STATE 1 and GPIO_DEFAULT_OUTPUT High.
    configure_gpio_entry(bound_location, pins.a, GPIO_OUTPUT_PERSIST_STATE, 1)
    configure_gpio_entry(bound_location, pins.a, GPIO_DEFAULT_OUTPUT, DEFAULT_HIGH)

    # Steps
    # 1. Run gpioset for A=0 and stop it. Read the pad of A.
    chip = find_gpiochip(bound_location)  # the driver registered a new one after the writes
    with gpioset_running(chip, {pins.a.name: 0}):
        pass
    assert pad_monitor.level(pins.a.index) == PadLevel.LOW, "gpioset A=0 left the pad High"

    # 2. Reset the Device with a USB port reset. Unload and load the driver.
    reset_usb_port(bound_location)
    rebind_driver(bound_location)

    # 3. Read the pad of A before any tool runs.
    pad_of_a = pad_monitor.level(pins.a.index)

    # Checks
    check.equal("GPIO-012", pad_of_a, PadLevel.LOW, "pad of A: the level gpioset set")
