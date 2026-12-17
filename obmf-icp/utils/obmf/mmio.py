# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""MMIO channel as the wire tests use it: read and write a window of memory.

OBMF-ICP 1.0.0 §5.3 (Tables 5 to 14), §5.15.1 (Table 66, MMIO status and control) and §5.15.2
(Table 75, configuration data) with Errata 1 issue 1.  Not to be confused with the MMIO requests
that carry Channel 0's registers (``channel0.read_register``): these go to an MMIO *channel*.

A request is the 2-byte MMIO header (byte 0 the transaction, byte 1 reserved), an address, and
what the transaction adds:

    Short Read   address 4 bytes, then Read Length (2 bytes)      response: header, the data
    Short Write  address 4 bytes, then the data                   response: header
    Long Read    address 8 bytes, then Read Length (2 bytes)      response: header, the data
    Long Write   address 8 bytes, then the data                   response: header

So the data of a write is Size - 6 (Short) or Size - 10 (Long).  A response repeats the 2-byte
MMIO header, also when the Status is not 0x00; ``Message.data`` is what follows it.

Names the cases use: B is ``window_base``, S is ``window_size``, R is the address that a case may
write and read back (``MmioSettings.scratch_address`` of the device config).
"""

from __future__ import annotations

import itertools
import struct
from dataclasses import dataclass
from enum import IntEnum

from utils.usb.usb import WireInterface

from .channel0 import (
    Channel,
    ChannelType,
    ERRATA1_HEADER,
    enable_channel,
    read_channel_list,
    read_register,
    write_register,
)
from .errors import ObmfError
from .messages import Message, Status, frame, send_request
from .registers import read_channel_limits
from .reserved import MMIO_TRANSACTION_RESERVED

MMIO_HEADER_SIZE = 2
READ_LENGTH_SIZE = 2
ADDRESS_OUT_OF_RANGE = 0x40  # Table 7
ACCESS_DENIED = 0x41  # Table 7

# MMIO_STATUS (Table 66, CHANNEL_SPECIFIC_STATUS) and MMIO_CONTROL (CHANNEL_SPECIFIC_CONTROL)
STATUS_WINDOW_READY = 1 << 0
STATUS_ACCESS_ERROR = 1 << 1  # sticky
STATUS_WINDOW_SIZE_ERROR = 1 << 2
CONTROL_CLEAR_STATUS = 1 << 0

CONFIGURATION = struct.Struct("<HHII")  # Table 75, 12 bytes: the two maxima, base, size
LIMITS = struct.Struct("<HH")  # the two read-write fields of Table 75


class Transaction(IntEnum):
    """Byte 0 of an MMIO payload, bits 2:0 (Table 5).  4 to 7 are reserved."""

    SHORT_READ = 0
    SHORT_WRITE = 1
    LONG_READ = 2
    LONG_WRITE = 3


READS = (Transaction.SHORT_READ, Transaction.LONG_READ)
ADDRESS_SIZE = {
    Transaction.SHORT_READ: 4,
    Transaction.SHORT_WRITE: 4,
    Transaction.LONG_READ: 8,
    Transaction.LONG_WRITE: 8,
}


@dataclass(frozen=True)
class ShortRequest:
    """A short MMIO request (§5.3), including the available prefix of a captured write."""

    is_write: bool
    address: int
    length: int
    data: bytes


def decode_short_request(request: Message) -> ShortRequest | None:
    """Decode the request header even when the capture ends partway through the data."""
    if request.rq_resp or len(request.payload) < MMIO_HEADER_SIZE:
        return None
    kind = request.command & ~MMIO_TRANSACTION_RESERVED
    if kind not in (Transaction.SHORT_READ, Transaction.SHORT_WRITE):
        return None
    data_start = MMIO_HEADER_SIZE + ADDRESS_SIZE[kind]
    if len(request.payload) < data_start or request.size < data_start:
        return None
    address = int.from_bytes(request.payload[MMIO_HEADER_SIZE:data_start], "little")
    tail = request.payload[data_start:]
    if kind == Transaction.SHORT_WRITE:
        return ShortRequest(True, address, request.size - data_start, tail)
    if len(tail) < READ_LENGTH_SIZE:
        return None
    return ShortRequest(False, address, int.from_bytes(tail[:READ_LENGTH_SIZE], "little"), b"")


@dataclass(frozen=True)
class MmioConfiguration:
    """CONFIGURATION_DATA of an MMIO channel (Table 75)."""

    max_read_size: int  # MAX_MMIO_READ_SIZE
    max_write_size: int  # MAX_MMIO_WRITE_SIZE
    window_base: int  # MMIO_WINDOW_BASE_ADDRESS, read-only
    window_size: int  # MMIO_WINDOW_SIZE, read-only

    @classmethod
    def unpack(cls, data: bytes) -> MmioConfiguration:
        return cls(*CONFIGURATION.unpack(data))

    def pack(self) -> bytes:
        return CONFIGURATION.pack(
            self.max_read_size, self.max_write_size, self.window_base, self.window_size
        )


@dataclass(frozen=True)
class MmioChannel:
    """An enabled MMIO channel and what it offered when it was found.

    ``max_request`` and ``max_response`` are the payload limits of the channel header (Table 65);
    the rest is its configuration data, read at the time (an apply can change the two maxima, and
    ``read_configuration`` reads them again).
    """

    number: int
    base: int  # offset of the channel's configuration space in Channel 0
    max_request: int  # MAX_REQUEST_PAYLOAD_SIZE
    max_response: int  # MAX_RESPONSE_PAYLOAD_SIZE
    window_base: int  # B
    window_size: int  # S
    max_read_size: int  # MAX_MMIO_READ_SIZE
    max_write_size: int  # MAX_MMIO_WRITE_SIZE

    @property
    def window_end(self) -> int:
        """B + S: the first address after the window."""
        return self.window_base + self.window_size


def find_mmio_channel(link: WireInterface) -> MmioChannel:
    """The first MMIO channel of the channel list, enabled.  Raises ``LookupError`` when none."""
    info = next((c for c in read_channel_list(link) if c.type == ChannelType.MMIO), None)
    if info is None:
        raise LookupError("the channel list has no MMIO channel")
    enable_channel(link, info)
    limits = read_channel_limits(link, info)
    configuration = read_configuration(link, info)
    return MmioChannel(
        info.number, info.base, limits.max_request, limits.max_response,
        configuration.window_base, configuration.window_size,
        configuration.max_read_size, configuration.max_write_size,
    )  # fmt: skip


# ------------------------------------------------------------------ configuration and status


def read_configuration(link: WireInterface, mmio: Channel) -> MmioConfiguration:
    """The applied CONFIGURATION_DATA (12 bytes, Table 75)."""
    address = mmio.base + ERRATA1_HEADER.configuration_data
    return MmioConfiguration.unpack(read_register(link, address, CONFIGURATION.size))


def write_limits(link: WireInterface, mmio: Channel, max_read: int, max_write: int) -> None:
    """Write MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE to the buffer.  They are in force only
    after APPLY_CONFIGURATION (``configuration.apply_configuration_and_settle``)."""
    address = mmio.base + ERRATA1_HEADER.configuration_data
    write_register(link, address, LIMITS.pack(max_read, max_write))


def read_status(link: WireInterface, mmio: Channel) -> int:
    """MMIO_STATUS (Table 66): bit 0 WINDOW_READY, bit 1 ACCESS_ERROR, bit 2 WINDOW_SIZE_ERROR."""
    return read_register(link, mmio.base + ERRATA1_HEADER.specific_status, 1)[0]


def clear_status(link: WireInterface, mmio: Channel) -> None:
    """Write MMIO_CONTROL = CLEAR_STATUS."""
    address = mmio.base + ERRATA1_HEADER.specific_control
    write_register(link, address, bytes([CONTROL_CLEAR_STATUS]))


# ------------------------------------------------------------------ requests


def request(mmio: Channel, transaction: int, address: int, tail: bytes) -> bytes:
    """An MMIO request with ``transaction`` in byte 0, the address sized for that transaction
    and ``tail`` (the Read Length or the data) after it.  A reserved ``transaction`` (4 to 7)
    is sized as a Short one."""
    size = ADDRESS_SIZE.get(transaction, 4)
    return raw_request(mmio, bytes([transaction, 0]), address.to_bytes(size, "little") + tail)


def raw_request(mmio: Channel, header: bytes, body: bytes) -> bytes:
    """An MMIO request of exactly these bytes after the message header: ``header`` is the two
    MMIO header bytes as they are sent (a test may set reserved bits) and ``body`` the rest."""
    return frame(mmio.number, header + body)


def read_request(mmio: Channel, transaction: Transaction, address: int, length: int) -> bytes:
    return request(mmio, transaction, address, struct.pack("<H", length))


def write_request(mmio: Channel, transaction: Transaction, address: int, data: bytes) -> bytes:
    return request(mmio, transaction, address, data)


def short_read(link: WireInterface, mmio: Channel, address: int, length: int) -> Message:
    """Send a Short Read and return the response."""
    return send_request(link, read_request(mmio, Transaction.SHORT_READ, address, length))


def long_read(link: WireInterface, mmio: Channel, address: int, length: int) -> Message:
    """Send a Long Read and return the response."""
    return send_request(link, read_request(mmio, Transaction.LONG_READ, address, length))


def short_write(link: WireInterface, mmio: Channel, address: int, data: bytes) -> Message:
    """Send a Short Write and return the response."""
    return send_request(link, write_request(mmio, Transaction.SHORT_WRITE, address, data))


def long_write(link: WireInterface, mmio: Channel, address: int, data: bytes) -> Message:
    """Send a Long Write and return the response."""
    return send_request(link, write_request(mmio, Transaction.LONG_WRITE, address, data))


def read_with(
    link: WireInterface, mmio: Channel, transaction: Transaction, address: int, length: int
) -> Message:
    """Send a read of the given type (``READS``) and return the response."""
    return send_request(link, read_request(mmio, transaction, address, length))


def write_with(
    link: WireInterface, mmio: Channel, transaction: Transaction, address: int, data: bytes
) -> Message:
    """Send a write of the given type and return the response."""
    return send_request(link, write_request(mmio, transaction, address, data))


# ------------------------------------------------------------------ whole spans


def largest_read(mmio: MmioChannel) -> int:
    """The most data bytes one read can move: MAX_MMIO_READ_SIZE, or what MAX_RESPONSE_PAYLOAD_SIZE
    leaves after the MMIO header, if that is less."""
    return min(mmio.max_read_size, mmio.max_response - MMIO_HEADER_SIZE)


def largest_write(mmio: MmioChannel, transaction: Transaction) -> int:
    """The most data bytes one write of this type can carry: MAX_MMIO_WRITE_SIZE, or what
    MAX_REQUEST_PAYLOAD_SIZE leaves after the MMIO header and the address, if that is less."""
    room = mmio.max_request - MMIO_HEADER_SIZE - ADDRESS_SIZE[transaction]
    return min(mmio.max_write_size, room)


def read_span(
    link: WireInterface,
    mmio: MmioChannel,
    address: int,
    length: int,
    transaction: Transaction = Transaction.SHORT_READ,
    chunk: int | None = None,
) -> bytes:
    """``length`` bytes from ``address``, in reads of at most ``chunk`` bytes (default: the most a
    read can move).  Fails the test at the first read that does not return Status 0x00."""
    chunk = largest_read(mmio) if chunk is None else chunk
    if chunk < 1:
        raise ObmfError(
            f"cannot read {length} bytes in chunks of {chunk}: the channel's response limits "
            f"(MAX_RESPONSE_PAYLOAD_SIZE {mmio.max_response}, MAX_READ_SIZE {mmio.max_read_size}) "
            "leave no room for a byte of data"
        )
    data = bytearray()
    while len(data) < length:
        want = min(chunk, length - len(data))
        response = read_with(link, mmio, transaction, address + len(data), want)
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"{transaction.name} of {want} bytes at {address + len(data):#x} returned Status "
                f"{response.status:#04x}, expected 0x00"
            )
        if not response.data:
            raise ObmfError(
                f"{transaction.name} of {want} bytes at {address + len(data):#x} returned Status "
                "0x00 and no data; the read cannot make progress"
            )
        data += response.data
    return bytes(data)


def write_span(
    link: WireInterface,
    mmio: MmioChannel,
    address: int,
    data: bytes,
    transaction: Transaction = Transaction.SHORT_WRITE,
) -> None:
    """Write ``data`` at ``address``, in writes of at most the most one write can carry.  Fails
    the test at the first write that does not return Status 0x00."""
    step = largest_write(mmio, transaction)
    if step < 1:
        raise ObmfError(
            f"cannot write {len(data)} bytes with {transaction.name}: the channel's request limits "
            f"(MAX_REQUEST_PAYLOAD_SIZE {mmio.max_request}, MAX_WRITE_SIZE {mmio.max_write_size}) "
            "leave no room for a byte of data"
        )
    for start in range(0, len(data), step):
        response = write_with(link, mmio, transaction, address + start, data[start : start + step])
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"{transaction.name} at {address + start:#x} returned Status "
                f"{response.status:#04x}, expected 0x00"
            )


def fill(link: WireInterface, mmio: MmioChannel, address: int, length: int, value: int) -> None:
    """Write ``length`` bytes of ``value`` at ``address`` with Short Writes."""
    write_span(link, mmio, address, bytes([value]) * length)


def known_bytes(length: int, start: int = 0) -> bytes:
    """``length`` bytes of a fixed sequence, from position ``start`` of it, never 0x00, 0xAA or
    0x55 (a fresh window reads 0x00, and the cases use the other two as fill), so that a byte
    that lands in the wrong place shows."""
    values = (value for value in itertools.cycle(range(1, 256)) if value not in (0xAA, 0x55))
    return bytes(itertools.islice(values, start, start + length))


def first_difference(actual: bytes, expected: bytes) -> str:
    """Where two byte strings first differ, in words; "no difference" when they are equal."""
    if actual == expected:
        return "no difference"
    if len(actual) != len(expected):
        return f"{len(actual)} bytes instead of {len(expected)}"
    offset = next(i for i, (a, e) in enumerate(zip(actual, expected, strict=True)) if a != e)
    return f"offset {offset}: {actual[offset]:#04x} instead of {expected[offset]:#04x}"
