# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""I2C Controller channel, OBMF-ICP 1.0.0 §5.6: the channel and its requests.

``i2c_read``, ``i2c_write``, ``i2c_write_read`` and ``i2c_block_read`` send one request and return
an ``I2cResponse``.  The channel's registers are in ``i2c_registers.py``, the memory target and
the bus text in ``i2c_memory.py``.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from utils.usb.usb import WireInterface

from .channel0 import ChannelType, enable_channel, read_channel_list
from .messages import HEADER, RESPONSE_BIT, Message, Status, frame, send_request

# commands of Table 26
I2C_READ, I2C_WRITE, I2C_BLOCK_READ, I2C_WRITE_READ = 0, 1, 2, 3
I2C_HOST_NOTIFY = 4  # sent by the Device: a target at ``address`` sent a Host Notify
NO_STOP = 0x80  # bit 7 of the command byte: no STOP between the write and the read of a write-read
REQUEST_HEADER_SIZE = 4  # command, address, Read Length (2 bytes): before the write field
RESPONSE_HEADER_SIZE = 4  # command, Read Length (2 bytes), reserved: before the read data

# status codes of Table 25
BUS_TIMEOUT, ARBITRATION_LOST, BUS_BUSY, NACK = 0x40, 0x41, 0x42, 0x43


@dataclass(frozen=True)
class I2cControllerChannel:
    number: int
    base: int  # offset of the channel's configuration space in Channel 0


@dataclass(frozen=True)
class I2cResponse:
    """The response to one I2C request.  A failed request has an empty payload."""

    status: int
    payload: bytes

    @property
    def command_byte(self) -> int:
        """Response byte 0: the request command, with bit 7 at 0 (Table 28)."""
        return self.payload[0]

    @property
    def read_length(self) -> int:
        """Response bytes 2:1: how many bytes the read data holds."""
        return int.from_bytes(self.payload[1:3], "little")

    @property
    def reserved(self) -> int:
        """Response byte 3."""
        return self.payload[3]

    @property
    def data(self) -> bytes:
        """The bytes read; empty for a write and for a failed request."""
        return self.payload[RESPONSE_HEADER_SIZE:]


def find_i2c_controller_channel(link: WireInterface) -> I2cControllerChannel:
    """The I2C Controller channel in the channel list, enabled. Raises ``LookupError`` if none."""
    info = next((c for c in read_channel_list(link) if c.type == ChannelType.I2C_CONTROLLER), None)
    if info is None:
        raise LookupError("the channel list has no I2C Controller channel")
    enable_channel(link, info)
    return I2cControllerChannel(info.number, info.base)


def i2c_request(
    i2c: I2cControllerChannel, command: int, address: int, write: bytes = b"", read_length: int = 0
) -> bytes:
    """A request to the 7-bit ``address`` (Table 26).  ``command`` may include ``NO_STOP``.

    ``write`` is the write field: for an SMBus operation the command code and its data, with the
    PEC byte last when PEC is on.  ``read_length`` is bytes to read, or for a block read 0, or 1
    when the PEC byte follows the block.
    """
    return frame(i2c.number, struct.pack("<BBH", command, address, read_length) + write)


def read_request(i2c: I2cControllerChannel, address: int, length: int) -> bytes:
    """A request for an I2C read of ``length`` bytes from the 7-bit ``address`` (Table 26)."""
    return i2c_request(i2c, I2C_READ, address, read_length=length)


def send_i2c(
    link: WireInterface,
    i2c: I2cControllerChannel,
    command: int,
    address: int,
    write: bytes = b"",
    read_length: int = 0,
) -> I2cResponse:
    """Send one request, whatever its command, and return the response.

    This is the raw call: a test that checks a refusal (an unknown command, a long write) uses it
    so that the request is exactly what the test case lists.
    """
    response = send_request(link, i2c_request(i2c, command, address, write, read_length))
    return I2cResponse(response.status, response.payload)


def i2c_read(
    link: WireInterface, i2c: I2cControllerChannel, address: int, length: int
) -> I2cResponse:
    """Command 0: read ``length`` bytes (0 is the address-only read)."""
    return send_i2c(link, i2c, I2C_READ, address, read_length=length)


def i2c_write(
    link: WireInterface, i2c: I2cControllerChannel, address: int, data: bytes
) -> I2cResponse:
    """Command 1: write ``data`` (none is the address-only write)."""
    return send_i2c(link, i2c, I2C_WRITE, address, data)


def i2c_write_read(
    link: WireInterface,
    i2c: I2cControllerChannel,
    address: int,
    data: bytes,
    length: int,
    *,
    no_stop: bool = False,
) -> I2cResponse:
    """Command 3: write ``data``, then read ``length`` bytes.  ``no_stop`` sets bit 7: a repeated
    START between the phases in place of a STOP."""
    command = I2C_WRITE_READ | (NO_STOP if no_stop else 0)
    return send_i2c(link, i2c, command, address, data, length)


def i2c_block_read(
    link: WireInterface, i2c: I2cControllerChannel, address: int, data: bytes, *, pec: bool = False
) -> I2cResponse:
    """Command 2: write ``data`` (the command code, and for a process call the count and bytes),
    then read the count byte and the block.  ``pec`` asks for one more byte, the PEC."""
    return send_i2c(link, i2c, I2C_BLOCK_READ, address, data, int(pec))


def answer_host_notify(link: WireInterface, request: Message) -> None:
    """Send the response to a Host Notify: command 4, Read Length 0, Status 0x00 (Table 26)."""
    payload = struct.pack("<BHB", I2C_HOST_NOTIFY, 0, 0)  # command, Read Length, reserved
    link.send_message(
        HEADER.pack(request.channel, RESPONSE_BIT | Status.SUCCESS, len(payload)) + payload
    )
