# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Requests with one deliberate defect, for the tests of the error statuses.

OBMF-ICP 1.0.0 §5.1 (Table 3) and §5.2 (Table 4). Each builder returns the raw request, ready
for ``send_request`` or ``link.send_message``."""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence


from .channel0 import Channel, ChannelInfo
from .errors import ObmfUnavailable
from .gpio import GpioChannel
from .messages import HEADER, MMIO_SHORT_READ, MMIO_SHORT_WRITE, STATUS_MASK, frame
from .registers import ChannelLimits

MMIO_LONG_READ, MMIO_LONG_WRITE = 2, 3  # Core Table 5
RESERVED_MMIO_TYPE = 7
RESERVED_GPIO_COMMAND = 0x7F
LAST_UNLISTED_CANDIDATE = 0x7E  # 0x7F and 0xFF are used on their own by the tests
MAX_SIZE_FIELD = 0xFFFF  # Size is 2 bytes
USED_ON_THEIR_OWN = (0x7F, 0xFF)


def with_size(request: bytes, size: int) -> bytes:
    """The request with its Size field (bytes 3:2) set to ``size``. The length is unchanged."""
    return request[:2] + struct.pack("<H", size) + request[HEADER.size :]


def with_status_bits(request: bytes, status: int) -> bytes:
    """The request with Status bits 6:0 (byte 1) set to ``status``. A request has Status 0."""
    marked_byte = (request[1] & ~STATUS_MASK) | (status & STATUS_MASK)
    return request[:1] + bytes([marked_byte]) + request[2:]


def empty_request(channel: int) -> bytes:
    """The 4-byte message with Size 0: a header and no command byte."""
    return frame(channel, b"")


def reserved_mmio_request() -> bytes:
    """A Channel 0 request with MMIO transaction type 7 (reserved), a valid address and length."""
    mmio_header = bytes([RESERVED_MMIO_TYPE, 0])
    return frame(0, mmio_header + struct.pack("<IH", 0x00, 2))


def reserved_gpio_command(gpio: GpioChannel) -> bytes:
    """A request on the GPIO channel with command 0x7F, which Table 18 reserves."""
    return frame(gpio.number, bytes([RESERVED_GPIO_COMMAND]))


def oversized_request(channel: Channel, limits: ChannelLimits) -> bytes:
    """A request on the channel whose Size is MAX_REQUEST_PAYLOAD_SIZE + 1.

    Skips the test when the channel allows a payload of 0xFFFF bytes: the Size field cannot say
    more, so no oversized request exists.
    """
    if limits.max_request >= MAX_SIZE_FIELD:
        raise ObmfUnavailable(
            f"channel {channel.number} reports MAX_REQUEST_PAYLOAD_SIZE {limits.max_request:#x}, "
            f"so no request is larger (Size has 2 bytes)"
        )
    return frame(channel.number, bytes(limits.max_request + 1))


def _unlisted_candidates() -> Iterator[int]:
    """Channel numbers to try: 0x7E down to 1, then 0xFE down to 0x80.

    Channel 0 and the two numbers the tests use on their own are not candidates.
    """
    yield from range(LAST_UNLISTED_CANDIDATE, 0, -1)
    for number in range(0xFE, LAST_UNLISTED_CANDIDATE, -1):
        if number not in USED_ON_THEIR_OWN:
            yield number


def unlisted_channel_number(channels: Sequence[ChannelInfo]) -> int:
    """A channel number that no entry of the channel list holds.

    Skips the test when the list leaves no number to choose from.
    """
    listed = {channel.number for channel in channels}
    for number in _unlisted_candidates():
        if number not in listed:
            return number
    raise ObmfUnavailable(
        "the channel list holds every channel number from 1 to 254 but 0x7F and 0xFF"
    )


def reserved_mmio_type_request(transaction_type: int) -> bytes:
    """A Channel 0 request of MMIO transaction ``transaction_type`` with a Long-style body.

    The body is an 8-byte address 0, a 2-byte length 8 and 8 data bytes (Size 20), so that only
    the transaction type is wrong when it is one of the reserved types 4 to 7.
    """
    body = bytes(8) + struct.pack("<H", 8) + bytes(8)
    return frame(0, bytes([transaction_type, 0]) + body)


def truncated_short_read() -> bytes:
    """A Channel 0 Short Read with Size 6: the MMIO header and the address, no Read Length."""
    return frame(0, bytes([MMIO_SHORT_READ, 0]) + struct.pack("<I", 0))


def truncated_short_write() -> bytes:
    """A Channel 0 Short Write with Size 4: the MMIO header and only 2 of the 4 address bytes."""
    return frame(0, bytes([MMIO_SHORT_WRITE, 0]) + bytes(2))


def short_write_without_data(address: int) -> bytes:
    """A Channel 0 Short Write of Size 6: the MMIO header and the address, no Data byte.

    Errata 1 issue 1: a write request carries at least one byte of Data.
    """
    return frame(0, bytes([MMIO_SHORT_WRITE, 0]) + struct.pack("<I", address))


def with_mmio_header(request: bytes, first_byte: int, second_byte: int = 0) -> bytes:
    """The request with its two MMIO header bytes (payload bytes 0 and 1) replaced."""
    return request[: HEADER.size] + bytes([first_byte, second_byte]) + request[HEADER.size + 2 :]


def long_read_request() -> bytes:
    """A Channel 0 MMIO Long Read (transaction 2): 8-byte address 0, Read Length 8 (Size 12)."""
    return frame(0, bytes([MMIO_LONG_READ, 0]) + bytes(8) + struct.pack("<H", 8))


def long_write_request() -> bytes:
    """A Channel 0 MMIO Long Write (transaction 3): 8-byte address 0, 8 data bytes (Size 18)."""
    return frame(0, bytes([MMIO_LONG_WRITE, 0]) + bytes(8) + bytes(8))
