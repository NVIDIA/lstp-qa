# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OBMF-ICP messages: build requests, parse responses and notifications.

Built on ``utils/usb``; the wire tests pass finished ``bytes`` to the USB layer.

Message format (OBMF-ICP 1.0.0 §5.1, Table 3), little-endian:

    byte 0      channel number
    byte 1      bit 7 RqResp (0 request, 1 response), bits 6:0 Status (0 in a request)
    bytes 3:2   Size of the payload
    bytes 4..   payload

Channel 0 and the MMIO channel carry an MMIO header (2 bytes) and an address (4 bytes, requests
only) in the payload, which is where the overheads below come from.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from enum import IntEnum

from utils.usb.usb import RESPONSE_READ_TIMEOUT_S, BulkMessage, UsbTimeout, WireInterface

from .errors import ObmfError

HEADER = struct.Struct("<BBH")  # channel, RqResp and Status, Size
RESPONSE_BIT = 0x80
STATUS_MASK = 0x7F
# MMIO transaction types, byte 0 of an MMIO payload (Core §5.3, Table 5).
MMIO_SHORT_READ, MMIO_SHORT_WRITE = 0, 1

# Bytes in a Short Write message that are not data: 4 (header) + 2 (MMIO header) + 4 (address).
SHORT_WRITE_OVERHEAD = 10
# Bytes in a Short Read response that are not data: 4 (header) + 2 (MMIO header).
SHORT_READ_RESPONSE_OVERHEAD = 6
# Data bytes every Channel 0 location must take in one request (Core Table 1 #30).
CHANNEL0_MIN_DATA = 64
# How long a test waits for a response it has to measure or count; 2 x the 1 s bound.
RESPONSE_WAIT_S = 2.0


class Status(IntEnum):
    """Generic status codes (Core Table 4)."""

    SUCCESS = 0x00
    INVALID = 0x01
    TIMEOUT = 0x02
    NOT_READY = 0x03
    PERMANENT_ERROR = 0x04
    UNKNOWN_CHANNEL = 0x05
    REQUEST_SIZE_NOT_SUPPORTED = 0x06


@dataclass(frozen=True)
class Message:
    """A parsed OBMF-ICP message: a response, or a request such as a notification."""

    channel: int  # byte 0
    rq_resp: int  # byte 1 bit 7
    status: int  # byte 1 bits 6:0
    size: int  # bytes 3:2
    payload: bytes  # bytes 4..
    raw: bytes

    @property
    def command(self) -> int:
        """First payload byte: the command of a GPIO, serial, I2C ... channel message."""
        return self.payload[0]

    @property
    def data(self) -> bytes:
        """Data of an MMIO read response: the payload without its 2-byte MMIO header."""
        return self.payload[2:]


def parse_message(raw: bytes) -> Message:
    """Split one message into its header fields and payload.  The Size is not checked here."""
    if len(raw) < HEADER.size:
        raise ValueError(f"{len(raw)} bytes is shorter than the {HEADER.size}-byte header")
    channel, rq_resp_status, size = HEADER.unpack_from(raw)
    return Message(
        channel=channel,
        rq_resp=rq_resp_status >> 7,
        status=rq_resp_status & STATUS_MASK,
        size=size,
        payload=raw[HEADER.size :],
        raw=raw,
    )


def frame(channel: int, payload: bytes) -> bytes:
    """A request message: header with RqResp 0 and Status 0, then the payload."""
    return HEADER.pack(channel, 0, len(payload)) + payload


def short_read(address: int, length: int, channel: int = 0) -> bytes:
    """MMIO Short Read request of ``length`` data bytes at ``address``."""
    return frame(channel, bytes([MMIO_SHORT_READ, 0]) + struct.pack("<IH", address, length))


def short_write(address: int, data: bytes, channel: int = 0) -> bytes:
    """MMIO Short Write request of ``data`` at ``address``."""
    return frame(channel, bytes([MMIO_SHORT_WRITE, 0]) + struct.pack("<I", address) + data)


