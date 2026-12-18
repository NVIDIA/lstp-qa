# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, Serial channel: the UART bit time while the other channels are saturated.

Test spec: TS-WIRE-STRS-014.

PROTOTYPE.  The body is the readable pseudo-code of the final test, written against helpers named
and documented in ``utils/obmf/traffic.py`` and not yet written.  The test is skipped with
``reason="not implemented"`` until they are.

It is a manual test because the bit time is measured with a logic analyser on the TX line, which
the simulator does not have (``bench.line_analyser()`` returns ``None`` there).  TS-WIRE-SER-003
measures the same bit time on an idle Device; this case repeats it under load.  The tolerance is
the 2 percent of SER-002.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.configuration import serial_configuration, write_and_apply_configuration
from utils.obmf.multichannel import DataChannels
from utils.obmf.serial import SerialChannel
from utils.obmf.serial_line import UartLine
from utils.obmf.serial_settings import MEASURED_BAUDS, baud_rates_covered
from utils.obmf.traffic import saturate_gpio_and_i2c
from utils.params import BAUD_TOLERANCE, SAMPLE_COUNT
from utils.stimulus import LineAnalyser
from utils.usb.usb import WireInterface

MEASUREMENT_PATTERN = b"\x55" * 16  # alternating bits: every bit is one bit time long
ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")


# TS-WIRE-STRS-014  UART bit time under combined load  [Mandatory when present]
# Covers: STRS-017
# Needs: usb-host, logic-analyser
# Run: bench
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires(*ALL_THREE)
def test_uart_bit_time_under_combined_load(
    link: WireInterface,
    channels: DataChannels,
    serial: SerialChannel,
    uart: UartSettings,
    uart_line: UartLine,
    line_analyser: LineAnalyser,
    check: Checks,
    record_property,
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus. A logic analyser is on the UART TX line (fixture
    #   `line_analyser`).
    configured_baud = baud_rates_covered(uart, MEASURED_BAUDS)[-1]  # the highest rate measured
    expected_s = 1 / configured_baud

    def send_measurement_pattern() -> None:
        uart_line.transmit(MEASUREMENT_PATTERN)

    # Steps
    # 1. Write the highest baud rate that TS-WIRE-SER-003 measures and apply it. Start sending
    #    maximum-size requests on GPIO and on I2C Controller, one after another and in parallel.
    write_and_apply_configuration(link, serial, serial_configuration(configured_baud))
    bit_times_under_load: list[float] = []
    with saturate_gpio_and_i2c(link, channels):
        # 2. While they run, transmit 16 characters 0x55 on Serial and measure the bit time on
        #    the TX line. Repeat SAMPLE_COUNT times.
        for _ in range(SAMPLE_COUNT):
            bit_times_under_load.append(line_analyser.bit_time_s(send_measurement_pattern))

    # 3. Stop the load. Measure the bit time once more with the Device idle.
    idle_bit_time_s = line_analyser.bit_time_s(send_measurement_pattern)
    record_property("idle_bit_time_s", idle_bit_time_s)
    record_property(
        "worst_loaded_bit_time_s", max(bit_times_under_load, key=lambda t: abs(t - expected_s))
    )

    # Checks
    for index, bit_time_s in enumerate(bit_times_under_load):
        check.in_range(
            "STRS-017",
            bit_time_s,
            expected_s * (1 - BAUD_TOLERANCE),
            expected_s * (1 + BAUD_TOLERANCE),
            f"bit time in seconds under load, sample {index}, at {configured_baud} baud",
        )
