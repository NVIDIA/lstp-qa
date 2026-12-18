# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The memory target of the I2C test cases, and the text of what an analyser saw.

The Setup of every I2C case says: "The bus carries the memory target at 0x50 ... the test restores
the byte pattern before each case and, after every write, waits until the write cycle ends."  The
memory target is the EEPROM that the device config lists; byte n of the pattern holds n.

    write_memory   writes in pieces that fit one EEPROM page, waiting for each write cycle
    read_memory    reads in pieces that fit one response
    restore_pattern  writes the pattern the cases expect

``describe_bus`` turns one analyser record into the sequence the cases quote:
``START 0x50W 20 STOP START 0x50R 20 21 22 STOP``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from utils.device_i2c import I2cDevice
from utils.stimulus import BusTransfer, I2cAnalyser
from utils.usb.usb import WireInterface

from .errors import ObmfError
from .i2c import (
    NACK,
    RESPONSE_HEADER_SIZE,
    I2cControllerChannel,
    I2cResponse,
    i2c_read,
    i2c_write,
    i2c_write_read,
)
from .messages import Status
from .registers import read_channel_limits

MEMORY_ADDRESS = 0x50  # the memory target of every I2C case
EEPROM_PATTERN = bytes(range(256))  # byte n holds n
POLL_INTERVAL_S = 0.001
WRITE_CYCLE_DEADLINE_S = 0.5  # longer than any EEPROM write cycle; a Device still busy fails


def pattern_of(length: int, seed: int = 0) -> bytes:
    """``length`` bytes that differ from the memory pattern and from the pattern of another seed."""
    return bytes((n * 37 + seed * 11 + 5) % 256 for n in range(length))


@dataclass(frozen=True)
class Poll:
    """One acknowledge poll: the time since the write it follows, and the response."""

    seconds: float
    response: I2cResponse


def pointer(memory: I2cDevice, offset: int) -> bytes:
    """The memory address of ``offset`` as the first bytes of a write (1 or 2 bytes)."""
    return offset.to_bytes(memory.address_bytes, "big")


def poll_for_acknowledge(
    link: WireInterface, i2c: I2cControllerChannel, address: int, since: float, deadline_s: float
) -> list[Poll]:
    """Read one byte of ``address`` every millisecond until it answers or ``deadline_s`` passes.

    ``since`` is the ``time.monotonic()`` of the write the polls follow.  The last poll is the
    first to be acknowledged, or the last one before the deadline.
    """
    polls = []
    while True:
        response = i2c_read(link, i2c, address, 1)
        polls.append(Poll(time.monotonic() - since, response))
        if response.status != NACK or polls[-1].seconds >= deadline_s:
            return polls
        time.sleep(POLL_INTERVAL_S)


def wait_for_write_cycle(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, since: float | None = None
) -> None:
    """Return when the EEPROM acknowledges its address again.  Fails the test if it never does.

    ``since`` is the ``time.monotonic()`` of the write; it defaults to now.
    """
    since = time.monotonic() if since is None else since
    last = poll_for_acknowledge(link, i2c, memory.address, since, WRITE_CYCLE_DEADLINE_S)[-1]
    if last.response.status != Status.SUCCESS:
        raise ObmfError(
            f"the memory target at {memory.address:#04x} did not answer {last.seconds:.2f} s after "
            f"a write (status {last.response.status:#04x})"
        )


def write_memory(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, offset: int, data: bytes
) -> None:
    """Write ``data`` from ``offset``, one EEPROM page at a time, waiting for each write cycle."""
    end = offset + len(data)
    while offset < end:
        page_end = (offset // memory.page_size + 1) * memory.page_size
        piece = data[: min(end, page_end) - offset]
        response = i2c_write(link, i2c, memory.address, pointer(memory, offset) + piece)
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"write of {len(piece)} byte(s) at {offset:#04x}: status {response.status:#04x}"
            )
        wait_for_write_cycle(link, i2c, memory)
        offset, data = offset + len(piece), data[len(piece) :]


def read_memory(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, offset: int, length: int
) -> bytes:
    """Read ``length`` bytes from ``offset``, in requests of the largest Read Length."""
    largest = max_read_length(link, i2c)
    if largest < 1 and length > 0:
        raise ObmfError(
            f"cannot read {length} byte(s) of the EEPROM: the largest Read Length the channel "
            f"allows is {largest}"
        )
    data = b""
    while len(data) < length:
        piece = min(largest, length - len(data))
        response = i2c_write_read(
            link, i2c, memory.address, pointer(memory, offset + len(data)), piece
        )
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"read of {piece} byte(s) at {offset + len(data):#04x}: "
                f"status {response.status:#04x}"
            )
        if not response.data:
            raise ObmfError(
                f"read of {piece} byte(s) at {offset + len(data):#04x}: Status 0x00 and no data; "
                "the read cannot make progress"
            )
        data += response.data
    return data


