# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, USB: request round-trip latency at each claimed link speed.

Test spec: TS-WIRE-STRS-005.

PROTOTYPE.  The body is the readable pseudo-code of the final test; the helpers are named and
documented and not yet written.  The test is skipped with ``reason="not implemented"``.

It is a manual test because it forces the link to each speed with the speed control, an
instrument (see ``unit/test_no_instruments_outside_manual.py``).
"""

from __future__ import annotations


import pytest
from utils.checks import Checks
from utils.obmf.messages import short_read
from utils.obmf.traffic import percentile, round_trip_times
from utils.params import SAMPLE_COUNT
from utils.usb.usb import Speed, SpeedControl

LATENCY_LIMITS_S = {50: 0.100, 95: 0.150, 99: 0.200}  # percentile -> seconds (STRS-005)
CHANNEL_LATENCY_P95_S = 0.150  # STRS-011
MIN_REQUESTS_PER_SECOND = 20
MIN_PAYLOAD_BYTES_PER_SECOND = 1024
SMALL_READ = short_read(0, 8)  # 8 bytes at address 0 (STRS-005)
ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")


# TS-WIRE-STRS-005  Latency benchmark  [Mandatory]
# Covers: STRS-005
# Needs: usb-host, usb-speed
# Run: nightly
@pytest.mark.skip(reason="not implemented")
@pytest.mark.slow
def test_latency_benchmark(
    claimed_speeds: list[Speed], speed_control: SpeedControl, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. The bench
    #   can enumerate the Device at full speed and at high speed.
    missing = {Speed.FULL, Speed.HIGH} - set(claimed_speeds)
    if missing:
        pytest.skip("the Device does not claim both full speed and high speed")
    percentiles: dict[Speed, dict[int, float]] = {}

    # Steps
    # 1. At full speed, send SAMPLE_COUNT Channel 0 Short Reads of 8 bytes at address 0, each
    #    after the previous response, and time each round trip.
    # 2. Repeat step 1 at high speed.
    for speed in (Speed.FULL, Speed.HIGH):
        with speed_control.connect_at(speed) as link_at_speed:
            samples = round_trip_times(link_at_speed, SMALL_READ, SAMPLE_COUNT)
        percentiles[speed] = {p: percentile(samples, p) for p in LATENCY_LIMITS_S}
        for p, seconds in percentiles[speed].items():
            record_property(f"p{p}_{speed.name.lower()}_s", seconds)

    # Checks
    # ``round_trip_times`` fails the test on a sample that is not a correct read.
    for speed, measured in percentiles.items():
        for p, limit in LATENCY_LIMITS_S.items():
            check.at_most(
                "STRS-005",
                measured[p],
                limit,
                f"P{p} of the round trip at {speed.name.lower()} speed, s",
            )
