# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Serial utilities the wire and driver prototypes call, run against the simulator.

``utils/obmf/serial_settings.py`` (which settings to write), ``utils/obmf/serial_line.py`` (the
UART line, for either wiring) and ``utils/uart/tty.py`` (the stty arguments).  Each test shows that
a utility does what its name says, so a failing serial test points at the Device and not at the
helper.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from simulator import registers as reg
from simulator.bench import SimulatorBench
from simulator.uart import SerialChannel as SimulatedSerialChannel
from utils.device_config import load_device_config
from utils.obmf.channel0 import read_register
from utils.obmf.configuration import serial_configuration
from utils.obmf.messages import byte_pattern
from utils.obmf.serial import SerialChannel, find_serial_channel, is_ack
from utils.obmf.serial_line import UartLine
from utils.obmf.serial_settings import (
    base_setting,
    flow_control_of,
    line_control,
    line_settings_of,
    settings_that_are_not_listed,
    settings_to_walk,
)
from utils.stimulus import LineSettings
from utils.uart.tty import stty_arguments, tty_settings_of
from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import WireInterface

OBMF_VER = reg.OBMF_VER
DEVICES = Path(__file__).resolve().parent.parent / "devices" / "simulator"
HUB_UART = load_device_config(DEVICES / "simulator_usb_hub.yaml").channels[2].uart


@pytest.fixture
def bench() -> SimulatorBench:
    return SimulatorBench()


@pytest.fixture
def link(bench: SimulatorBench) -> Iterator[WireInterface]:
    with bench.open() as wire_interface:
        yield wire_interface


@pytest.fixture
def serial(link: WireInterface) -> SerialChannel:
    return find_serial_channel(link)


@pytest.fixture
def loopback_line(link: WireInterface, serial: SerialChannel) -> UartLine:
    return UartLine(link, serial, "loopback", None)


@pytest.fixture
def agent_line(bench: SimulatorBench, link: WireInterface, serial: SerialChannel) -> UartLine:
    channel = bench.device().channel_of_type(SimulatedSerialChannel)
    channel.uart = replace(channel.uart, peer="agent")
    return UartLine(link, serial, "agent", bench.uart_peer())


# ------------------------------------------------------------ settings to write


def test_the_walk_starts_from_the_base_configuration_and_changes_one_field_at_a_time() -> None:
    walk = settings_to_walk(HUB_UART)

    assert walk[0] == base_setting(HUB_UART)
    assert base_setting(HUB_UART).data == serial_configuration(115200)
    labels = [setting.label for setting in walk]
    assert "parity space" in labels and "flow control dsr_dtr" in labels
    assert "9600 baud" in labels and "921600 baud" in labels  # the lowest and the highest listed
    assert "2 stop bits" not in labels  # the simulated UART lists 1 stop bit only


def test_the_unlisted_settings_are_the_defined_values_the_uart_does_not_list() -> None:
    unlisted = {setting.label for setting in settings_that_are_not_listed(HUB_UART)}

    assert unlisted == {"2 stop bits", "9599 baud", "921601 baud"}  # every parity, flow listed


def test_a_setting_names_its_fields_in_the_encoding_of_table_78() -> None:
    data = serial_configuration(57600, stop_bits=2, line_control=line_control("even", "rts_cts"))

    assert line_settings_of(data) == LineSettings(57600, 8, 2, "even")
    assert flow_control_of(data) == "rts_cts"


# ------------------------------------------------------------------ stty


def test_stty_arguments_ask_for_the_configuration() -> None:
    data = serial_configuration(9600, stop_bits=2, line_control=line_control("mark", "rts_cts"))

    assert stty_arguments(data) == [
        "9600", "cs8", "cstopb", "parenb", "parodd", "cmspar", "crtscts", "-ixon", "-ixoff"
    ]  # fmt: skip


def test_dsr_dtr_has_no_termios_flag() -> None:
    data = serial_configuration(9600, line_control=line_control("none", "dsr_dtr"))

    assert stty_arguments(data) is None
    assert tty_settings_of(data) is None


