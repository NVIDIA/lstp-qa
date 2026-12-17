# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serial (UART) channel, OBMF-ICP 1.0.0 §5.5 (messages) and Table 22 (configuration)."""

from __future__ import annotations

import struct
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from utils.usb.usb import WireInterface

from .channel0 import (
    ChannelType,
    ERRATA1_HEADER,
    enable_channel,
    read_channel_list,
    read_register,
    wait_for_configuration_valid,
    write_register,
)
from .errors import ObmfError
from .messages import HEADER, Message, Status, frame, send_request
from .registers import apply_configuration, clear_channel_error, read_channel_limits

OPERATION_TRANSMIT = 0  # Operation byte: no break, no event bits
OPERATION_GENERATE_BREAK = 1 << 0  # host to Device (Table 22)
EVENT_BREAK_DETECTED = 1 << 1  # Device to host
EVENT_TRANSMIT_OVERRUN = 1 << 2  # Device to host
EVENT_CARRIER_DOWN = 1 << 3  # Device to host
ACK, NACK = 0, 1  # bit 0 of byte 0 of a response (Table 23)
TRANSMIT_RESPONSE = struct.Struct("<BH")  # Packet ACK/NACK and Accepted Character Count
TRANSMIT_HEADER_SIZE = 3  # Operation (1 byte) and Character Count (2 bytes)
UART_SPEED_SIZE = 4  # UART_SPEED_HZ, the first field of the configuration data (Table 78)


@dataclass(frozen=True)
class SerialChannel:
    number: int
    base: int  # offset of the channel's configuration space in Channel 0
    max_request: int  # MAX_REQUEST_PAYLOAD_SIZE
    max_response: int  # MAX_RESPONSE_PAYLOAD_SIZE


def find_serial_channel(link: WireInterface, number: int | None = None) -> SerialChannel:
    """The Serial channel in the channel list, enabled. Raises ``LookupError`` when none.

    ``number`` picks the channel with that number; without it the first Serial channel is taken.
    """
    info = next(
        (
            c
            for c in read_channel_list(link)
            if c.type == ChannelType.SERIAL and number in (None, c.number)
        ),
        None,
    )
    if info is None:
        raise LookupError(
            "the channel list has no Serial channel"
            if number is None
            else f"the channel list has no Serial channel {number}"
        )
    enable_channel(link, info)
    limits = read_channel_limits(link, info)
    return SerialChannel(info.number, info.base, limits.max_request, limits.max_response)


def transmit_request(serial: SerialChannel, characters: bytes) -> bytes:
    """A Serial transmit request for ``characters`` (Table 23)."""
    header = struct.pack("<BH", OPERATION_TRANSMIT, len(characters))
    return frame(serial.number, header + characters)


def transmit_request_of_size(serial: SerialChannel, size: int) -> bytes:
    """A Serial transmit request whose Size is ``size`` (Character Count = Size - 3)."""
    return transmit_request(serial, b"A" * (size - TRANSMIT_HEADER_SIZE))


def transmit(link: WireInterface, serial: SerialChannel, characters: bytes) -> Message:
    """Send a transmit request and return its response."""
    return send_request(link, transmit_request(serial, characters))


def _transmit_response(response: Message) -> tuple[int, int]:
    """Table 23: neither a short payload nor an error response conveys a count of zero."""
    if not response.rq_resp or response.status != Status.SUCCESS:
        raise ObmfError(
            f"expected a Serial transmit response, got RqResp={response.rq_resp}, "
            f"Status {response.status:#04x}"
        )
    if response.size != TRANSMIT_RESPONSE.size or len(response.payload) != TRANSMIT_RESPONSE.size:
        raise ObmfError(
            "Serial ACK/NACK and Accepted Character Count require 3 bytes; "
            f"Size is {response.size}, received {len(response.payload)}"
        )
    return TRANSMIT_RESPONSE.unpack(response.payload)


def accepted_character_count(response: Message, *, sent: int | None = None) -> int:
    """Read the full count and, before retrying, check it against the request (Errata 1 #3)."""
    flags, count = _transmit_response(response)
    if sent is not None:
        if count > sent:
            raise ObmfError(f"Serial accepted {count} characters, only {sent} sent")
        if flags & 1 == ACK and count != sent:
            raise ObmfError(f"Serial ACK accepted only {count} of {sent} characters")
        if flags & 1 == NACK and count == sent and sent:
            raise ObmfError(f"Serial NACK accepted all {sent} characters")
    return count


@contextmanager
def rejected_configuration(link: WireInterface, serial: SerialChannel) -> Iterator[None]:
    """Write UART_SPEED_HZ = 0, which the Device rejects, and apply it; undo it at the end.

    Inside the block CONFIGURATION_VALID is 0: the function waits for the Device to show it, as
    an apply may be acknowledged before it is carried out.  Leaving the block writes the old
    speed back, applies it, waits for CONFIGURATION_VALID to read 1 again and clears the channel
    error, so the channel is as it was.  (The error clears only once its cause is gone.)
    """
    speed_address = serial.base + ERRATA1_HEADER.configuration_data
    original_speed = read_register(link, speed_address, UART_SPEED_SIZE)
    try:
        # Inside the try: a failing write or first apply must not leave the speed at 0.
        write_register(link, speed_address, bytes(UART_SPEED_SIZE))
        apply_configuration(link, serial)
        wait_for_configuration_valid(link, serial, valid=False)
        yield
    finally:
        write_register(link, speed_address, original_speed)
        apply_configuration(link, serial)
        wait_for_configuration_valid(link, serial, valid=True)
        clear_channel_error(link, serial)


def break_request(serial: SerialChannel) -> bytes:
    """A Serial request with Generate Break set and no character (operation byte 0x01)."""
    return frame(serial.number, struct.pack("<BH", OPERATION_GENERATE_BREAK, 0))


def is_ack(response: Message) -> bool:
    """True when byte 0 of a transmit response is ACK (bit 0 is 0)."""
    flags, _ = _transmit_response(response)
    return flags & 1 == ACK


def raw_serial_request(serial: SerialChannel, payload: bytes, size: int | None = None) -> bytes:
    """A request on the Serial channel with ``payload`` as it is.

    Size is the length of the payload unless ``size`` says otherwise, so a case can send a request
    whose Size does not match what follows it.
    """
    return HEADER.pack(serial.number, 0, len(payload) if size is None else size) + payload
