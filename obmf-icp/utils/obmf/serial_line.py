# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The UART as a test sees it, whatever its TX pin is wired to (``UartLine``).

Two wirings exist (device config ``peer``):

  agent     TX goes to another party.  ``inject`` asks the ``UartPeer`` to send, and ``capture``
            is what the peer received on its side.
  loopback  TX is wired back to RX.  ``inject`` transmits, because that is the only way to put
            characters on RX, and ``capture`` is what came back on RX.

So a test says "inject these characters, capture the line" and reads the same on both.  A test
that is about one wiring (``TS-WIRE-SER-019`` loopback, ``TS-WIRE-SER-020`` agent) says so in its
requirement and uses the peer or the transmit request itself.

What the Device sends to the host (received characters and events) is a Serial request of the
Device's own, RqResp 0 (Table 22).  ``collect`` reads those from Bulk IN and answers each with
ACK, the way the Host driver does.  A request that is not answered holds up the next one.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field


from utils.device_config import UartSettings
from utils.params import IDLE_WINDOW_S, SILENCE_WINDOW_S
from utils.stimulus import UartPeer
from utils.usb.usb import Speed, SpeedControl, UsbTimeout, WireInterface

from .channel0 import write_default_configuration
from .configuration import write_and_apply_configuration
from .errors import ObmfError
from .messages import HEADER, RESPONSE_BIT, RESPONSE_WAIT_S, Message, Status, parse_message
from .serial_settings import base_setting
from .serial import (
    ACK,
    EVENT_BREAK_DETECTED,
    EVENT_CARRIER_DOWN,
    EVENT_TRANSMIT_OVERRUN,
    TRANSMIT_HEADER_SIZE,
    SerialChannel,
    break_request,
    find_serial_channel,
    transmit_request,
)


def lines_at_each_speed(
    control: SpeedControl | None,
    speeds: Sequence[Speed],
    uart: UartSettings,
    agent: UartPeer | None,
) -> Iterator[tuple[str, UartLine]]:
    """The line again at each USB speed the Device claims, for a case that repeats per speed.

    Each link is closed when the caller asks for the next line.  Nothing is yielded when the
    bench has no ``control``: the caller has run the case at the default speed already.
    """
    if control is None:
        return
    for speed in speeds:
        with control.connect_at(speed) as link:
            write_default_configuration(link)
            channel = find_serial_channel(link)
            write_and_apply_configuration(link, channel, base_setting(uart).data)
            yield f"{speed.value} speed", UartLine(link, channel, uart.peer, agent)


@dataclass(frozen=True)
class SerialRequest:
    """One Serial request that the Device sent: characters, or an event, or both."""

    operation: int  # byte 0: event bits 1 to 3 (bit 0 is Generate Break, host to Device only)
    count: int  # Character Count, bytes 2:1
    characters: bytes
    size: int  # the Size field of the message header
    message: Message

    @property
    def is_break(self) -> bool:
        return bool(self.operation & EVENT_BREAK_DETECTED)

    @property
    def is_overrun(self) -> bool:
        return bool(self.operation & EVENT_TRANSMIT_OVERRUN)

    @property
    def is_carrier_down(self) -> bool:
        return bool(self.operation & EVENT_CARRIER_DOWN)

    @property
    def has_event(self) -> bool:
        return bool(
            self.operation & (EVENT_BREAK_DETECTED | EVENT_TRANSMIT_OVERRUN | EVENT_CARRIER_DOWN)
        )


def parse_serial_request(message: Message) -> SerialRequest:
    """Split the payload of a Serial request (Table 22): operation, count, characters."""
    if message.rq_resp or message.status != Status.SUCCESS:
        raise ObmfError(f"expected a Serial request, received {message.raw.hex(' ')}")
    if len(message.payload) < TRANSMIT_HEADER_SIZE:
        raise ObmfError("Serial request lacks a complete Character Count")
    operation, count = struct.unpack_from("<BH", message.payload)
    characters = message.payload[TRANSMIT_HEADER_SIZE:]
    if message.size != len(message.payload) or count != len(characters):
        raise ObmfError(
            f"Serial request Size {message.size}, Character Count {count}, "
            f"received {len(characters)} characters; cannot ACK that count"
        )
    return SerialRequest(
        operation=operation, count=count, characters=characters, size=message.size, message=message
    )


def ack_response(serial: SerialChannel, request: SerialRequest) -> bytes:
    """The answer to a request of the Device's: ACK with Accepted Character Count = its count."""
    payload = struct.pack("<BH", ACK, request.count)
    return HEADER.pack(serial.number, RESPONSE_BIT | Status.SUCCESS, len(payload)) + payload


@dataclass
class Received:
    """Requests the Device sent, in the order they arrived."""

    requests: list[SerialRequest] = field(default_factory=list)

    @property
    def characters(self) -> bytes:
        """The Character Data of every request, joined."""
        return b"".join(request.characters for request in self.requests)

    @property
    def breaks(self) -> int:
        """How many requests have Break detected set."""
        return sum(request.is_break for request in self.requests)

    @property
    def events(self) -> list[SerialRequest]:
        """The requests that have any event bit set."""
        return [request for request in self.requests if request.has_event]


