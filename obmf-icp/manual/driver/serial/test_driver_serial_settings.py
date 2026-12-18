# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, Serial channel: line settings measured on the TX line.

Test spec: TS-DRV-SER-002.  The other two cases of the group, which need no equipment, are in
``driver/serial/test_driver_serial_settings.py``.
"""

from __future__ import annotations

import pytest
from driver.serial.settings import set_rate
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.serial_settings import MEASURED_BAUDS, baud_rates_covered
from utils.params import BAUD_TOLERANCE
from utils.stimulus import LineAnalyser
from utils.uart.tty import write_to_tty

MEASUREMENT_PATTERN = b"\x55" * 16


# TS-DRV-SER-002  Baud rate accuracy through the tty  [Mandatory when present]
# Covers: SER-002
# Run: manual
# Needs: linux-driver, tty-tools, logic-analyser
@pytest.mark.known_issue(
    "KI-6", reason="serial settings are not writable; the Host writes no configuration"
)
def test_baud_rate_accuracy_through_the_tty(
    tty: str, uart: UartSettings, line_analyser: LineAnalyser, check: Checks
) -> None:
    # Setup
    #   The driver has registered the tty (fixture `tty`).  A logic analyser is on the TX line.
    def write_measurement_pattern() -> None:
        write_to_tty(tty, MEASUREMENT_PATTERN)

    # Steps
    for rate in baud_rates_covered(uart, MEASURED_BAUDS):
        # 1. Set the rate with stty.
        set_rate(tty, rate)

        # 2. Write 16 characters 0x55 to the TTY and measure the bit time.
        bit_time_s = line_analyser.bit_time_s(write_measurement_pattern)

        # Checks
        expected_s = 1 / rate
        check.in_range(
            "SER-002",
            bit_time_s,
            expected_s * (1 - BAUD_TOLERANCE),
            expected_s * (1 + BAUD_TOLERANCE),
            f"bit time in seconds at {rate} baud",
        )
