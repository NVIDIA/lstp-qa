# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One-byte MMIO reads on a bounded part of a region.

A read of one byte costs one USB round trip, so reading a whole region that way grows with its
size, and a window of several MiB takes hours.  The tests that compare one-byte reads with the
larger reads do it at both ends of each region, where an alignment or length fault shows, and
use the full-size reads for the rest.
"""

from __future__ import annotations

from utils.obmf.mmio import MmioChannel, read_span
from utils.usb.usb import WireInterface

EDGE_BYTES = 64  # bytes read one at a time at each end of a region


def edges_of(data: bytes, edge: int = EDGE_BYTES) -> tuple[bytes, bytes]:
    """The first and the last ``edge`` bytes of ``data`` (all of it when it is shorter)."""
    count = min(edge, len(data))
    return data[:count], data[len(data) - count :]


def read_edges_one_byte_at_a_time(
    link: WireInterface, mmio: MmioChannel, address: int, size: int, edge: int = EDGE_BYTES
) -> tuple[bytes, bytes]:
    """The first and the last ``edge`` bytes of the region at ``address``, each byte read with
    its own Short Read."""
    count = min(edge, size)
    first = read_span(link, mmio, address, count, chunk=1)
    last = read_span(link, mmio, address + size - count, count, chunk=1)
    return first, last