class UartLine:
    """The Serial channel's UART and what its TX pin is wired to (see the module docstring)."""

    def __init__(
        self, link: WireInterface, serial: SerialChannel, peer: str, agent: UartPeer | None
    ) -> None:
        self.link = link
        self.serial = serial
        self.peer = peer  # "agent" or "loopback"
        self.agent = agent  # the UART peer; None for a loopback
        self.received = Received()  # everything the Device sent since the last clear
        if agent is not None:
            agent.clear()

    # ---- to the Device
    def transmit(self, characters: bytes) -> Message:
        """Send one transmit request and return its response."""
        return self.exchange(transmit_request(self.serial, characters))

    def exchange(self, request: bytes) -> Message:
        """Send one request on the Serial channel and return its response.

        With a loopback the characters can come back before the response does.  A request of the
        Device's that arrives first is kept for ``capture`` and answered with ACK, not dropped.
        A message of another channel is not this line's to answer: it goes to
        ``link.passed_over`` for its owner.
        """
        self.link.send_message(request)
        while True:
            try:
                bulk = self.link.read_message(RESPONSE_WAIT_S)
            except UsbTimeout:
                raise ObmfError(f"no response within {RESPONSE_WAIT_S} s to {request[:8].hex()}...")
            message = parse_message(bulk.data)
            if message.channel != self.serial.number:
                self.link.passed_over.append(bulk)
            elif message.rq_resp == 0:
                self._take(message)
            else:
                return message

    def transmit_in_requests(self, characters: bytes) -> list[Message]:
        """Send the characters in transmit requests that fit MAX_REQUEST_PAYLOAD_SIZE.

        Returns every response.  The caller checks them; a refused request is not retried.
        """
        room = self.serial.max_request - TRANSMIT_HEADER_SIZE
        return [
            self.transmit(characters[start : start + room])
            for start in range(0, len(characters), room)
        ]

    def generate_break(self) -> Message:
        """Send a Serial request with Generate Break set and return its response."""
        return self.exchange(break_request(self.serial))

    # ---- onto the RX line
    def inject(self, characters: bytes) -> None:
        """Put the characters on RX: the agent sends them, or with a loopback they are
        transmitted and come back.  Transmit responses are not checked here."""
        if self.agent is not None:
            self.agent.send(characters)
        else:
            self.transmit_in_requests(characters)

    def inject_break(self) -> None:
        """Put a break on RX: the agent sends one, or with a loopback Generate Break returns."""
        if self.agent is not None:
            self.agent.send_break()
        else:
            self.generate_break()

    # ---- from the Device
    def collect(self, quiet_s: float = SILENCE_WINDOW_S) -> Received:
        """Read the Device's Serial requests until none arrives for ``quiet_s``; answer each ACK.

        Returns ``received``: every request since the last ``clear``, including those that
        arrived while a response was awaited.  Messages of other channels are left in
        ``link.passed_over``.
        """
        while True:
            try:
                bulk = self.link.read_message(quiet_s)
            except UsbTimeout:
                return self.received
            message = parse_message(bulk.data)
            if message.channel != self.serial.number:
                self.link.passed_over.append(bulk)
            elif message.rq_resp == 0:
                self._take(message)

    def drain(self, quiet_s: float = IDLE_WINDOW_S) -> None:
        """Answer every request of the Device's that is still open, then read until it is quiet.

        The spec allows one outstanding request per channel (Core spec requirement 15), so a
        request nobody answers holds back every later one.  The characters a loopback returns
        arrive after the response to the transmit, often when a test is over.  A register read
        or write that comes next passes over them (``link.passed_over``); those are answered
        here, and so is whatever is still on Bulk IN.  Call this before other traffic and when
        a test ends.  What it answers is kept in ``received``.
        """
        still_open = []
        for bulk in self.link.passed_over:
            message = parse_message(bulk.data)
            if message.channel == self.serial.number and not message.rq_resp:
                self._take(message)
            else:
                still_open.append(bulk)
        self.link.passed_over[:] = still_open
        self.collect(quiet_s)

    def _take(self, message: Message) -> SerialRequest:
        """Keep a request of the Device's in ``received`` and answer it with ACK."""
        request = parse_serial_request(message)
        self.received.requests.append(request)
        self.link.send_message(ack_response(self.serial, request))
        return request

    def capture(self) -> bytes:
        """The characters on the TX line: what the agent received, or with a loopback what has
        come back on RX since the last ``clear``."""
        if self.agent is not None:
            return self.agent.received()
        return self.received.characters

    def breaks_on_tx(self) -> int:
        """How many breaks the TX line carried: the agent counts them, and with a loopback each
        one comes back as a Break detected request."""
        if self.agent is not None:
            return self.agent.breaks_received()
        return self.received.breaks

    def clear(self) -> None:
        """Forget the capture."""
        self.received = Received()
        if self.agent is not None:
            self.agent.clear()
