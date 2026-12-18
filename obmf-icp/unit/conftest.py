# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixtures shared by the simulator unit tests (``test_simulator*.py``).

``bench`` here replaces the session ``bench`` of the root ``conftest.py`` for the whole ``unit/``
directory: a unit test never talks to a real Device, and each one gets a bench of its own, so that
a fault or a reconnect in one test cannot reach another.  A test module that needs something else
still defines its own fixture of that name.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from simulator.bench import SimulatorBench
from simulator.control import FaultCommands
from simulator.i2c import I2cControllerChannel
from simulator.testing import ManualClock, new_i2c_channel
from utils.usb.usb import DeviceSimulator, WireInterface


@pytest.fixture
def bench() -> SimulatorBench:
    """A simulated default hub that is not connected yet."""
    return SimulatorBench()


@pytest.fixture
def link(bench: SimulatorBench) -> Iterator[WireInterface]:
    """A host connection to the simulated hub."""
    with bench.open() as link:
        yield link


@pytest.fixture
def commands(bench: SimulatorBench, link: WireInterface) -> FaultCommands:
    """The control channel's commands, applied to the connection that ``link`` opened."""
    return bench.fault_commands()


@pytest.fixture
def faults(bench: SimulatorBench, link: WireInterface) -> DeviceSimulator:
    """Fault injection for the open connection, through the in-process control channel."""
    simulator = bench.device_simulator()
    assert simulator is not None
    return simulator


@pytest.fixture
def clock() -> ManualClock:
    """A clock the test moves with ``clock.now``."""
    return ManualClock()


@pytest.fixture
def i2c(clock: ManualClock) -> I2cControllerChannel:
    """An enabled I2C controller channel of the default hub, driven without USB."""
    return new_i2c_channel(clock=clock)
