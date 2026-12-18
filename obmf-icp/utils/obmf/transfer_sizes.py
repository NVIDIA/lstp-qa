# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Messages of the sizes that the USB class makes special, at the speed the link has now.

Two cases look at the same thing at every USB speed the Device claims, and at the current speed
only.  The current-speed case is a wire case (``wire/``); the per-speed case needs a port that
limits the speed and is a manual case (``manual/``).  Both take their stimulus from here, so that
they send the same messages, and each keeps its own checks.

* Termination of a response on Bulk IN (OBMF-ICP over USB 1.0, USB-015 and USB-028): a response
  ends with a short packet, or with a zero-length packet (ZLP) when its length is an exact
  multiple of wMaxPacketSize (``mps``).
* Messages of the size the Device advertises (MSG-015): wMaxWrTransferSize and wMaxRdTransferSize.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils.usb.usb import BulkMessage, WireInterface

from .channel0 import find_readable_address, find_writable_address
from .messages import (
    SHORT_READ_RESPONSE_OVERHEAD,
    SHORT_WRITE_OVERHEAD,
    Message,
    byte_pattern,
    read_in_single_packets,
    send_request,
    short_read,
    short_write,
)

# -------------------------------------------------------------- termination on Bulk IN


def response_sizes(mps: int) -> list[int]:
    """N x mps - 1, N x mps and N x mps + 1 bytes, for N = 1 and N = 2."""
    return [n * mps + delta for n in (1, 2) for delta in (-1, 0, 1)]


@dataclass(frozen=True)
class ResponseEnding:
    """How one response ended on Bulk IN, and what followed it."""

    response_size: int  # the length that the Short Read asked for, header included
    mps: int  # wMaxPacketSize at the speed of the link
    message: BulkMessage  # the response as the host read it, packet by packet
    after: list[BulkMessage]  # what Bulk IN delivered in the idle window after the response

    @property
    def is_exact_multiple(self) -> bool:
        """The response is a whole number of packets, so a ZLP has to end it."""
        return self.response_size % self.mps == 0

    @property
    def zlps(self) -> int:
        """Zero-length packets in the response."""
        return sum(packet.is_zlp for packet in self.message.packets)


def observe_response_endings(link: WireInterface) -> list[ResponseEnding]:
    """Send Short Reads whose response is N x mps - 1, N x mps and N x mps + 1 bytes long.

    N is 1 and 2, and only the lengths up to wMaxRdTransferSize are asked for: a larger response
    may be refused, which TS-WIRE-USB-006 checks.  Each response is read one packet at a time,
    then Bulk IN is read for the idle window.  The list is empty when wMaxRdTransferSize is below
    even the shortest length (it may be as small as 70, under one packet at some speeds); that
    leaves nothing to test and does not violate USB-015.
    """
    mps = link.max_packet_size
    largest = link.functional().w_max_rd_transfer_size
    sizes = [size for size in response_sizes(mps) if size <= largest]
    if not sizes:
        return []
    address = find_readable_address(link, length=max(sizes) - SHORT_READ_RESPONSE_OVERHEAD)
    endings = []
    for size in sizes:
        link.send_message(short_read(address, size - SHORT_READ_RESPONSE_OVERHEAD))
        message = link.read_message(allow_unfinished=True)
        endings.append(ResponseEnding(size, mps, message, link.bulk_in_messages()))
    return endings


# -------------------------------------------------------------- the advertised size


@dataclass(frozen=True)
class WriteOfAdvertisedSize:
    """A Short Write whose whole message has the given size, and the region read back after it."""

    size: int  # the whole message, header included
    written: bytes
    response: Message
    read_back: bytes


@dataclass(frozen=True)
class ReadOfAdvertisedSize:
    """A Short Read whose whole response has the given size."""

    size: int  # the whole response, header included
    response: Message
    expected: bytes  # what the region holds as far as the writes reached; may be shorter


def exercise_advertised_sizes(
    link: WireInterface,
) -> tuple[list[WriteOfAdvertisedSize], list[ReadOfAdvertisedSize]]:
    """Messages of wMaxWrTransferSize, wMaxRdTransferSize and one byte less of each.

    First a Short Write of each size, each read back in single-packet reads; then a Short Read
    whose response is each size.  The region is the writable one that takes the largest write
    (``find_writable_address`` skips the test when there is none).  A read may run on past what
    was written, so ``expected`` is only the part that the longest write set.
    """
    functional = link.functional()
    write_sizes = [functional.w_max_wr_transfer_size - drop for drop in (0, 1)]
    read_sizes = [functional.w_max_rd_transfer_size - drop for drop in (0, 1)]
    address = find_writable_address(link, length=max(write_sizes) - SHORT_WRITE_OVERHEAD)

    writes = []
    for size in write_sizes:
        written = byte_pattern(size - SHORT_WRITE_OVERHEAD)
        response = send_request(link, short_write(address, written))
        read_back = read_in_single_packets(link, address, len(written))
        writes.append(WriteOfAdvertisedSize(size, written, response, read_back))

    longest_write = byte_pattern(max(write_sizes) - SHORT_WRITE_OVERHEAD)
    reads = []
    for size in read_sizes:
        length = size - SHORT_READ_RESPONSE_OVERHEAD
        response = send_request(link, short_read(address, length))
        reads.append(ReadOfAdvertisedSize(size, response, longest_write[:length]))
    return writes, reads
