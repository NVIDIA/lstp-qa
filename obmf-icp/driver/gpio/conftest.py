# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, GPIO channel: the Setup that every TS-DRV-GPIO case shares.

The cases start from one Setup: "The OBMF-ICP driver is loaded and bound to the interface, and
has registered one gpiochip for the GPIO channel.  The Device is configured with output pins A
and B and input pins C and D that can raise interrupts.  The pin driver sets C and D, the pad
monitor reads A and B."  Five fixtures give a test that:

    chip                         name of the gpiochip the driver registered
    pins                         the pins A to E, each with its GPIO_INDEX and its line name
    shipped_gpio_configuration   the Device's GPIO configuration, put back after the test
    pin_driver, pad_monitor      the equipment of the Setup, see below

``pins`` and ``pin_driver`` are shared with mixed-channel cases in ``driver/conftest.py``.
``pins`` is worked out once for the session, over the wire, because it needs the driver unbound
and unbinding makes the gpiochip change.  ``chip`` is looked up afterwards, so it is always the
one the bound driver has now.  A test that changes the configuration (``configure_gpio_entry``)
makes the driver register a new gpiochip: it looks the name up again with ``find_gpiochip``.

``pin_driver`` and ``pad_monitor`` replace the root fixtures of the same name.  A bench with lab
equipment (a logic analyser, a pin driver) uses it: it can do more.  Otherwise, when the device
config lists ``loopback`` wires, they are the wired equipment of ``utils/gpio/driver_loopback.py``
(``gpioset`` and ``gpioget`` over the board's own wires).  A bench with neither skips the test.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from utils.device_config import DeviceConfig
from utils.gpio.driver_loopback import DriverPadMonitor, host_gpio
from utils.gpio.lines import (
    DriverPins,
    find_gpiochip,
    read_gpio_configuration,
    restore_gpio_configuration,
)
from utils.stimulus import PadMonitor
from utils.usb.bench import Bench
from utils.usb.usb import UsbLocation


@pytest.fixture
def chip(bound_location: UsbLocation, pins: DriverPins) -> str:
    """The gpiochip of the GPIO channel, once the driver has registered it."""
    return find_gpiochip(bound_location)


@pytest.fixture
def shipped_gpio_configuration(bound_location: UsbLocation) -> Iterator[None]:
    """Put the Device's GPIO configuration back after a test that changed it.

    A test that calls ``configure_gpio_entry`` carries this fixture.
    """
    shipped = read_gpio_configuration(bound_location)
    yield
    restore_gpio_configuration(bound_location, shipped)


@pytest.fixture
def pad_monitor(
    bench: Bench, device: DeviceConfig, bound_location: UsbLocation, pins: DriverPins
) -> PadMonitor:
    """Reads A and B: the lab equipment if the bench has it, else the wires of the board."""
    lab = bench.pad_monitor()
    if lab is not None:
        return lab
    if device.gpio_wiring and device.gpio_wiring.loopback:
        return DriverPadMonitor(host_gpio(bound_location), pins, device.gpio_wiring)
    pytest.skip("this bench has no pad monitor, and the device config lists no loopback wires")
