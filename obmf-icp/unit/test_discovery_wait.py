# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The driver run waits for the driver to log that discovery ended, not for a quiet device list."""

from __future__ import annotations

import pytest
from utils.driver import DISCOVERY_ENDS, _discovery_reports
from utils.linux.kernel_log import KernelLog
from utils.usb.usb import UsbLocation

LOCATION = UsbLocation(bus=3, ports=(1,), sysfs_name="3-1:1.0")
INTERFACE = LOCATION.sysfs_name

BIND_LINES = [
    f"[1.0] obmf {INTERFACE}: channel 1: type 0x2 role 0 name 'HUB_GPIO' status 0x321",
    f"[1.1] obmf {INTERFACE}: OBMF-ICP 1.0 device ffff:0001 'Hub', 4 channels",
    f"[1.1] obmf {INTERFACE}: OBMF-ICP 1.0 device 'Hub' (layout errata1): GPIO ch1 'HUB_GPIO'",
]


def log_of(lines: list[str]) -> KernelLog:
    return KernelLog(dmesg=["printf", "%s\n", *lines])


@pytest.mark.parametrize(
    "line",
    [
        "OBMF-ICP 1.0 device ffff:0001 'Hub', 4 channels",
        "discovery failed (layout errata1): -ENODEV",
        "unsupported OBMF-ICP version 2.0",
        "channel 0 changed during discovery",
    ],
)
def test_the_lines_that_end_a_discovery(line: str) -> None:
    assert DISCOVERY_ENDS.search(line)


def test_a_channel_line_does_not_end_a_discovery() -> None:
    assert not DISCOVERY_ENDS.search("channel 1: type 0x2 role 0 name 'HUB_GPIO'")


def test_the_reports_of_the_interface_are_counted() -> None:
    other = "[1.2] obmf 3-2:1.0: OBMF-ICP 1.0 device ffff:0001 'Other', 4 channels"
    assert _discovery_reports(LOCATION, log_of([*BIND_LINES, other])) == 2