def point_at(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, offset: int
) -> None:
    """Set the memory target's pointer to ``offset``: a write that holds the pointer and no data."""
    response = i2c_write(link, i2c, memory.address, pointer(memory, offset))
    if response.status != Status.SUCCESS:
        raise ObmfError(f"setting the pointer to {offset:#04x}: status {response.status:#04x}")


def restore_pattern(link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice) -> None:
    """Make byte n of the memory hold n again, writing only the pages that differ."""
    size = min(memory.size, len(EEPROM_PATTERN))
    held = read_memory(link, i2c, memory, 0, size)
    for page in range(0, size, memory.page_size):
        wanted = EEPROM_PATTERN[page : page + memory.page_size]
        if held[page : page + memory.page_size] != wanted:
            write_memory(link, i2c, memory, page, wanted)


def max_read_length(link: WireInterface, i2c: I2cControllerChannel) -> int:
    """The largest Read Length the channel accepts: MAX_RESPONSE_PAYLOAD_SIZE less the header."""
    return read_channel_limits(link, i2c).max_response - RESPONSE_HEADER_SIZE


def max_write_length(link: WireInterface, i2c: I2cControllerChannel) -> int:
    """The longest write field the channel accepts: MAX_REQUEST_PAYLOAD_SIZE less the header."""
    return read_channel_limits(link, i2c).max_request - 4


# ------------------------------------------------------------------ the bus, as text


def bus_write(address: int, data: bytes) -> str:
    """The bus of a write of ``data`` to ``address``."""
    return " ".join(["START", f"{address:#04x}W", *_hex(data), "STOP"])


def bus_read(address: int, data: bytes) -> str:
    """The bus of a read that returns ``data`` from ``address``."""
    return " ".join(["START", f"{address:#04x}R", *_hex(data), "STOP"])


def bus_write_read(
    address: int, written: bytes, read: bytes, *, repeated_start: bool = False
) -> str:
    """The bus of a write of ``written`` followed by a read that returns ``read``.

    The phases are separated by STOP and START, or by a repeated START when ``repeated_start``.
    """
    between = "RSTART" if repeated_start else "STOP START"
    return " ".join(
        [
            "START",
            f"{address:#04x}W",
            *_hex(written),
            between,
            f"{address:#04x}R",
            *_hex(read),
            "STOP",
        ]
    )


def last_transfer_on_bus(analyser: I2cAnalyser) -> str:
    """What the analyser saw of the last request, as ``describe_bus`` writes it."""
    transfers = analyser.transfers()
    return describe_bus(transfers[-1]) if transfers else "nothing on the bus"


def _hex(data: bytes) -> list[str]:
    return [f"{byte:02X}" for byte in data]


def describe_bus(transfer: BusTransfer) -> str:
    """The bus sequence of one analyser record, in the words the test cases use.

    ``START 0x50W 20 A5 STOP`` is a write of 20 A5.  A write-read is ``START 0x50W 20 STOP START
    0x50R 00 01 02 STOP``, or with ``RSTART`` between the phases when there is no STOP.  A target
    that does not answer gives ``START 0x33R NACK STOP``; one that refuses a data byte shows the
    NACK after that byte.  A request that never reached the bus shows why: ``timeout: ...``.
    """
    if transfer.outcome not in ("ok", "nack", "data nack"):
        return transfer.outcome
    address = f"{transfer.address:#04x}"
    writes_first = bool(transfer.write) or not transfer.reads
    first_phase = f"{address}W" if writes_first else f"{address}R"
    if transfer.outcome == "nack":
        return f"START {first_phase} NACK STOP"
    if transfer.outcome == "data nack":
        return " ".join(["START", first_phase, *_hex(transfer.write), "NACK", "STOP"])
    if not writes_first:
        return " ".join(["START", first_phase, *_hex(transfer.read), "STOP"])
    words = ["START", first_phase, *_hex(transfer.write)]
    if transfer.reads:
        words.append("RSTART" if transfer.no_stop else "STOP START")
        words += [f"{address}R", *_hex(transfer.read)]
    return " ".join([*words, "STOP"])
