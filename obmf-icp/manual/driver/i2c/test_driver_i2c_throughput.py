# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual driver run, I2C Controller channel: throughput through i2c-tools.

Test spec: TS-DRV-I2CC-011.

The share of the line rate is measured against the bus clock the logic analyser sees; the
simulator has no clock, so nothing here runs without the analyser.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.i2c.adapter import I2cLimits
from utils.i2c.tools import i2ctransfer, read_message, write_message
from utils.obmf.i2c_memory import MEMORY_ADDRESS, pattern_of
from utils.params import I2C_THROUGHPUT_SHARE
from utils.stimulus import I2cAnalyser

SUCCESS = 0
CLOCKS_PER_BYTE = 9  # eight data bits and the acknowledge
TRANSFERS_PER_DIRECTION = 10


# TS-DRV-I2CC-011  I2C throughput through i2ctransfer  [Mandatory when present]
# Covers: I2CC-020
# Run: manual
# Needs: linux-driver, i2c-tools
# One call holds all the messages, so the cost of starting a process is paid once. The speed is
# the one the driver configured.
@pytest.mark.usefixtures("memory")
@pytest.mark.slow
def test_i2c_throughput_through_i2ctransfer(
    adapter: int, i2c_limits: I2cLimits, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).
    limits = i2c_limits
    write = write_message(MEMORY_ADDRESS, bytes([0]) + pattern_of(limits.max_write_length - 1))
    read = read_message(MEMORY_ADDRESS, limits.max_read_length)

    # Steps
    # 1. Run one i2ctransfer -y that holds ten writes of the largest size the channel allows and
    #    ten reads of the largest Read Length. Time the call from the Host.
    result = i2ctransfer(
        adapter, *([write] * TRANSFERS_PER_DIRECTION + [read] * TRANSFERS_PER_DIRECTION)
    )
    scl_khz = i2c_analyser.scl_khz()

    # Checks
    bytes_moved = TRANSFERS_PER_DIRECTION * (limits.max_write_length + limits.max_read_length)
    line_rate = scl_khz * 1000 / CLOCKS_PER_BYTE  # bytes per second
    check.equal("I2CC-020", result.exit_status, SUCCESS, "exit status")
    check.at_least(
        "I2CC-020",
        bytes_moved / result.seconds,
        I2C_THROUGHPUT_SHARE * line_rate,
        f"bytes per second at {scl_khz:.0f} kHz",
    )
