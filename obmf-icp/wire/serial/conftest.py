# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, Serial channel: the Setup that every serial test case shares.

The test cases start from one Setup: "A Serial channel is enabled and configured to 115200 baud,
8 data bits, 1 stop bit, no parity, no flow control.  The device config lists what the UART
supports and what TX is wired to."  Four fixtures give a test that:

    serial       the enabled Serial channel, in the base configuration
    uart         what the device config says the UART supports (``UartSettings``)
    uart_line    the line: inject characters or a break, collect what the Device sends, and
                 capture the TX line, whichever way TX is wired (``UartLine``)
    line_control_restored   SERIAL_CONTROL is written back to 0x00 at teardown

The device config keys that decide which cases run (``peer``, ``rx_buffer``, ``carrier_detect``,
``line_override``) are the requirements ``agent_peer`` to ``line_override`` in ``requires.py``.

A test that needs a logic analyser on the TX line is in ``manual/serial``.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from utils.device_config import DeviceConfig, UartSettings
from utils.obmf.channel0 import ERRATA1_HEADER, write_register
from utils.obmf.configuration import request_error_clear, write_and_apply_configuration
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.obmf.serial_line import UartLine
from utils.obmf.serial_settings import base_setting
from utils.params import IDLE_WINDOW_S
from utils.usb.bench import Bench
from utils.usb.usb import WireInterface


@pytest.fixture
def uart(device: DeviceConfig) -> UartSettings:
    """What the device config says the UART supports.  Skips when it has no Serial channel."""
    if device.uart is None:
        pytest.skip("the device config lists no Serial channel")
    return device.uart


@pytest.fixture
def serial(
    link: WireInterface, default_configuration: None, uart: UartSettings
) -> Iterator[SerialChannel]:
    """The Serial channel, enabled and applied with the base configuration (see Setup).

    At teardown the base configuration is applied again and the error flag cleared: a test that
    wrote a refused configuration must not leave it in the buffer for the next one.
    """
    try:
        channel = find_serial_channel(link)
    except LookupError:
        pytest.skip("the Device lists no Serial channel")
    write_and_apply_configuration(link, channel, base_setting(uart).data)
    yield channel
    write_and_apply_configuration(link, channel, base_setting(uart).data)
    request_error_clear(link, channel)


@pytest.fixture
def uart_line(
    link: WireInterface, serial: SerialChannel, uart: UartSettings, bench: Bench
) -> Iterator[UartLine]:
    """The UART line, wired as the device config says.

    Whatever an earlier test left is answered and forgotten.  At teardown the line is drained
    again: the characters a loopback returns for the last transmit arrive after its response,
    and the register traffic of the other fixtures' teardown would pass over them unanswered,
    which blocks the Device (one outstanding request per channel).  The peer's hold on the
    transmitter is released first: a test that held it and then failed must not leave it held
    for the next test, which would then fail for that reason.
    """
    if uart.peer is None:
        pytest.skip("the device config does not say what TX is wired to (peer: agent|loopback)")
    agent = bench.uart_peer() if uart.peer == "agent" else None
    if uart.peer == "agent" and agent is None:
        pytest.skip("the device config says peer: agent and this bench has no UART peer")
    line = UartLine(link, serial, uart.peer, agent)
    line.drain(IDLE_WINDOW_S)  # a request left by an earlier test would count as this one's
    line.clear()
    yield line
    if agent is not None:
        agent.release_transmitter()
    line.drain(IDLE_WINDOW_S)


@pytest.fixture
def line_control_restored(link: WireInterface, serial: SerialChannel) -> Iterator[None]:
    """Both overrides disabled again at teardown (SERIAL_CONTROL = 0x00)."""
    yield
    write_register(link, serial.base + ERRATA1_HEADER.specific_control, bytes(1))
