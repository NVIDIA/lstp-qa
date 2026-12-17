# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, Serial channel: the Setup of ``driver/serial/conftest.py`` and the lab's analyser.

line_analyser   the bench's logic analyser on the TX line
"""

from __future__ import annotations

import pytest
from driver.serial.conftest import *  # noqa: F403  (the fixtures are what is wanted)
from utils.stimulus import LineAnalyser
from utils.usb.bench import Bench


@pytest.fixture
def line_analyser(bench: Bench) -> LineAnalyser:
    """The bench's logic analyser on the TX line.  Skips when there is none."""
    analyser = bench.line_analyser()
    if analyser is None:
        pytest.skip("this bench has no logic analyser on the Device's TX line")
    return analyser
