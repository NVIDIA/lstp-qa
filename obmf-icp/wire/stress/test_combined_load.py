# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, stress: what saturating all channels costs each of them.

Test spec: TS-WIRE-STRS-013.

Unlike the aggregate benchmark (TS-WIRE-STRS-007), which checks the total, this compares each
channel with *itself* alone, so a channel that collapses under load shows even when the total is
acceptable.  The share is a placeholder (``utils/params.py``, open question OQ-17).  The Serial
rate is bounded by the baud rate, so it is the channel least affected by the others.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.multichannel import DataChannels
from utils.obmf.traffic import channel_rates
from utils.params import LOADED_RATE_SHARE, MEASUREMENT_TIME_S
from utils.usb.usb import WireInterface

ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")


# TS-WIRE-STRS-013  Throughput alone and under combined load  [Mandatory]
# Covers: STRS-016
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_throughput_alone_and_under_combined_load(
    link: WireInterface, channels: DataChannels, on_simulator: bool, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.

    # Steps
    # 1. For MEASUREMENT_TIME each, send maximum-size requests on GPIO, on I2C Controller and on
    #    Serial, one channel at a time. Count requests and payload bytes of each.
    alone = channel_rates(link, channels, together=False, seconds=MEASUREMENT_TIME_S)

    # 2. For MEASUREMENT_TIME, keep one maximum-size request outstanding on each of the three
    #    channels at once. Count requests and payload bytes of each.
    loaded = channel_rates(link, channels, together=True, seconds=MEASUREMENT_TIME_S)

    # 3. Check the status and data of every response of both phases. Record the rates alone and
    #    loaded, and their ratio, for each channel.
    for name in alone.rates:
        record_property(f"{name}_alone_requests_per_second", alone.rates[name].requests_per_second)
        record_property(
            f"{name}_loaded_requests_per_second", loaded.rates[name].requests_per_second
        )
        record_property(
            f"{name}_alone_payload_bytes_per_second", alone.rates[name].payload_bytes_per_second
        )
        record_property(
            f"{name}_loaded_payload_bytes_per_second", loaded.rates[name].payload_bytes_per_second
        )

    # Checks
    #   A zero baseline would make any loaded rate pass. Individual zero-count NACKs are
    #   valid back pressure, but the Device must accept characters in both phases.
    for phase, result in (("alone", alone), ("loaded", loaded)):
        check.true(
            "STRS-016",
            result.rates["serial"].payload_bytes_per_second > 0,
            f"Serial accepted at least one character when {phase}",
        )

    #   The in-process simulator has no device time, so its rates are the host loop's: the share
    #   is compared on a real Device only. Every response is checked everywhere.
    for name in alone.rates if not on_simulator else ():
        check.at_least(
            "STRS-016",
            loaded.rates[name].requests_per_second,
            LOADED_RATE_SHARE * alone.rates[name].requests_per_second,
            f"{name} requests per second when all three are loaded",
        )
        check.at_least(
            "STRS-016",
            loaded.rates[name].payload_bytes_per_second,
            LOADED_RATE_SHARE * alone.rates[name].payload_bytes_per_second,
            f"{name} payload bytes per second when all three are loaded",
        )
    check.equal("STRS-016", alone.mismatches + loaded.mismatches, [], "wrong responses")
