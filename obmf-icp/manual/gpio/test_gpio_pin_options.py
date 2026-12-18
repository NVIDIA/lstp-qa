# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, GPIO channel: request rate and the optional pin settings of Table 77.

Test spec: TS-WIRE-GPIO-032, 040, 041, 042, 043, 048.

Drive type, bias, drive strength, slew rate and the Disabled direction are optional: a Device may
refuse a value it does not implement, but it has to refuse it the same way every time.  So a
test applies, looks at CONFIGURATION_VALID, and then checks the answer against what it means.

Only the cases that need equipment are here.
The others are in ``wire/gpio/test_gpio_pin_options.py``.
"""

from __future__ import annotations

from utils.checks import Checks
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_commands import send_set_values
from utils.obmf.gpio_config import (
    DRIVE_OPEN_DRAIN,
    DRIVE_OPEN_SOURCE,
    DRIVE_PUSH_PULL,
    GPIO_OUTPUT_DRIVE_CONFIG,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.stimulus import PadLevel, PadMonitor
from utils.usb.usb import WireInterface


# TS-WIRE-GPIO-040  Output drive types  [Optional]
# Covers: GPIO-008
# Run: manual
# Needs: usb-host, logic-analyser
# The bench's logic analyser, on the output pins, is the pad monitor.
def test_output_drive_types(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    logic_analyser: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A logic analyser is on the output pins (fixture `logic_analyser`).
    low, high, undriven = PadLevel.LOW, PadLevel.HIGH, PadLevel.UNDRIVEN
    expected_pads = {  # drive type -> (pad after Set Values Low, pad after Set Values High)
        DRIVE_PUSH_PULL: (low, high),
        DRIVE_OPEN_DRAIN: (low, undriven),
        DRIVE_OPEN_SOURCE: (undriven, high),
    }

    for drive_type, (expected_low, expected_high) in expected_pads.items():
        # Steps
        # 1. For each drive type 0x00, 0x01 and 0x02 write it for an output pin and apply.
        configuration.set(pins.a, GPIO_OUTPUT_DRIVE_CONFIG, drive_type)
        configuration.apply()
        valid = configuration.configuration_valid()
        where = f"drive type {drive_type:#04x}"

        if valid:
            # 2. If CONFIGURATION_VALID is 1, send Set Values Low and then High and record the
            #    pad state after each.
            send_set_values(link, gpio, [(pins.a, 0)])
            pad_after_low = logic_analyser.level(pins.a)
            send_set_values(link, gpio, [(pins.a, 1)])
            pad_after_high = logic_analyser.level(pins.a)

            # Checks
            check.equal("GPIO-008", pad_after_low, expected_low, f"pad after Low, {where}")
            check.equal("GPIO-008", pad_after_high, expected_high, f"pad after High, {where}")
        else:
            # 3. Repeat each failed apply once more.
            configuration.apply()

            # Checks
            # A type that is not implemented fails both applies.
            check.true(
                "GPIO-008", not configuration.configuration_valid(), f"second apply, {where}"
            )
