# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated UART with an agent at the other end.

The device file is ``devices/simulator/simulator_uart_agent.yaml``.

The wire tests show what the host sees; these show the model: what the buffers and the lines do
when the agent sends, holds the transmitter or drops the carrier.
"""

from __future__ import annotations

import struct
from dataclasses import replace
from pathlib import Path

import pytest
from simulator import registers as reg
from simulator.config import load_hub_settings
from simulator.device import Device
from simulator.messages import Message, Status
from simulator.uart import (
    CONTROL_RX_OVERRIDE,
    CONTROL_RX_STATE,
    CONTROL_TX_OVERRIDE,
    OPERATION_CARRIER_DOWN,
    OPERATION_OVERRUN,
    REQUEST,
    SerialChannel,
)

DEVICES = Path(__file__).parent.parent / "devices" / "simulator"
SERIAL = 3
RX_BUFFER = 1024  # simulator_uart_agent.yaml
TX_BUFFER = 64
MAX_REQUESTS = RX_BUFFER + 2  # more requests than the buffer has characters are never needed
XON_XOFF = 1
FLOW_CONTROL_SHIFT = 4


class Host:
    """The host side: what the Device sent, and the answers the host gives."""

    def __init__(self, hub: Device) -> None:
        self.hub = hub
        self.sent: list[Message] = []
        hub.send_to_host = lambda message: self.sent.append(message) or True

    def answer_everything(self) -> list[Message]:
        """Answer each request in turn (the Device sends one at a time); return all of them.

        The loop is bounded: a Device that keeps sending (a receive buffer that never drains)
        fails here instead of hanging the test run.
        """
        for answered in range(MAX_REQUESTS):
            if answered == len(self.sent):
                return list(self.sent)
            self.hub.handle(Message(SERIAL, 0, True, bytes([0, 0, 0])))
        pytest.fail(f"the Device is still sending after {MAX_REQUESTS} requests")


@pytest.fixture
def uart() -> SerialChannel:
    hub = Device(load_hub_settings(DEVICES / "simulator_uart_agent.yaml"))
    slot = reg.channel_slot(SERIAL - 1)
    control = bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY])
    address = struct.pack("<I", slot + reg.ERRATA1_HEADER.control)
    reply = hub.handle(Message(0, 0, False, bytes([1, 0]) + address + control))
    assert reply is not None and reply.status == Status.SUCCESS
    return hub.channel_of_type(SerialChannel)


@pytest.fixture
def host(uart: SerialChannel) -> Host:
    return Host(uart.host)


@pytest.fixture
def loopback_uart() -> SerialChannel:
    """The UART of ``simulator_uart_agent`` with TX wired to RX instead of to the agent."""
    settings = load_hub_settings(DEVICES / "simulator_uart_agent.yaml")
    channels = tuple(
        replace(channel, uart=replace(channel.uart, peer="loopback")) if channel.uart else channel
        for channel in settings.channels
    )
    hub = Device(replace(settings, channels=channels))
    slot = reg.channel_slot(SERIAL - 1)
    control = bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY])
    address = struct.pack("<I", slot + reg.ERRATA1_HEADER.control)
    hub.handle(Message(0, 0, False, bytes([1, 0]) + address + control))
    return hub.channel_of_type(SerialChannel)


def operations(messages: list[Message]) -> list[int]:
    return [message.payload[0] for message in messages]


def transmit(uart: SerialChannel, characters: bytes) -> tuple[int, bytes]:
    return uart.handle(REQUEST.pack(0, len(characters)) + characters)


def characters_in(messages: list[Message]) -> int:
    return sum(struct.unpack_from("<H", m.payload, 1)[0] for m in messages)


def test_characters_the_host_has_not_read_fill_the_receive_buffer(
    uart: SerialChannel, host: Host
) -> None:
    uart.receive(bytes(RX_BUFFER + 10))

    messages = host.answer_everything()
    assert characters_in(messages) == RX_BUFFER
    assert operations(messages)[-1] == OPERATION_OVERRUN


def test_the_host_answering_makes_room_in_the_receive_buffer(
    uart: SerialChannel, host: Host
) -> None:
    uart.receive(bytes(RX_BUFFER))
    host.answer_everything()
    host.sent.clear()

    uart.receive(bytes(10))

    assert operations(host.answer_everything()) == [0]


def test_a_held_transmitter_keeps_the_characters_until_it_is_released(uart: SerialChannel) -> None:
    uart.applied = xon_xoff_configuration(uart)
    uart.hold_transmitter()

    status, answer = transmit(uart, b"abc")
    assert (status, answer[0]) == (Status.SUCCESS, 0)  # ACK
    assert bytes(uart.transmitted) == b""

    uart.release_transmitter()
    assert bytes(uart.transmitted) == b"abc"


def test_a_full_transmit_buffer_answers_nack_with_the_characters_taken(uart: SerialChannel) -> None:
    uart.applied = xon_xoff_configuration(uart)
    uart.hold_transmitter()

    _, answer = transmit(uart, bytes(TX_BUFFER + 5))

    answer_code, taken = struct.unpack("<BH", answer)
    assert (answer_code, taken) == (1, TX_BUFFER)  # NACK


def test_without_flow_control_a_hold_does_not_stop_the_transmitter(uart: SerialChannel) -> None:
    uart.hold_transmitter()

    transmit(uart, b"abc")

    assert bytes(uart.transmitted) == b"abc"


def test_dropping_the_carrier_sends_one_event(uart: SerialChannel, host: Host) -> None:
    uart.drop_carrier()

    assert operations(host.sent) == [OPERATION_CARRIER_DOWN]


def test_an_overridden_rx_line_shows_its_state_bit_and_receives_nothing(
    uart: SerialChannel, host: Host
) -> None:
    uart.specific_control = CONTROL_RX_OVERRIDE  # RX_STATE is 0: the line is held low

    uart.receive(b"abc")

    assert not uart.line_is_high("rx")
    assert host.sent == []
    uart.specific_control = CONTROL_RX_OVERRIDE | CONTROL_RX_STATE
    assert uart.line_is_high("rx")


def test_an_overridden_tx_line_does_not_carry_characters(uart: SerialChannel) -> None:
    uart.specific_control = CONTROL_TX_OVERRIDE

    transmit(uart, b"abc")

    assert bytes(uart.transmitted) == b""


def xon_xoff_configuration(uart: SerialChannel) -> bytes:
    """The applied configuration of the UART with XON/XOFF flow control."""
    speed, data_bits, stop_bits, line = struct.unpack("<IBBB", uart.applied)
    return struct.pack("<IBBB", speed, data_bits, stop_bits, line | XON_XOFF << FLOW_CONTROL_SHIFT)


# ---- with TX wired to RX (``peer: loopback``): the characters come back when they reach TX
def test_loopback_returns_the_characters_that_reach_tx(loopback_uart: SerialChannel) -> None:
    host = Host(loopback_uart.host)

    transmit(loopback_uart, b"abc")

    assert characters_in(host.sent) == 3


def test_loopback_returns_nothing_for_characters_an_overridden_tx_keeps_off_the_line(
    loopback_uart: SerialChannel,
) -> None:
    host = Host(loopback_uart.host)
    loopback_uart.specific_control = CONTROL_TX_OVERRIDE

    transmit(loopback_uart, b"abc")

    assert host.sent == []


def test_loopback_returns_held_characters_when_the_transmitter_is_released(
    loopback_uart: SerialChannel,
) -> None:
    host = Host(loopback_uart.host)
    loopback_uart.applied = xon_xoff_configuration(loopback_uart)
    loopback_uart.hold_transmitter()

    transmit(loopback_uart, b"abc")
    assert host.sent == []  # they wait in the transmit buffer, not on the line

    loopback_uart.release_transmitter()
    assert characters_in(host.sent) == 3
