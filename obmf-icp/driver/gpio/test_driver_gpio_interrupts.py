# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, GPIO channel: interrupts through ``gpiomon``, and what the driver sends to arm them.

Test spec: TS-DRV-GPIO-006, 007, 008, 012.

`gpiomon` is how a user asks for an interrupt: libgpiod requests edge detection from the kernel,
and the driver has to turn that into Set Interrupt Config on the wire (mode 3 rising, 4 falling,
5 both edges).  006 checks that the events arrive, 007 checks that the driver armed and released
the interrupt.  gpiolib has no level-triggered interrupt, so modes 1 and 2 are wire-only.

The pin driver is the board's wires, or the lab's (`pin_driver` in `conftest.py`).
"""

from __future__ import annotations

import time

import pytest
from utils.checks import Checks
from utils.driver import interrupt_config_requests, rebind_driver
from utils.gpio.edges import rising_edges_in_background
from utils.gpio.interrupt_requests import wait_for_interrupt_config_requests
from utils.gpio.lines import DriverPins, find_gpiochip
from utils.gpio.tools import gpioget, gpiomon_running, gpioset_running
from utils.obmf.gpio import InterruptMode
from utils.obmf.messages import Status
from utils.stimulus import PinDriver
from utils.usb.usb import UsbCapture, UsbLocation

EDGES_TO_MODE = {
    "rising": InterruptMode.RISING_EDGE,
    "falling": InterruptMode.FALLING_EDGE,
    "both": InterruptMode.BOTH_EDGES,
}
SUCCESS = 0


# TS-DRV-GPIO-006  Interrupt edges through gpiomon  [Mandatory when present]
# Covers: GPIO-013
# Needs: linux-driver, gpio-tools, pin-driver
def test_interrupt_edges_through_gpiomon(
    chip: str, pins: DriverPins, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   The pin driver sets C and D (fixture `pin_driver`).
    levels = (0, 1, 0, 1, 0)  # two rising and two falling edges, starting from 0
    expected = {
        "rising": ["rising", "rising"],
        "falling": ["falling", "falling"],
        "both": ["rising", "falling", "rising", "falling"],  # in the order they happened
    }

    # Steps
    # 1. Run gpiomon on C with --edges=rising. Drive C through 0, 1, 0, 1, 0. Stop gpiomon.
    # 2. Repeat with --edges=falling and with --edges=both.
    for edges, expected_kinds in expected.items():
        pin_driver.set_level(pins.c.index, 0)
        with gpiomon_running(chip, pins.c.name, edges=edges) as monitor:
            for level in levels:
                pin_driver.set_level(pins.c.index, level)
        events = [edge.kind for edge in monitor.edges()]

        # Checks
        check.equal("GPIO-013", events, expected_kinds, f"events gpiomon printed, --edges={edges}")


# TS-DRV-GPIO-007  Interrupt arming through gpiomon  [Mandatory when present]
# Covers: GPIO-013
# Needs: linux-driver, gpio-tools, usb-capture
# gpiomon asks for edges only, so modes 1 and 2 (level) cannot be reached through the Linux tools.
# The specification does not say when a Host disables an interrupt; the check expects the driver
# to release it when the line is released.
def test_interrupt_arming_through_gpiomon(
    bound_location: UsbLocation, pins: DriverPins, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixture `pins`).
    #   A capture of the link is running (fixture `usb_capture`).
    c = pins.c

    with usb_capture as capture:
        # Setup (continued)
        #   The driver binds again inside the capture, so that everything it sends for C from
        #   discovery on is recorded, and the check for "before gpiomon" can fail.
        rebind_driver(bound_location)
        chip = find_gpiochip(bound_location)

        # Steps
        # 1. Run gpiomon on C with --edges=rising and keep it running. Stop it. From the capture
        #    list the Set Interrupt Config requests for C, and those sent before gpiomon started.
        # 2. Repeat with --edges=falling and with --edges=both.
        before_any_gpiomon = interrupt_config_requests(capture, c.index)
        for edges, expected_mode in EDGES_TO_MODE.items():
            before_start = interrupt_config_requests(capture, c.index)
            with gpiomon_running(chip, c.name, edges=edges):
                # The driver arms the interrupt after the tool asks for it: wait for that request.
                while_running = wait_for_interrupt_config_requests(
                    capture, c.index, len(before_start) + 1
                )
            after_exit = wait_for_interrupt_config_requests(
                capture, c.index, len(while_running) + 1
            )

            armed = while_running[len(before_start) :]  # sent between the start and the check
            released = after_exit[len(while_running) :]  # sent after gpiomon was stopped

            # Checks
            where = f"--edges={edges}"
            check.true(
                "GPIO-013",
                bool(armed) and armed[-1].mode == expected_mode,
                f"the Set Interrupt Config sent while gpiomon ran has mode {int(expected_mode)}, "
                f"{where}",
            )
            check.true(
                "GPIO-013",
                all(request.status == Status.SUCCESS for request in armed + released),
                f"every Set Interrupt Config for C is answered Status 0x00, {where}",
            )
            check.true(
                "GPIO-013",
                bool(released) and released[-1].mode == InterruptMode.DISABLED,
                f"the last Set Interrupt Config for C after gpiomon exited has mode 0, {where}",
            )
        armed_before_gpiomon = [
            request for request in before_any_gpiomon if request.mode in EDGES_TO_MODE.values()
        ]

    # Checks
    check.equal("GPIO-013", armed_before_gpiomon, [], "edge modes set for C before gpiomon started")


# TS-DRV-GPIO-008  Interrupts while the other lines are in use  [Mandatory when present]
# Covers: GPIO-016
# Needs: linux-driver, gpio-tools, pin-driver
def test_interrupts_while_the_other_lines_are_in_use(
    chip: str, pins: DriverPins, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   The pin driver sets C and D (fixture `pin_driver`).
    pin_driver.set_level(pins.c.index, 1)  # C held High for the whole run
    pin_driver.set_level(pins.d.index, 0)
    edge_count = 5
    exit_statuses = []
    values = []

    # Steps
    # 1. Run gpiomon on D with --edges=rising.
    with gpiomon_running(chip, pins.d.name, edges="rising") as monitor:
        # 3. During the loop raise 5 rising edges on D, spaced by 1 second. Stop gpiomon.
        with rising_edges_in_background(pin_driver, pins.d.index, edge_count, spacing_s=1.0):
            # 2. Run gpioget for C 100 times with C held High, and gpioset for A=1 and A=0 in
            #    turn between the reads.
            for count in range(100):
                read = gpioget(chip, [pins.c.name])
                values += read.values
                exit_statuses.append(read.exit_status)
                with gpioset_running(chip, {pins.a.name: count % 2 ^ 1}) as run:
                    pass
                exit_statuses.append(run.stop())
    exit_statuses.append(monitor.stop())
    events = [edge.kind for edge in monitor.edges()]

    # Checks
    check.equal("GPIO-016", events, ["rising"] * edge_count, "gpiomon events for D")
    check.equal("GPIO-016", values, [1] * 100, "value of each gpioget")
    check.equal("GPIO-016", set(exit_statuses), {SUCCESS}, "exit status of every command")


# TS-DRV-GPIO-012  Input debounce through gpiomon  [Optional]
# Covers: GPIO-011
# Needs: linux-driver, gpio-tools, pin-driver
# The pulse widths stay away from the debounce period because the specification does not say
# whether a pulse of exactly that width passes.  The pin driver can make pulses of 10
# microseconds and longer.
@pytest.mark.requires("timed_pulses")
def test_input_debounce_through_gpiomon(
    chip: str, pins: DriverPins, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has registered one gpiochip (fixtures `chip`, `pins`).
    #   The pin driver sets C and D (fixture `pin_driver`).
    debounce_us = 100
    events_expected = {10: 0, 50: 0, 200: 1, 5000: 1}  # pulse width in us -> events

    # Steps
    # 1. Run gpiomon on C with --edges=rising and --debounce-period=100us.
    pin_driver.set_level(pins.c.index, 0)
    with gpiomon_running(chip, pins.c.name, edges="rising", debounce_us=debounce_us) as monitor:
        # 2. Inject high pulses of 10, 50, 200 and 5000 microseconds on C, one at a time, and
        #    count the events after each.
        events_after = {}
        for width_us in events_expected:
            before = len(monitor.edges())
            pin_driver.pulse_high(pins.c.index, width_us)
            time.sleep(0.1)  # let gpiomon print what it saw
            events_after[width_us] = len(monitor.edges()) - before

    # Checks
    for width_us, expected_count in events_expected.items():
        check.equal("GPIO-011", events_after[width_us], expected_count, f"events, {width_us} us")
