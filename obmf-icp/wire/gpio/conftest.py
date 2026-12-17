# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: the Setup that every GPIO test case shares.

The test cases start from one Setup: "A GPIO channel is enabled with a valid configuration:
output pins A and B, input pins C and D that can raise interrupts.  The pin driver sets C and D,
the pad monitor reads A and B."  Three fixtures give a test that:

    gpio            the enabled GPIO channel
    pins            the pins the cases call A to E (``PinRoles``)
    configuration   the channel's configuration data; the shipped one is restored at teardown

and two give it the wires of the board.  When the device config lists ``loopback`` wires,
``pin_driver`` and ``pad_monitor`` are made of those wires (``utils/obmf/gpio_loopback.py``);
without wires they are the bench's lab equipment, and the test skips on a bench that has none.

    pin_driver       drives C and D: through the wires, else the lab's pin driver
    pad_monitor      reads A and B: through the wires, else the lab's monitor (Low and High)

A test that needs more than wires (a logic analyser, a timed pulse) is in ``manual/gpio``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack

import pytest
from utils.device_config import DeviceConfig
from utils.obmf.gpio import GpioChannel, InterruptMode, set_interrupts
from utils.obmf.gpio_config import GpioConfiguration
from utils.obmf.gpio_loopback import LoopbackPadMonitor, LoopbackPinDriver
from utils.obmf.gpio_pins import PinRoles, pin_roles
from utils.stimulus import LabPinStimulus, PadMonitor, PinDriver
from utils.usb.bench import Bench
from utils.usb.usb import WireInterface


@pytest.fixture
def pins(link: WireInterface, gpio: GpioChannel, device: DeviceConfig) -> PinRoles:
    """GPIO_INDEX of the pins A to E (outputs A and B, inputs C and D with interrupts, E)."""
    return pin_roles(link, gpio, device)


@pytest.fixture
def configuration(link: WireInterface, gpio: GpioChannel) -> Iterator[GpioConfiguration]:
    """The GPIO configuration data.  Whatever the test wrote, the shipped one is put back."""
    configuration = GpioConfiguration(link, gpio)
    try:
        yield configuration
    finally:
        configuration.restore()


# --------------------------------------------------------------- equipment


@pytest.fixture
def pin_driver(
    bench: Bench, device: DeviceConfig, link: WireInterface, gpio: GpioChannel
) -> Iterator[PinDriver]:
    """Drives inputs C and D: through the board's wires if the device config has them."""
    wiring = device.gpio_wiring
    if wiring and wiring.loopback:
        driver = LoopbackPinDriver(link, gpio, wiring)
    else:
        lab = bench.pin_driver()
        if lab is None:
            pytest.skip("no loopback wires in the device config and no pin driver on this bench")
        driver = LabPinStimulus(lab)

    with ExitStack() as cleanup:
        cleanup.callback(driver.close)
        # Restoring a level can itself raise an interrupt. The gpio fixture disarms too late
        # for that edge; even if disarming fails, still give the pins back.
        cleanup.callback(set_interrupts, link, gpio, gpio.interrupt_pins, InterruptMode.DISABLED)
        yield driver


@pytest.fixture
def pad_monitor(
    bench: Bench, device: DeviceConfig, link: WireInterface, gpio: GpioChannel
) -> PadMonitor:
    """Reads the pads of A and B (Low or High): through the wires if the device config has them."""
    wiring = device.gpio_wiring
    if wiring and wiring.loopback:
        return LoopbackPadMonitor(link, gpio, wiring)
    lab = bench.pad_monitor()
    if lab is None:
        pytest.skip("no loopback wires in the device config and no pad monitor on this bench")
    return lab
