# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, Serial channel: the Setup that every TS-DRV-SER case shares.

The cases start from one Setup: "The OBMF-ICP driver is loaded and bound to the interface, and has
registered one tty for the Serial channel (TTY below).  The tty is in raw mode with echo off.  The
device config lists what the UART supports and what TX is wired to."  Three fixtures give a test
that:

    tty        path of the tty the driver registered, in raw mode at 115200 8N1
    uart       what the device config says the UART supports (``UartSettings``)
    tty_line   the line: inject bytes, capture TX, whichever way TX is wired (``TtyLine``)

The requirements ``agent_peer`` and ``loopback_peer`` choose the wiring.

The tty is found by following the links from the interface (``utils/uart/tty.py``).
"""

from __future__ import annotations

import pytest
from utils.device_config import DeviceConfig, UartSettings
from utils.driver import ensure_channel_enabled
from utils.obmf.channel0 import ChannelType
from utils.uart.tty import TtyLine, find_tty, prepare_tty
from utils.usb.bench import Bench
from utils.usb.usb import UsbLocation


@pytest.fixture
def tty(bound_location: UsbLocation) -> str:
    """The tty of the Serial channel, in raw mode at 115200 8N1 (see Setup)."""
    ensure_channel_enabled(bound_location, ChannelType.SERIAL, "serial")
    path = find_tty(bound_location)
    prepare_tty(path)
    return path


@pytest.fixture
def uart(device: DeviceConfig) -> UartSettings:
    """What the device config says the UART supports.  Skips when it has no Serial channel."""
    if device.uart is None:
        pytest.skip("the device config lists no Serial channel")
    return device.uart


@pytest.fixture
def tty_line(tty: str, uart: UartSettings, bench: Bench) -> TtyLine:
    """The UART line, wired as the device config says."""
    if uart.peer is None:
        pytest.skip("the device config does not say what TX is wired to (peer: agent|loopback)")
    agent = bench.uart_peer() if uart.peer == "agent" else None
    if uart.peer == "agent" and agent is None:
        pytest.skip("the device config says peer: agent and this bench has no UART peer")
    return TtyLine(tty, uart.peer, agent)
