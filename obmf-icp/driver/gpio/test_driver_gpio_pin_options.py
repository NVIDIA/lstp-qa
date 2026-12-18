# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, GPIO channel: drive type and bias, as gpiolib shows them.

Test spec: TS-DRV-GPIO-010, 011.

Only the flags are checked here: how the pad is driven is the wire case on the same row
(TS-WIRE-GPIO-040, 041).  The Device's configuration is changed over the wire with the driver
unbound (`configure_gpio_entry`); the fixture `shipped_gpio_configuration` puts it back.

Binding the driver again after a configuration write registers a new gpiochip, so each test
looks it up again (`find_gpiochip`).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.gpio.lines import DriverPins, configure_gpio_entry, find_gpiochip
from utils.gpio.tools import gpioget, gpioinfo
from utils.obmf.gpio_config import (
    BIAS_PULL_DOWN,
    BIAS_PULL_UP,
    DRIVE_OPEN_DRAIN,
    DRIVE_OPEN_SOURCE,
    DRIVE_PUSH_PULL,
    GPIO_BIAS_PULL_CONFIG,
    GPIO_OUTPUT_DRIVE_CONFIG,
)
from utils.stimulus import PinDriver
from utils.usb.usb import UsbLocation


# TS-DRV-GPIO-010  Output drive type through gpioinfo  [Optional]
# Covers: GPIO-008
# Needs: linux-driver, gpio-tools
@pytest.mark.usefixtures("shipped_gpio_configuration")
@pytest.mark.known_issue("KI-17", reason="gpioinfo omits the configured open drive mode")
def test_output_drive_type_through_gpioinfo(
    bound_location: UsbLocation, pins: DriverPins, check: Checks
) -> None:
    # Setup
    #   Three output pins are configured push-pull, open drain and open source, as far as the
    #   Device implements them.  A Device with fewer outputs uses the ones it has.
    drive_flags = {  # drive type -> the flag gpioinfo prints
        DRIVE_PUSH_PULL: None,
        DRIVE_OPEN_DRAIN: "open-drain",
        DRIVE_OPEN_SOURCE: "open-source",
    }
    configured = list(zip(pins.outputs, drive_flags, strict=False))  # fewer outputs: fewer pairs
    if not configured:
        pytest.skip("the device config lists no output pin")
    for pin, drive_type in configured:
        configure_gpio_entry(bound_location, pin, GPIO_OUTPUT_DRIVE_CONFIG, drive_type)

    # Steps
    # 1. Run gpioinfo on the gpiochip (the driver registered a new one after the writes).
    lines = {line.name: line for line in gpioinfo(find_gpiochip(bound_location))}

    # 2. Note the drive flag of each of the three lines.
    for pin, drive_type in configured:
        flags = lines[pin.name].flags
        expected_flag = drive_flags[drive_type]

        # Checks
        expected = (expected_flag,) if expected_flag else ()
        drive_flags_shown = tuple(flag for flag in flags if flag.startswith("open-"))
        check.equal(
            "GPIO-008",
            drive_flags_shown,
            expected,
            f"drive flag of {pin.name}",
            known_issue=expected_flag is not None and not drive_flags_shown,
        )


# TS-DRV-GPIO-011  Input bias through gpioget  [Optional]
# Covers: GPIO-009
# Needs: linux-driver, gpio-tools
# Setup: the Device implements pull-up and pull-down.
#
# gpioinfo is not checked: it prints a bias flag only for a bias that a gpiolib consumer asked
# for, not for one that the Device's configuration fixes, so no driver can show it there.
@pytest.mark.usefixtures("shipped_gpio_configuration")
def test_input_bias_through_gpioget(
    bound_location: UsbLocation, pins: DriverPins, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   Input pin C has no external driver: the pin driver releases it.
    pin_driver.release(pins.c.index)
    cases = [  # bias, the value gpioget prints
        (BIAS_PULL_UP, 1),
        (BIAS_PULL_DOWN, 0),
    ]

    for bias, expected_value in cases:
        # Steps
        # 1. Configure C with pull-up. Run gpioget for C.
        # 2. Configure C with pull-down. Run gpioget for C.
        configure_gpio_entry(bound_location, pins.c, GPIO_BIAS_PULL_CONFIG, bias)
        value = gpioget(find_gpiochip(bound_location), [pins.c.name]).values[0]

        # Checks
        check.equal("GPIO-009", value, expected_value, f"value gpioget prints, bias {bias:#x}")
