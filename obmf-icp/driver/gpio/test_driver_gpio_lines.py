# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, GPIO channel: names, levels and directions seen through the Linux GPIO tools.

Test spec: TS-DRV-GPIO-001, 002, 003, 004.

The user's commands are the steps: `gpioinfo`, `gpioget`, `gpioset`.
"""

from __future__ import annotations

import itertools

from utils.checks import Checks
from utils.gpio.lines import DriverPins, find_gpiochip, wire_gpio_names
from utils.gpio.tools import gpioget, gpioinfo, gpioset_running
from utils.stimulus import PadLevel, PadMonitor, PinDriver
from utils.usb.usb import UsbLocation

SUCCESS = 0


# TS-DRV-GPIO-001  Line names through gpioinfo  [Mandatory when present]
# Covers: GPIO-002
# Needs: linux-driver, gpio-tools, usb-host
def test_line_names_through_gpioinfo(
    bound_location: UsbLocation, pins: DriverPins, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   One name holds a multi-byte UTF-8 character.

    # Steps
    # 1. Read GPIO_COUNT and every GPIO_NAME from the Device on the wire.
    names_on_the_wire = wire_gpio_names(bound_location)

    # 2. Run gpioinfo on the gpiochip.  Reading the wire unbound the driver, so the gpiochip is the
    #    one it registered when it was bound again.
    lines = gpioinfo(find_gpiochip(bound_location))

    # Checks
    check.equal("GPIO-002", len(lines), len(names_on_the_wire), "lines gpioinfo lists")
    check.equal(
        "GPIO-002", [line.name for line in lines], names_on_the_wire, "line names, byte for byte"
    )


# TS-DRV-GPIO-002  Input levels through gpioget  [Mandatory when present]
# Covers: GPIO-003
# Needs: linux-driver, gpio-tools, pin-driver
def test_input_levels_through_gpioget(
    chip: str, pins: DriverPins, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   The pin driver sets C and D (fixture `pin_driver`).
    c, d = pins.c, pins.d

    # Steps
    # 1. Drive C and D to every combination of 0 and 1.
    for level_c, level_d in itertools.product((0, 1), repeat=2):
        pin_driver.set_level(c.index, level_c)
        pin_driver.set_level(d.index, level_d)
        levels = {c.name: level_c, d.name: level_d}

        # 2. For each combination run gpioget for C and D, then for D and C.
        for named in ([c.name, d.name], [d.name, c.name]):
            result = gpioget(chip, named)

            # Checks
            where = f"C={level_c} D={level_d}, gpioget {' '.join(named)}"
            check.equal("GPIO-003", result.values, [levels[name] for name in named], where)
            check.equal("GPIO-003", result.exit_status, SUCCESS, f"exit status, {where}")


# TS-DRV-GPIO-003  Output levels through gpioset  [Mandatory when present]
# Covers: GPIO-004
# Needs: linux-driver, gpio-tools, pad-monitor
def test_output_levels_through_gpioset(
    chip: str, pins: DriverPins, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   The pad monitor reads A and B (fixture `pad_monitor`).

    for pin in (pins.a, pins.b):
        # Steps
        # 1. Run gpioset for A=1 and keep it running. Read the pad of A. Stop it.
        # 2. Repeat with A=0 and again with A=1. Do the same for B.
        for level in (1, 0, 1):
            with gpioset_running(chip, {pin.name: level}) as run:
                pad = pad_monitor.level(pin.index)
            exit_status = run.stop()

            # Checks
            check.equal(
                "GPIO-004", exit_status, SUCCESS, f"exit status of gpioset {pin.name}={level}"
            )
            check.equal("GPIO-004", pad, PadLevel(level), f"pad of {pin.name} while it runs")


# TS-DRV-GPIO-004  Direction through gpioinfo and gpioset  [Mandatory when present]
# Covers: GPIO-006
# Needs: linux-driver, gpio-tools, pin-driver, pad-monitor
# Table 17 makes the Device return 0x42 for Set Values on an input; the driver is expected to
# refuse the request to the user rather than pass the error silently.
def test_direction_through_gpioinfo_and_gpioset(
    chip: str, pins: DriverPins, pin_driver: PinDriver, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   The pin driver sets C and D, the pad monitor reads A and B.
    pin_driver.set_level(pins.c.index, 0)

    # Steps
    # 1. Run gpioinfo and note the direction of A, B, C and D.
    directions = {line.name: line.direction for line in gpioinfo(chip)}

    # 2. Run gpioset for C=1, then for C=0. Read the pad of C after each.
    exit_statuses = []
    pads_of_c = []
    for level in (1, 0):
        with gpioset_running(chip, {pins.c.name: level}) as run:
            pads_of_c.append(pad_monitor.level(pins.c.index))
        exit_statuses.append(run.stop())

    # Checks
    shown = [directions[pin.name] for pin in (pins.a, pins.b, pins.c, pins.d)]
    check.equal(
        "GPIO-006", shown, ["output", "output", "input", "input"], "direction of A, B, C, D"
    )
    check.true("GPIO-006", all(status != SUCCESS for status in exit_statuses), "gpioset on C fails")
    check.equal("GPIO-006", len(set(pads_of_c)), 1, "the pad of C does not change")
