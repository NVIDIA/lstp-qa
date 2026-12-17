# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: the Setup of ``wire/i2c/conftest.py`` and equipment.

i2c_fixture     disturbs the bus and plays targets; every disturbance is undone at teardown
i2c_analyser    records the bus, empty at the start of the test
i2c_injector    spikes on the lines and Host Notify (bench only)
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from utils.stimulus import I2cAnalyser, I2cFixture, I2cInjector
from utils.usb.bench import Bench
from wire.i2c.conftest import *  # noqa: F403  (the fixtures are what is wanted)


@pytest.fixture
def i2c_fixture(bench: Bench) -> Iterator[I2cFixture]:
    """The lab's hands on the bus.  Every disturbance is undone and the targets restored at
    teardown.  Skips when the bench has none."""
    fixture = bench.i2c_fixture()
    if fixture is None:
        pytest.skip("this bench has no I2C bus fixture")
    yield fixture
    fixture.release_all()


@pytest.fixture
def i2c_analyser(bench: Bench) -> I2cAnalyser:
    """The logic analyser on SDA and SCL, with nothing recorded yet.  Skips when there is none."""
    analyser = bench.i2c_analyser()
    if analyser is None:
        pytest.skip("this bench has no logic analyser on the I2C bus")
    analyser.clear()
    return analyser


@pytest.fixture
def i2c_injector(bench: Bench) -> I2cInjector:
    """Equipment for spikes and Host Notify.  Skips when the bench has none."""
    injector = bench.i2c_injector()
    if injector is None:
        pytest.skip("this bench has no equipment that injects I2C spikes or Host Notify")
    return injector
