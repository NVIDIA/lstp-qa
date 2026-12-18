# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""MMIO channel, OBMF-ICP 1.0.0 §5.3 (Tables 5 to 14, 66, 75).

The channel is a window of memory that the host reads and writes.  Four transactions, byte 0 of
the payload (bits 2:0), byte 1 reserved:

    0 Short Read   address 4 bytes, read length 2 bytes   ->  the data
    1 Short Write  address 4 bytes, then the data         ->  no data
    2 Long Read    address 8 bytes, read length 2 bytes   ->  the data
    3 Long Write   address 8 bytes, then the data         ->  no data

The response repeats the 2-byte MMIO header in front of the data, as Channel 0 does (and as the
driver accepts), also when a read or write with a valid header fails.  An access outside
``window_base`` .. ``window_base + window_size`` gets 0x40 (address out of range) and latches
MMIO_ACCESS_ERROR.  A read longer than MAX_MMIO_READ_SIZE, or a write longer than
MAX_MMIO_WRITE_SIZE, gets SIZE_NOT_SUPPORTED.

The window is RAM: it starts zeroed and a channel reset or a Device reset clears it.  It has no
registers of its own and is not shared with Channel 0.  Access privilege levels (status 0x41) are
not modelled: every access is permitted.  MMIO_WINDOW_SIZE_ERROR reads 1 while the applied
MAX_MMIO_READ_SIZE or MAX_MMIO_WRITE_SIZE is larger than the window (Table 66 gives no threshold;
this is the program's reading), and clears when an apply brings the limits back under it.

CONFIGURATION_DATA (Table 75, 12 bytes): MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE (read-write),
MMIO_WINDOW_BASE_ADDRESS and MMIO_WINDOW_SIZE (read-only).
"""

from __future__ import annotations

import struct

from utils.device_config import MmioSettings

from . import registers as reg
from . import trace
from .channel import Channel, Rejection
from .messages import Status

CONFIG = struct.Struct("<HHII")  # max read, max write, window base, window size
READ_LENGTH = struct.Struct("<H")
TRANSACTION_MASK = 0x07
SHORT_READ, SHORT_WRITE, LONG_READ, LONG_WRITE = 0, 1, 2, 3
TRANSACTION_NAMES = ("Short Read", "Short Write", "Long Read", "Long Write")
ADDRESS_OUT_OF_RANGE = 0x40  # Table 7
ACCESS_DENIED = 0x41  # Table 7: never answered, see the module docstring

# MMIO_STATUS (Table 66, CHANNEL_SPECIFIC_STATUS) and MMIO_CONTROL (CHANNEL_SPECIFIC_CONTROL)
STATUS_WINDOW_READY = 1 << 0  # follows the channel: enabled with a valid configuration
STATUS_ACCESS_ERROR = 1 << 1  # sticky: the last access was out of range
STATUS_WINDOW_SIZE_ERROR = 1 << 2  # an applied maximum transfer is larger than the window
CONTROL_CLEAR_STATUS = 1 << 0


class MmioChannel(Channel):
    type_code = reg.TYPE_MMIO
    CONTROL_VALUE_BITS = 0  # CLEAR_STATUS is a command: it reads back 0
    CLEAR_STATUS_BIT = CONTROL_CLEAR_STATUS
    STATUS_NAMES = {ADDRESS_OUT_OF_RANGE: "ADDRESS_OUT_OF_RANGE", ACCESS_DENIED: "ACCESS_DENIED"}

    def __init__(self, number: int, name: str, mmio: MmioSettings) -> None:
        self.window = bytearray(mmio.window_size)
        self.window_base = mmio.window_base
        defaults = CONFIG.pack(
            mmio.max_read_size, mmio.max_write_size, mmio.window_base, mmio.window_size
        )
        # MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE: room for the largest access with
        # its MMIO header (2 bytes) and, in a write, a Long address (8 bytes).
        self.max_request_payload = mmio.max_write_size + 2 + 8
        self.max_response_payload = mmio.max_read_size + 2
        super().__init__(number, name, defaults)

    def reset(self) -> None:
        super().reset()
        self.window[:] = bytes(len(self.window))

    def _reset_runtime(self) -> None:
        super()._reset_runtime()
        self.window[:] = bytes(len(self.window))

    # ---- configuration
    @property
    def max_read_size(self) -> int:
        return CONFIG.unpack(self.applied)[0]

    @property
    def max_write_size(self) -> int:
        return CONFIG.unpack(self.applied)[1]

    def config_byte_writable(self, index: int) -> bool:
        return index < 4  # the window base and size are read-only (Table 75)

    def validate(self, config: bytes) -> Rejection | None:
        max_read, max_write, _, _ = CONFIG.unpack(config)
        if max_read == 0 or max_write == 0:
            return Rejection("MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE must not be 0")
        return None

    def live_status(self) -> int:
        status = STATUS_WINDOW_READY if self.ready else 0
        if max(self.max_read_size, self.max_write_size) > len(self.window):
            status |= STATUS_WINDOW_SIZE_ERROR
        return status

    # ---- the trace
    def describe_request(self, payload: bytes) -> str:
        transaction = payload[0] & TRANSACTION_MASK if payload else None
        if transaction is None or transaction > LONG_WRITE or len(payload) < 2:
            return f"malformed: {trace.hex_bytes(payload)}"
        address_size = 4 if transaction in (SHORT_READ, SHORT_WRITE) else 8
        if len(payload) < 2 + address_size:
            return f"{TRANSACTION_NAMES[transaction]}, no address: {trace.hex_bytes(payload)}"
        address = int.from_bytes(payload[2 : 2 + address_size], "little")
        rest = payload[2 + address_size :]
        if transaction in (SHORT_READ, LONG_READ):
            length = READ_LENGTH.unpack(rest)[0] if len(rest) == READ_LENGTH.size else "?"
            return f"{TRANSACTION_NAMES[transaction]} {address:#x}, {length} byte(s)"
        return f"{TRANSACTION_NAMES[transaction]} {address:#x} = {trace.hex_bytes(rest[:32])}"

    def describe_response(self, payload: bytes) -> str:
        return f"{max(len(payload) - 2, 0)} byte(s)"

    # ---- the requests
    def handle(self, payload: bytes) -> tuple[int, bytes]:
        if len(payload) < 2:  # not even the MMIO header
            return Status.SIZE_NOT_SUPPORTED, b""
        if payload[1] != 0 or payload[0] & ~TRANSACTION_MASK:  # reserved bits are set
            return Status.INVALID, b""
        transaction = payload[0] & TRANSACTION_MASK
        if transaction > LONG_WRITE:
            return Status.INVALID, b""
        header = bytes([transaction, 0])
        address_size = 4 if transaction in (SHORT_READ, SHORT_WRITE) else 8
        body = payload[2:]
        if len(body) < address_size:
            return Status.SIZE_NOT_SUPPORTED, b""
        address = int.from_bytes(body[:address_size], "little")
        rest = body[address_size:]
        if transaction in (SHORT_READ, LONG_READ):
            return self._read(header, address, rest)
        return self._write(header, address, rest)

    def _read(self, header: bytes, address: int, rest: bytes) -> tuple[int, bytes]:
        if len(rest) != READ_LENGTH.size:
            return Status.SIZE_NOT_SUPPORTED, b""
        length = READ_LENGTH.unpack(rest)[0]
        if length == 0:  # zero length is not supported on this channel (answer for Q23)
            return Status.SIZE_NOT_SUPPORTED, header
        if length > self.max_read_size or length > self.max_response_payload - len(header):
            return Status.SIZE_NOT_SUPPORTED, header
        offset = self._offset(address, length)
        if offset is None:
            return ADDRESS_OUT_OF_RANGE, header
        return Status.SUCCESS, header + bytes(self.window[offset : offset + length])

    def _write(self, header: bytes, address: int, data: bytes) -> tuple[int, bytes]:
        if not data:  # Errata 1 issue 1: a write request carries at least one byte of Data
            return Status.SIZE_NOT_SUPPORTED, header
        if len(data) > self.max_write_size:
            return Status.SIZE_NOT_SUPPORTED, header
        offset = self._offset(address, len(data))
        if offset is None:
            return ADDRESS_OUT_OF_RANGE, header
        self.window[offset : offset + len(data)] = data
        return Status.SUCCESS, header

    def _offset(self, address: int, length: int) -> int | None:
        """Where ``length`` bytes at ``address`` start in the window, or ``None`` outside it.
        An access out of range latches MMIO_ACCESS_ERROR."""
        offset = address - self.window_base
        if 0 <= offset and offset + length <= len(self.window):
            return offset
        self.sticky |= STATUS_ACCESS_ERROR
        trace.say(
            "%s: %#x + %d is outside the window %#x + %d", self.label, address, length,
            self.window_base, len(self.window),
        )  # fmt: skip
        return None
