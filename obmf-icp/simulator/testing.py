# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Helpers for tests that drive a simulated channel directly, without a USB connection.

The unit tests of the simulator share them (``unit/conftest.py``), so that every test file builds
an I2C channel and sends it a request the same way.
"""

from __future__ import annotations

from simulator import registers as reg
from simulator.config import load_hub_settings
from simulator.i2c import REQUEST, I2cControllerChannel
from utils.device_i2c import I2cSettings

I2C_CHANNEL_NUMBER = 2
I2C_PADS = (7, 8)  # the GPIO pins the default hub's I2C controller takes


class ManualClock:
    """A clock that a test moves by hand, in seconds.  Call it to read the time."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def hub_i2c_settings() -> I2cSettings:
    """The I2C controller settings of the default hub's device file."""
    return next(c.i2c for c in load_hub_settings().channels if c.i2c)


def new_i2c_channel(
    settings: I2cSettings | None = None, clock: ManualClock | None = None
) -> I2cControllerChannel:
    """An enabled and applied I2C controller channel, not attached to any Device."""
    channel = I2cControllerChannel(
        I2C_CHANNEL_NUMBER, "I2C", I2C_PADS, settings or hub_i2c_settings(), clock or ManualClock()
    )
    channel.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    return channel


def send_i2c_request(
    channel: I2cControllerChannel, command: int, address: int, write: bytes = b"", read: int = 0
) -> tuple[int, bytes]:
    """The status and the response payload of one I2C request."""
    return channel.handle(REQUEST.pack(command, address, read) + write)
