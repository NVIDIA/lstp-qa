# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated I2C bus, as a driver test sees it through the control channel.

A test of the Linux driver runs in another process than the simulator, so it cannot reach into the
model the way the wire suite does.  It sends the command lines of ``simulator/control.py``
instead, and this class puts a name on the ones the I2C tests use.  Nothing here is equipment: it
exists only for a simulated Device, and the tests that use it skip on a real one.

    bus = ControlI2cBus(device_simulator)
    bus.lose_arbitration()      # the next request is refused: arbitration is lost
    bus.release_all()           # every fault is gone, the targets are as the device file lists them
"""

from __future__ import annotations

from typing import Protocol


class CommandLine(Protocol):
    def command(self, line: str) -> str:
        """Send one command line to the simulator; raises if it answers ``error``."""
        ...


class ControlI2cBus:
    def __init__(self, simulator: CommandLine) -> None:
        self._simulator = simulator

    def hold_scl_low(self) -> None:
        """A target stretches SCL without end."""
        self._simulator.command("i2c-fault scl-low")

    def hold_sda_low(self, *, recoverable: bool = True) -> None:
        """A target holds SDA low.  Recoverable: nine clock pulses free it; otherwise nothing."""
        self._simulator.command("i2c-fault sda-low" if recoverable else "i2c-fault sda-stuck")

    def lose_arbitration(self) -> None:
        """Another controller wins arbitration on every attempt."""
        self._simulator.command("i2c-fault arbitration always")

    def add_target(self, address: int, data: bytes = b"") -> None:
        """A target at ``address``: a 256-byte memory that starts with ``data``."""
        self._simulator.command(f"i2c-target add {address:#04x} {data.hex(' ')}".rstrip())

    def answer_with(self, address: int, command_code: int, data: bytes) -> None:
        """A read after a write that starts with ``command_code`` returns ``data``."""
        self._simulator.command(
            f"i2c-target answer {address:#04x} {command_code:#04x} {data.hex(' ')}"
        )

    def release_all(self) -> None:
        """Every fault is gone and the targets are as the device file lists them."""
        self._simulator.command("i2c-release")
