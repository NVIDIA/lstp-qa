# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, Serial channel: what the UART line really does, measured with a logic analyser.

Test spec: TS-WIRE-SER-002, 003.  Bench only: the simulator has no time on a line, so
``bench.line_analyser()`` returns ``None`` there and both tests skip.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.configuration import (
    apply_configuration_and_settle,
    read_channel_state,
    serial_configuration,
    write_and_apply_configuration,
    write_configuration,
)
from utils.obmf.serial import SerialChannel
from utils.obmf.serial_line import UartLine
from utils.obmf.serial_settings import (
    MEASURED_BAUDS,
    another_setting,
    baud_rates_covered,
    line_settings_of,
)
from utils.params import BAUD_TOLERANCE
from utils.stimulus import LineAnalyser
from utils.usb.usb import WireInterface

MEASUREMENT_PATTERN = b"\x55" * 16  # alternating bits: every bit is one bit time long


# TS-WIRE-SER-002  Line settings change only on apply  [Mandatory when present]
# Covers: SER-013
# Run: manual
# Needs: usb-host, logic-analyser
@pytest.mark.requires("serial_channel")
def test_line_settings_change_only_on_apply(
    link: WireInterface,
    serial: SerialChannel,
    uart: UartSettings,
    uart_line: UartLine,
    line_analyser: LineAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   A logic analyser is on the TX line (fixture `line_analyser`).
    different = another_setting(uart)

    def send_measurement_pattern() -> None:
        uart_line.transmit(MEASUREMENT_PATTERN)

    # Steps
    # 1. Measure the running speed, data bits, stop bits and parity with the analyser.
    running = line_analyser.line_settings(send_measurement_pattern)

    # 2. Write a different speed, data bits, stop bits, parity and flow control.  Do not apply.
    #    Measure again.
    write_configuration(link, serial, different.data)
    after_write = line_analyser.line_settings(send_measurement_pattern)

    # 3. Set APPLY_CONFIGURATION.  Measure again.
    apply_configuration_and_settle(link, serial)
    after_apply = line_analyser.line_settings(send_measurement_pattern)

    # Checks
    check.equal(
        "SER-013",
        after_write,
        running,
        "line settings measured after the write, which must not have changed the line",
    )
    check.equal(
        "SER-013",
        after_apply,
        line_settings_of(different.data),
        f"line settings measured after the apply ({different.label})",
    )


# TS-WIRE-SER-003  Baud rate accuracy  [Mandatory when present]
# Covers: SER-002
# Run: manual
# Needs: usb-host, logic-analyser
# A rate that is not listed is not tried here; TS-WIRE-SER-004 covers it.
@pytest.mark.requires("serial_channel")
def test_baud_rate_accuracy(
    link: WireInterface,
    serial: SerialChannel,
    uart: UartSettings,
    uart_line: UartLine,
    line_analyser: LineAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   A logic analyser is on the TX line (fixture `line_analyser`).
    def send_measurement_pattern() -> None:
        uart_line.transmit(MEASUREMENT_PATTERN)

    # Steps
    for rate in baud_rates_covered(uart, MEASURED_BAUDS):
        # 1. Write the rate and apply.
        write_and_apply_configuration(link, serial, serial_configuration(rate))
        state = read_channel_state(link, serial)

        # 2. Send 16 characters 0x55 and measure the bit time on the TX line.
        bit_time_s = line_analyser.bit_time_s(send_measurement_pattern)

        # Checks
        expected_s = 1 / rate
        check.equal("SER-002", state.configuration_valid, True, f"CONFIGURATION_VALID at {rate}")
        check.in_range(
            "SER-002",
            bit_time_s,
            expected_s * (1 - BAUD_TOLERANCE),
            expected_s * (1 + BAUD_TOLERANCE),
            f"bit time in seconds at {rate} baud",
        )
