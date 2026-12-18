# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OBMF-ICP message format (core spec 1.0.0 §5.1) and generic status codes (§5.2)."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

HEADER = struct.Struct("<BBH")  # channel, status | request/response << 7, payload size
RESPONSE_BIT = 0x80
STATUS_MASK = 0x7F


class Status(IntEnum):
    SUCCESS = 0x00
    INVALID = 0x01
    TIMEOUT = 0x02
    NOT_READY = 0x03
    PERMANENT_ERROR = 0x04
    UNKNOWN_CHANNEL = 0x05
    SIZE_NOT_SUPPORTED = 0x06


class MessageError(ValueError):
    """A byte string is not one well-formed message."""


@dataclass(frozen=True)
class Message:
    channel: int
    status: int
    is_response: bool
    payload: bytes = b""

    def pack(self) -> bytes:
        status_byte = (self.status & STATUS_MASK) | (RESPONSE_BIT if self.is_response else 0)
        return HEADER.pack(self.channel, status_byte, len(self.payload)) + self.payload

    @classmethod
    def unpack(cls, data: bytes) -> Message:
        """Parse one complete transfer.  The Size field must match the transfer."""
        if len(data) < HEADER.size:
            raise MessageError(f"{len(data)} bytes is shorter than the header")
        channel, status_byte, size = HEADER.unpack_from(data)
        payload = data[HEADER.size :]
        if size != len(payload):
            raise MessageError(f"Size field {size} but the transfer carries {len(payload)} bytes")
        return cls(channel, status_byte & STATUS_MASK, bool(status_byte & RESPONSE_BIT), payload)


def response(channel: int, status: int = Status.SUCCESS, payload: bytes = b"") -> Message:
    return Message(channel, int(status), True, payload)
