# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, I2C Controller channel: request rate by transfer size through i2ctransfer.

Test spec: TS-DRV-I2CC-016.

A Linux client cannot choose the bus speed, so this runs at the one the driver configured.  The
share of the line rate needs the bus clock, which TS-DRV-I2CC-011 measures with the logic
analyser (``manual/driver/i2c``); this case checks the request rate only.  The limits are
placeholders (``utils/params.py``, open question OQ-17).

Reads go in batches of ``MESSAGES_PER_CALL`` per ``i2ctransfer`` call (the tool takes at most 42
messages), so starting the tool is a small part of the time.  A write is one call, because the
EEPROM does not answer during its write cycle; the write rate therefore includes starting the
tool, and the write-cycle wait is not timed.  A write is at most one EEPROM page.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.i2c.adapter import I2cLimits
from utils.i2c.tools import i2ctransfer, read_message, wait_for_write_cycle, write_message
from utils.device_i2c import I2cDevice
from utils.obmf.i2c_memory import MEMORY_ADDRESS, pattern_of, pointer
from utils.params import MEASUREMENT_TIME_S, MIN_REQUESTS_PER_S

SMALL_SIZES = (1, 8)
MESSAGES_PER_CALL = 32
SUCCESS = 0


def requests_per_second(adapter: int, message: list[str], *, per_call: int) -> float | str:
    """Send ``message`` in calls of ``per_call`` messages for MEASUREMENT_TIME of call time and
    return the requests per second.  The write-cycle wait after a write is not counted.  Returns
    the tool's output instead when a call fails."""
    sent = 0
    spent_s = 0.0
    while spent_s < MEASUREMENT_TIME_S:
        result = i2ctransfer(adapter, *([message] * per_call))
        if result.exit_status != SUCCESS:
            return f"i2ctransfer exited {result.exit_status}: {result.output.strip()}"
        sent += per_call
        spent_s += result.seconds
        if per_call == 1 and message[0].startswith("w"):
            wait_for_write_cycle(adapter, MEMORY_ADDRESS)
    return sent / spent_s


# TS-DRV-I2CC-016  I2C request rate by transfer size through i2ctransfer  [Mandatory when present]
# Covers: I2CC-072
# Needs: linux-driver, i2c-tools
# Run: nightly
@pytest.mark.slow
def test_i2c_request_rate_by_transfer_size(
    adapter: int, memory: I2cDevice, i2c_limits: I2cLimits, check: Checks, record_property
):
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).
    sizes = {
        "read": [*SMALL_SIZES, i2c_limits.max_read_length],
        "write": sorted({*SMALL_SIZES, memory.page_size}),  # one page is the most an EEPROM takes
    }
    rates: dict[tuple[str, int], float] = {}  # (direction, size) -> requests per second

    for direction, direction_sizes in sizes.items():
        for size in direction_sizes:
            # Steps
            # 1. For each size, send reads of that size from the EEPROM for MEASUREMENT_TIME.
            # 2. Do the same with writes. Leave the write-cycle wait out of the time.
            if direction == "read":
                message = read_message(MEMORY_ADDRESS, size)
                per_call = MESSAGES_PER_CALL
            else:
                message = write_message(MEMORY_ADDRESS, pointer(memory, 0) + pattern_of(size))
                per_call = 1
            measured = requests_per_second(adapter, message, per_call=per_call)
            check.true("I2CC-072", isinstance(measured, float), f"{direction} {size}: {measured}")
            if not isinstance(measured, float):
                continue

            # 3. Record the request rate and the byte rate of every size and direction.
            rates[direction, size] = measured
            record_property(f"{direction}_{size}b_requests_per_second", measured)
            record_property(f"{direction}_{size}b_bytes_per_second", size * measured)

    # Checks
    for (direction, size), rate in rates.items():
        check.at_least(
            "I2CC-072", rate, MIN_REQUESTS_PER_S, f"{direction} requests per second, {size} bytes"
        )