def test_tty_settings_are_what_stty_shows_once_the_configuration_is_applied() -> None:
    data = serial_configuration(230400, line_control=line_control("odd", "xon_xoff"))

    shown = tty_settings_of(data)

    assert (shown.baud, shown.parity, shown.flow_control) == (230400, "odd", "xon_xoff")


# ------------------------------------------------------------------ the line


def test_a_drained_line_keeps_answering_after_other_traffic(
    loopback_line: UartLine, link: WireInterface
) -> None:
    loopback_line.transmit(b"def")  # its returned characters arrive after the response
    loopback_line.drain()
    read_register(link, OBMF_VER, 2)  # what a fixture's teardown does

    loopback_line.transmit(b"x")
    loopback_line.collect()

    assert loopback_line.capture() == b"defx"


def test_a_returned_request_passed_over_unanswered_blocks_the_next_one(
    loopback_line: UartLine, link: WireInterface
) -> None:
    # The hazard that ``drain`` guards against: one outstanding request per channel.
    loopback_line.transmit(b"def")
    read_register(link, OBMF_VER, 2)  # reads the echo of 'def' and passes over it

    loopback_line.transmit(b"x")
    loopback_line.collect()

    assert b"x" not in loopback_line.capture()


def test_drain_answers_a_request_that_a_register_read_passed_over(
    loopback_line: UartLine, link: WireInterface
) -> None:
    loopback_line.transmit(b"def")
    read_register(link, OBMF_VER, 2)  # reads the echo of 'def' and passes over it
    loopback_line.drain()

    loopback_line.transmit(b"x")
    loopback_line.collect()

    assert loopback_line.capture() == b"defx"


def test_flushing_bulk_in_frees_a_channel_that_waits_for_an_answer(
    loopback_line: UartLine, link: WireInterface
) -> None:
    # Only a flush (class spec §8.2) or a bus reset gets a channel past a request nobody answered.
    loopback_line.transmit(b"def")
    read_register(link, OBMF_VER, 2)  # passes over the echo of 'def'
    bulk_in = link.obmf_interface().endpoints(TransferType.BULK, Direction.IN)[0]
    link.clear_halt(bulk_in.b_endpoint_address)
    link.passed_over.clear()  # the flushed request is gone; nobody is left to answer it

    loopback_line.transmit(b"x")
    loopback_line.collect()

    assert loopback_line.capture() == b"x"


def test_a_loopback_returns_what_was_transmitted(loopback_line: UartLine) -> None:
    characters = byte_pattern(300)

    responses = loopback_line.transmit_in_requests(characters)
    loopback_line.collect()

    assert all(is_ack(response) for response in responses)
    assert loopback_line.capture() == characters


def test_a_response_that_arrives_after_returned_characters_loses_none(
    loopback_line: UartLine,
) -> None:
    loopback_line.transmit(b"abc")  # the returned request may arrive before the response
    loopback_line.transmit(b"def")

    loopback_line.collect()

    assert loopback_line.capture() == b"abcdef"


def test_a_loopback_returns_a_break_as_a_break_detected_request(loopback_line: UartLine) -> None:
    loopback_line.inject(b"ab")
    loopback_line.inject_break()
    loopback_line.inject(b"cd")

    received = loopback_line.collect()

    assert received.characters == b"abcd"
    assert received.breaks == 1 and loopback_line.breaks_on_tx() == 1


def test_an_agent_hears_the_transmitted_characters_and_the_breaks(agent_line: UartLine) -> None:
    agent_line.transmit(b"hello")
    agent_line.generate_break()

    assert agent_line.capture() == b"hello"
    assert agent_line.breaks_on_tx() == 1


def test_an_agent_speaks_without_the_host_transmitting(agent_line: UartLine) -> None:
    agent_line.inject(b"login:")
    agent_line.inject_break()

    received = agent_line.collect()

    assert received.characters == b"login:" and received.breaks == 1
    assert agent_line.capture() == b""  # nothing was transmitted


def test_clear_forgets_what_was_collected(loopback_line: UartLine) -> None:
    loopback_line.transmit(b"x")
    loopback_line.collect()

    loopback_line.clear()

    assert loopback_line.capture() == b"" and loopback_line.received.requests == []
