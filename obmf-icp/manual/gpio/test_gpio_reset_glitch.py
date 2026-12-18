# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, GPIO channel: no glitch on a persisted output across a reset.

Test spec: TS-WIRE-RAS-020.

It needs a logic analyser on the pad that samples at ``ANALYSER_RATE`` or faster, because a glitch
is shorter than a USB frame.  The simulator's pad model has no time axis, so this case is for a
real Device.  **A commit cannot be undone**: the test carries ``manufacturing_lock_allowed`` and
``unlocked_device``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.discovery import read_obmf_ver_response
from utils.obmf.faults import Reset, reset_device_by
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_commands import send_set_values
from utils.obmf.gpio_config import (
    DEFAULT_LOW,
    GPIO_DEFAULT_OUTPUT,
    GPIO_OUTPUT_PERSIST_STATE,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.stimulus import PadMonitor, PowerSwitch
from utils.usb.usb import WireInterface


# TS-WIRE-RAS-020  No glitch on a persisted output  [Mandatory]
# Covers: RAS-019
# Needs: usb-host, logic-analyser, power-cycle
# Run: bench
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_no_glitch_on_a_persisted_output(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    logic_analyser: PadMonitor,
    power_switch: PowerSwitch,
    check: Checks,
):
    # Setup
    #   The persistent image has pin C with GPIO_OUTPUT_PERSIST_STATE 0x01 (here: output A). The
    #   logic analyser samples the pad at ANALYSER_RATE or faster.
    persisted = pins.a
    configuration.set(persisted, GPIO_DEFAULT_OUTPUT, DEFAULT_LOW)
    configuration.set(persisted, GPIO_OUTPUT_PERSIST_STATE, 1)
    configuration.apply()
    configuration.commit()
    transitions = {}

    for kind in (Reset.POWER_CYCLE, Reset.BUS):
        # Steps
        # 1. Drive the pin High with Set Values.
        send_set_values(link, gpio, [(persisted, 1)])

        # 2. Start the capture. Reset the Device. Stop the capture after the first Channel 0
        #    response.
        with logic_analyser.record(persisted) as capture:
            reset_device_by(kind, link, power_switch)
            read_obmf_ver_response(link)
        transitions[kind.value] = len(capture.levels) - 1

        # 3. The loop repeats step 2 with a USB bus reset.

    # Checks
    check.equal(
        "RAS-019",
        transitions,
        {Reset.POWER_CYCLE.value: 0, Reset.BUS.value: 0},
        "transitions on the pad in each capture, from before the reset to the first response",
    )
