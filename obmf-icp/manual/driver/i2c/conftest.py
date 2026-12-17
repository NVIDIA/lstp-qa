# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: the Setup of ``driver/i2c/conftest.py`` and the analyser.

i2c_analyser    the logic analyser on SDA and SCL, with nothing recorded yet
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from driver.i2c.conftest import *  # noqa: F403  (the fixtures are what is wanted)
from utils.stimulus import I2cAnalyser
from utils.usb.bench import Bench


@pytest.fixture
def i2c_analyser(bench: Bench) -> Iterator[I2cAnalyser]:
    """The logic analyser on SDA and SCL, with nothing recorded yet.  Skips when there is none.

    Ask what the bus saw once, after the action; a recording that is still running is stopped at
    teardown.
    """
    analyser = bench.i2c_analyser()
    if analyser is None:
        pytest.skip("this bench has no logic analyser on the I2C bus (see --analyser)")
    analyser.clear()
    yield analyser
    if hasattr(analyser, "close"):
        analyser.close()
