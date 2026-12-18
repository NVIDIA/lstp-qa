# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``ControlI2cBus`` sends the command lines the simulator understands, and they work.

The second half runs the real command handler on a simulated hub, so a command line that the
simulator would refuse fails here and not in a driver run.
"""

from __future__ import annotations

import pytest
from simulator.bench import SimulatorBench
from simulator.control import ControlClient, DirectLine, FaultCommands
from simulator.control_i2c import ControlI2cBus
from simulator.i2c import SDA_STUCK_PERMANENT, SDA_STUCK_TARGET, I2cControllerChannel


class RecordingSimulator:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def command(self, line: str) -> str:
        self.lines.append(line)
        return "done"


def test_each_call_is_one_command_line() -> None:
    simulator = RecordingSimulator()
    bus = ControlI2cBus(simulator)

    bus.hold_scl_low()
    bus.hold_sda_low()
    bus.hold_sda_low(recoverable=False)
    bus.lose_arbitration()
    bus.add_target(0x50)
    bus.add_target(0x2C, b"\x01\x02")
    bus.answer_with(0x50, 0x60, bytes([3, 0xA1, 0xB2, 0xC3]))
    bus.release_all()

    assert simulator.lines == [
        "i2c-fault scl-low",
        "i2c-fault sda-low",
        "i2c-fault sda-stuck",
        "i2c-fault arbitration always",
        "i2c-target add 0x50",
        "i2c-target add 0x2c 01 02",
        "i2c-target answer 0x50 0x60 03 a1 b2 c3",
        "i2c-release",
    ]


@pytest.fixture
def hub() -> tuple[SimulatorBench, ControlI2cBus]:
    bench = SimulatorBench()
    bench.open()
    commands = FaultCommands(bench._open_function)
    return bench, ControlI2cBus(ControlClient(DirectLine(commands)))


def controller(bench: SimulatorBench) -> I2cControllerChannel:
    return bench.device().channel_of_type(I2cControllerChannel)


def test_the_faults_reach_the_simulated_bus(hub) -> None:
    bench, bus = hub

    bus.hold_scl_low()
    assert controller(bench).faults.scl_held_low
    bus.hold_sda_low()
    assert controller(bench).faults.sda_stuck == SDA_STUCK_TARGET
    bus.hold_sda_low(recoverable=False)
    assert controller(bench).faults.sda_stuck == SDA_STUCK_PERMANENT
    bus.lose_arbitration()
    assert controller(bench).faults.lost_arbitrations < 0  # always


def test_release_all_clears_the_faults_and_brings_the_targets_back(hub) -> None:
    bench, bus = hub
    bus.hold_scl_low()
    bus.lose_arbitration()
    bus.add_target(0x2C, b"\x07")

    bus.release_all()

    assert not controller(bench).faults.scl_held_low
    assert controller(bench).faults.lost_arbitrations == 0
    assert 0x2C not in controller(bench).targets


def test_a_target_of_the_test_is_put_on_the_bus(hub) -> None:
    bench, bus = hub

    bus.add_target(0x2C)
    bus.answer_with(0x2C, 0x60, bytes([3, 0xA1, 0xB2, 0xC3]))

    assert 0x2C in controller(bench).targets
