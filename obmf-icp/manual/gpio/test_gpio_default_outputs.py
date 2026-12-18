# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, GPIO channel: default outputs, Hi-Z, persistence, and what a reset does to them.

Test spec: TS-WIRE-GPIO-011, 012, 015, 026, 027, 028, 038, 039, 045.

The cases that say "committed" store the output pin's configuration in the Device's non-volatile
memory.  **A commit cannot be undone**, so those tests carry `manufacturing_lock_allowed`
(the simulator, or a bench run with `--allow-manufacturing-lock`) and `unlocked_device`.
A "device reset" is any event that causes USB re-enumeration (the specification does not define
the term; this is the suite's reading): the tests use a USB port reset and a power cycle.

Only the cases that need equipment are here.
The others are in ``wire/gpio/test_gpio_default_outputs.py``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import enable_channel
from utils.obmf.configuration import reset_channel_and_time
from utils.obmf.discovery import power_cycle
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_commands import STATUS_OUTPUT_PERSIST_ACTIVE, read_gpio_status, send_set_values
from utils.obmf.gpio_config import (
    DEFAULT_HIGH,
    GPIO_DEFAULT_OUTPUT,
    GPIO_OUTPUT_PERSIST_STATE,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.obmf.registers import reset_device
from utils.stimulus import PadLevel, PadMonitor, PowerSwitch
from utils.usb.usb import WireInterface


def commit_output(
    configuration: GpioConfiguration, pin: int, default_output: int, persist: int
) -> None:
    """Give an output pin its default output and persist state, apply, and commit (Setup)."""
    configuration.set(pin, GPIO_DEFAULT_OUTPUT, default_output)
    configuration.set(pin, GPIO_OUTPUT_PERSIST_STATE, persist)
    configuration.apply()
    configuration.commit()


# TS-WIRE-GPIO-039  Persistent output survives a channel reset  [Recommended]
# Covers: GPIO-053
# Run: manual
# Needs: usb-host, logic-analyser
# Program decision 2026-11-26: the errata do not say what a channel reset does to a persistent
# pin.  Wire only: Linux tools cannot reset one channel.
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_persistent_output_survives_a_channel_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    logic_analyser: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A has GPIO_DEFAULT_OUTPUT High and GPIO_OUTPUT_PERSIST_STATE 1, committed.
    commit_output(configuration, pins.a, DEFAULT_HIGH, persist=1)

    # Steps
    # 1. Send Set Values A = Low.
    send_set_values(link, gpio, [(pins.a, 0)])

    # 2. Record the pad of A, write CHANNEL_CONTROL = 0x03 and wait for CHANNEL_RESET_DONE.
    with logic_analyser.record(pins.a) as pad_of_a:
        reset_channel_and_time(link, gpio)

    # 3. Stop recording (the end of the `with` block).

    # Checks
    check.equal("GPIO-053", pad_of_a.levels, [PadLevel.LOW], "levels of A: no transition, Low")


@pytest.fixture(params=["port_reset", "power_cycle"])
def device_reset(request: pytest.FixtureRequest, link: WireInterface) -> Callable[[], None]:
    """One way to reset the Device: a USB port reset, or a power cycle.

    The power cycle is its own test id.  Only that one needs the bench's power switch, so a bench
    without a switch still runs the port reset.
    """
    if request.param == "port_reset":
        return lambda: reset_device(link)
    power_switch: PowerSwitch = request.getfixturevalue("power_switch")  # skips without a switch
    return lambda: power_cycle(link, power_switch)


# TS-WIRE-GPIO-045  Output persistence across a device reset  [Optional]
# Covers: GPIO-012
# Run: manual
# Needs: usb-host, logic-analyser, power-cycle
# A power cycle takes the pad away with the supply on most boards; the case applies only where
# the pad has its own supply.  The bench's logic analyser (at the rate the test spec names) is the
# pad monitor.  The test runs once per kind of reset (fixture `device_reset`).
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_output_persistence_across_a_device_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    logic_analyser: PadMonitor,
    device_reset: Callable[[], None],
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A has GPIO_OUTPUT_PERSIST_STATE 1 and GPIO_DEFAULT_OUTPUT High, committed.
    commit_output(configuration, pins.a, DEFAULT_HIGH, persist=1)

    # Steps
    # 1. Send Set Values A = Low. Start the capture of the pad of A.
    send_set_values(link, gpio, [(pins.a, 0)])
    with logic_analyser.record(pins.a) as pad_of_a:
        # 2. Reset the Device, wait for re-enumeration, and read the pad and GPIO_STATUS.
        device_reset()
        enable_channel(link, gpio)
        status = read_gpio_status(link, gpio)

    # 3. Repeat the three steps with a power cycle instead of the port reset (the second
    #    parametrization).

    # Checks
    check.equal("GPIO-012", pad_of_a.levels, [PadLevel.LOW], "levels of A")
    check.true("GPIO-012", bool(status & STATUS_OUTPUT_PERSIST_ACTIVE), "GPIO_STATUS bit 2")