def send_request(
    link: WireInterface, request: bytes, timeout_s: float = RESPONSE_READ_TIMEOUT_S
) -> Message:
    """Send one request and return its response.  Fails the test when none arrives.

    A message that the Device starts itself (RqResp 0, for example a GPIO Interrupt Notify) can
    arrive first.  It is passed over here; a capture on the link has recorded it.
    """
    reply = link.exchange(request, timeout_s)
    while reply is not None and is_device_request(reply.data):
        link.passed_over.append(reply)
        try:
            reply = link.read_message(timeout_s)
        except UsbTimeout:
            link.discard_pending()
            reply = None
    if reply is None:
        raise ObmfError(
            f"no complete response within {timeout_s} s to request {request[:8].hex()}..."
        )
    response = parse_message(reply.data)
    if response.channel != request[0]:
        raise ObmfError(
            f"response on channel {response.channel} ({reply.data[:8].hex()}...) to a request on "
            f"channel {request[0]} ({request[:8].hex()}...): a response to another request?"
        )
    return response


def is_device_request(raw: bytes) -> bool:
    """True when ``raw`` is a message with RqResp 0, which the Device sent on its own."""
    return len(raw) >= HEADER.size and parse_message(raw).rq_resp == 0


def read_in_single_packets(link: WireInterface, address: int, length: int) -> bytes:
    """Read ``length`` bytes with Short Reads whose responses each fit one USB packet."""
    chunk = link.max_packet_size - SHORT_READ_RESPONSE_OVERHEAD
    data = bytearray()
    for offset in range(0, length, chunk):
        count = min(chunk, length - offset)
        response = send_request(link, short_read(address + offset, count))
        if response.status != Status.SUCCESS:
            where = f"{count} bytes at {address + offset:#x}"
            raise ObmfError(f"Short Read of {where}: Status {response.status:#04x}")
        data += response.data
    return bytes(data)


def byte_pattern(length: int) -> bytes:
    """``length`` bytes that differ from position to position, so a shifted copy is noticed."""
    return bytes((index + (index >> 8)) & 0xFF for index in range(length))


def _read_response(link: WireInterface) -> BulkMessage:
    """The next message that is a response.  A request the Device starts itself (for example the
    characters a looped-back UART returns) can come first; it is passed over, a capture on the
    link has recorded it, and it is kept in ``link.passed_over`` until its channel answers it.
    Raises ``UsbTimeout`` when no response arrives."""
    while True:
        reply = link.read_message(RESPONSE_WAIT_S)
        if not is_device_request(reply.data):
            return reply
        link.passed_over.append(reply)


def send_back_to_back(link: WireInterface, *requests: bytes) -> list[Message]:
    """Send every request at once, without waiting for a response, then read one response each.

    The responses come back in the order the Device sent them. Fails the test when one is
    missing.
    """
    for request in requests:
        link.send_message(request)
    responses = []
    for position, request in enumerate(requests, start=1):
        try:
            reply = _read_response(link)
        except UsbTimeout:
            raise ObmfError(
                f"{len(responses)} of {len(requests)} responses arrived; none for request "
                f"{position} ({request[:8].hex()}...)"
            )
        responses.append(parse_message(reply.data))
    return responses


def read_responses(link: WireInterface, count: int) -> list[Message]:
    """Up to ``count`` responses that arrive, in the order the Device sends them.

    A request that the Device starts itself is passed over (see ``_read_response``).  Stops at the
    first silence of ``RESPONSE_WAIT_S``, so fewer than ``count`` come back when a channel did not
    answer; the test decides whether that is a failure.
    """
    responses = []
    while len(responses) < count:
        try:
            responses.append(parse_message(_read_response(link).data))
        except UsbTimeout:
            break
    return responses


def send_timed_request(link: WireInterface, request: bytes) -> tuple[Message, float]:
    """Send one request; return its response and the seconds the Device took to answer.

    The time runs from the last byte sent to the first byte received. It is measured on the host,
    so it includes USB scheduling. A response later than ``RESPONSE_WAIT_S`` fails the test.
    """
    link.send_message(request)
    sent_at = time.monotonic()
    try:
        reply = _read_response(link)
    except UsbTimeout:
        raise ObmfError(f"no response within {RESPONSE_WAIT_S} s to request {request[:8].hex()}...")
    return parse_message(reply.data), reply.packets[0].timestamp_s - sent_at
