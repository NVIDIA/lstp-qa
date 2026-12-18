# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, GPIO channel: the Setup of ``wire/gpio/conftest.py`` and the lab's equipment.

lab_pin_driver   the lab's pin driver only: a test that cannot send a request to drive a pin
logic_analyser   the lab's pad monitor only: sees an undriven pad, and records transitions
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing

import pytest
from utils.stimulus import LabPinStimulus, PadMonitor, PinDriver
from utils.usb.bench import Bench
from wire.gpio.conftest import *  # noqa: F403  (the fixtures are what is wanted)


@pytest.fixture
def lab_pin_driver(bench: Bench) -> Iterator[PinDriver]:
    """The bench's own pin driver, for a case that cannot drive a pin with a request."""
    lab = bench.pin_driver()
    if lab is None:
        pytest.skip("this bench has no equipment that drives the Device's input pins")
    with closing(LabPinStimulus(lab)) as stimulus:
        yield stimulus


@pytest.fixture
def logic_analyser(bench: Bench) -> PadMonitor:
    """The bench's pad monitor: it sees an undriven pad and records transitions."""
    lab = bench.pad_monitor()
    if lab is None:
        pytest.skip("this bench has no logic analyser on the Device's output pads")
    return lab
