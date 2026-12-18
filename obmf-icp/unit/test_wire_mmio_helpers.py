# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The MMIO helpers of the wire tests: one-byte reads at the ends of a region, region lookup."""

from __future__ import annotations

import pytest
from utils.device_config import MmioRegion
from utils.obmf import mmio_edges
from utils.obmf.mmio_edges import edges_of, read_edges_one_byte_at_a_time
from utils.obmf.mmio_regions import inside_one_region

MEMORY = bytes(range(256))


def test_edges_are_the_first_and_last_bytes() -> None:
    assert edges_of(MEMORY, edge=4) == (b"\x00\x01\x02\x03", b"\xfc\xfd\xfe\xff")


def test_edges_of_short_data_are_all_of_it() -> None:
    assert edges_of(b"\x01\x02", edge=4) == (b"\x01\x02", b"\x01\x02")


def test_edges_of_nothing_are_empty() -> None:
    assert edges_of(b"", edge=4) == (b"", b"")


@pytest.mark.parametrize("size", [3, 8, 200])
def test_one_byte_reads_return_the_ends_of_the_region(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    asked = []

    def read_span(link: object, mmio: object, address: int, length: int, chunk: int) -> bytes:
        asked.append((address, length, chunk))
        return MEMORY[address : address + length]

    monkeypatch.setattr(mmio_edges, "read_span", read_span)
    base = 16

    first, last = read_edges_one_byte_at_a_time(None, None, base, size, edge=4)

    count = min(4, size)
    assert first == MEMORY[base : base + count]
    assert last == MEMORY[base + size - count : base + size]
    assert {chunk for _, _, chunk in asked} == {1}


REGIONS = [MmioRegion("a", address=0x100, size=0x100), MmioRegion("b", address=0x200, size=0x100)]


@pytest.mark.parametrize(
    ("address", "length", "expected"),
    [
        (0x100, 0x100, True),  # the whole of region a
        (0x1FF, 1, True),  # the last byte of a
        (0x1FF, 2, False),  # crosses from a into b: not within one region
        (0x0FF, 1, False),  # before a
        (0x300, 1, False),  # after b
    ],
)
def test_a_span_must_lie_within_a_single_region(address: int, length: int, expected: bool) -> None:
    assert inside_one_region(REGIONS, address, length) is expected
