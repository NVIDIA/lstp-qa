# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, I2C Controller channel: request rate and throughput by speed and transfer size.

Test spec: TS-WIRE-I2CC-050.

**The limits are placeholders** (``utils/params.py``, open question OQ-17): OBMF-ICP 1.0.0 gives
no throughput figure.  The test records every rate with ``record_property``, so a run builds the
table the program needs to replace them.

There is no fixed transfer-size limit in the spec: the largest transfer is the one the channel
reports in MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE (less the 4-byte header), so it
is read from Channel 0 and is not 256, 64 or 32 bytes by assumption.  Small transfers are limited
by the USB round trip, not the bus, which is why the request rate is checked as well as the byte
rate.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cDevice, I2cSettings
from utils.obmf.i2c import I2cControllerChannel
from utils.obmf.i2c_registers import SPEED_KHZ, configure_i2c
from utils.obmf.traffic import Rate, i2c_rate, i2c_transfer_sizes
from utils.params import (
    I2C_SPEED_GAIN,
    I2C_THROUGHPUT_SHARE,
    MEASUREMENT_TIME_S,
    MIN_REQUESTS_PER_S,
)
from utils.usb.usb import WireInterface

MEASURED_SPEEDS_KHZ = (100, 400)
CLOCKS_PER_BYTE = 9  # SCL pulses that carry one byte: eight data bits and the acknowledge
DIRECTIONS = {"read": False, "write": True}  # name -> writing


# TS-WIRE-I2CC-050  I2C throughput by speed and transfer size  [Mandatory when present]
# Covers: I2CC-072
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
def test_i2c_throughput_by_speed_and_transfer_size(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_settings: I2cSettings,
    on_simulator: bool,
    check: Checks,
    record_property,
):
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    speeds = {SPEED_KHZ[code]: code for code in i2c_settings.speed_codes}
    measured = [khz for khz in MEASURED_SPEEDS_KHZ if khz in speeds]
    if not measured:
        pytest.skip(f"the device config lists none of {MEASURED_SPEEDS_KHZ} kHz")
    rates: dict[tuple[int, str, int], Rate] = {}  # (speed kHz, direction, size) -> rate

    for khz in measured:
        # Steps
        # 1. Apply the speed code of this speed.
        configure_i2c(link, i2c, speed_code=speeds[khz])

        for direction, writing in DIRECTIONS.items():
            # 2. For each size of 1 byte, 8 bytes and the largest the channel allows, send
            #    reads (then writes) of that size one after another for MEASUREMENT_TIME and
            #    count requests and payload bytes. The write-cycle wait is not part of the time.
            for size in i2c_transfer_sizes(link, i2c, memory, writing=writing):
                rate = i2c_rate(
                    link, i2c, memory, size=size, writing=writing, seconds=MEASUREMENT_TIME_S
                )
                rates[khz, direction, size] = rate
                name = f"{khz}khz_{direction}_{size}b"
                record_property(f"{name}_requests_per_second", rate.requests_per_second)
                record_property(f"{name}_payload_bytes_per_second", rate.payload_bytes_per_second)

    # Checks
    for (khz, direction, size), rate in rates.items():
        check.at_least(
            "I2CC-072",
            rate.requests_per_second,
            MIN_REQUESTS_PER_S,
            f"{direction} requests per second, {size} bytes at {khz} kHz",
        )

    for khz in measured:
        line_rate = khz * 1000 / CLOCKS_PER_BYTE  # bytes per second
        for direction, writing in DIRECTIONS.items():
            largest = max(size for k, d, size in rates if (k, d) == (khz, direction))
            check.at_least(
                "I2CC-072",
                rates[khz, direction, largest].payload_bytes_per_second,
                I2C_THROUGHPUT_SHARE * line_rate,
                f"{direction} bytes per second, {largest} bytes at {khz} kHz",
            )

    #   The simulated bus has no clock, so the speed makes no difference to it: the gain is
    #   checked on a real Device only.
    if len(measured) == len(MEASURED_SPEEDS_KHZ) and not on_simulator:
        slow, fast = MEASURED_SPEEDS_KHZ
        largest_read = max(size for k, d, size in rates if (k, d) == (slow, "read"))
        gain = (
            rates[fast, "read", largest_read].payload_bytes_per_second
            / rates[slow, "read", largest_read].payload_bytes_per_second
        )
        check.at_least(
            "I2CC-072",
            gain,
            I2C_SPEED_GAIN,
            f"read rate at {fast} kHz divided by the rate at {slow} kHz, {largest_read} bytes",
        )
