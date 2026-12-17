# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, MMIO channel: the four transactions move the bytes they are asked to move.

Test spec: TS-WIRE-MMIO-001, 002, 003, 004, 012, 021.

OBMF-ICP 1.0.0 §5.3, Errata 1 issue 1 (the data of a write is Size - 6 for Short, Size - 10 for
Long).  B is the window base, S its size, R an address of a region that can be written and read
back.  A response repeats the 2-byte MMIO header, so ``len(response.payload)`` is N + 2 for a
read of N bytes and 2 for a write.
"""

from __future__ import annotations

import random

import pytest
from utils.checks import Checks
from utils.device_config import SCRATCH_SIZE, MmioSettings
from utils.obmf.messages import Status
from utils.obmf.mmio import (
    ADDRESS_OUT_OF_RANGE,
    MMIO_HEADER_SIZE,
    MmioChannel,
    Transaction,
    fill,
    first_difference,
    known_bytes,
    largest_write,
    long_read,
    long_write,
    read_span,
    short_read,
    short_write,
    write_span,
    write_with,
)
from utils.usb.usb import WireInterface

REQUIRES_R = ("mmio_channel", "mmio_scratch_region")


# TS-WIRE-MMIO-001  Short Read returns the bytes  [Mandatory when present]
# Covers: MMIO-001
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_short_read_returns_the_bytes(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled (fixture `mmio`); R is a region that can be written.

    # Steps
    # 1. Write 64 known bytes at R + 1 with Short Write.  The reads of step 2 reach up to R + 66,
    #    so the prototype writes 67 bytes; the spec's 64 leave the last bytes of the longest
    #    reads unwritten.  `write_span` splits the write at MAX_MMIO_WRITE_SIZE and fails the
    #    test when a write is refused, so a refused setup is not reported as a read problem.
    written = known_bytes(67)
    write_span(link, mmio, scratch + 1, written)

    # 2. Short Read lengths 1, 2, 3, 7 and 64 at R + 1, R + 2 and R + 3 (Size 8).
    reads = {
        (offset, length): short_read(link, mmio, scratch + offset, length)
        for offset in (1, 2, 3)
        for length in (1, 2, 3, 7, 64)
    }

    # 3. Short Read 1 byte at the last byte of the region that holds R.
    last = mmio_config.end_of_region_holding(scratch)
    last_read = short_read(link, mmio, last, 1)

    # Checks
    for (offset, length), response in reads.items():
        what = f"Short Read of {length} bytes at R + {offset}"
        expected = written[offset - 1 : offset - 1 + length]
        check.equal("MMIO-001", response.status, Status.SUCCESS, f"Status of {what}")
        check.equal(
            "MMIO-001", len(response.payload), MMIO_HEADER_SIZE + length, f"payload of {what}"
        )
        check.equal("MMIO-001", response.data, expected, f"data of {what}")
    check.equal("MMIO-001", last_read.status, Status.SUCCESS, "Status of the read at the end")
    check.equal("MMIO-001", len(last_read.data), 1, "data bytes of the read at the end")


# TS-WIRE-MMIO-002  Long Read returns the bytes  [Mandatory when present]
# Covers: MMIO-003
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_long_read_returns_the_bytes(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.

    # Steps
    # 1. Write 40 known bytes at R + 7 with Short Write (split at MAX_MMIO_WRITE_SIZE; a refusal
    #    fails the test as a setup problem).
    written = known_bytes(40)
    write_span(link, mmio, scratch + 7, written)

    # 2. Long Read 40 bytes at R + 7 and 3 bytes at R + 8 (Size 12).
    whole = long_read(link, mmio, scratch + 7, 40)
    inner = long_read(link, mmio, scratch + 8, 3)

    # 3. Long Read 1 byte at address 2^32 + B.  Only the upper 32 bits differ from B.
    above_32_bits = long_read(link, mmio, (1 << 32) + mmio.window_base, 1)

    # Checks
    check.equal("MMIO-003", whole.status, Status.SUCCESS, "Status of the 40-byte Long Read")
    check.equal("MMIO-003", whole.data, written, "data of the 40-byte Long Read")
    check.equal("MMIO-003", inner.status, Status.SUCCESS, "Status of the 3-byte Long Read")
    check.equal("MMIO-003", inner.data, written[1:4], "data of the 3-byte Long Read")
    check.equal(
        "MMIO-003", above_32_bits.status, ADDRESS_OUT_OF_RANGE, "Status of the read at 2^32 + B"
    )


# TS-WIRE-MMIO-003  Short Write stores the bytes  [Mandatory when present]
# Covers: MMIO-002, MMIO-016
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_short_write_stores_the_bytes(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    most = min(largest_write(mmio, Transaction.SHORT_WRITE), SCRATCH_SIZE - 8)

    # Steps
    # 1. Short Write N = 1, 2, 9, 64 and the most one write can carry, at offsets 0, 1, 5 and 3
    #    of R.  After each, Short Read the same N bytes.
    writes = []
    for size in (1, 2, 9, 64, most):
        for offset in (0, 1, 5, 3):
            data = known_bytes(size, start=offset)
            response = short_write(link, mmio, scratch + offset, data)
            read_back = short_read(link, mmio, scratch + offset, size)
            writes.append((size, offset, data, response, read_back))

    # 2. Fill N + 1 bytes at R with 0xAA, then Short Write N bytes of 0x55 at R (Size = N + 6),
    #    for N = 1, 64 and the most one write can carry.  Read N + 1 bytes.
    around = {}
    for size in (1, 64, most):
        fill(link, mmio, scratch, size + 1, 0xAA)
        short_write(link, mmio, scratch, bytes([0x55]) * size)
        around[size] = read_span(link, mmio, scratch, size + 1)

    # Checks
    for size, offset, data, response, read_back in writes:
        what = f"Short Write of {size} bytes at R + {offset}"
        check.equal("MMIO-002", response.status, Status.SUCCESS, f"Status of {what}")
        check.equal("MMIO-002", len(response.payload), MMIO_HEADER_SIZE, f"payload of {what}")
        check.equal("MMIO-002", read_back.data, data, f"bytes read back after {what}")
    for size, after in around.items():
        expected = bytes([0x55]) * size + bytes([0xAA])
        check.equal(
            "MMIO-016", after, expected,
            f"the {size + 1} bytes at R after a Short Write of {size} bytes of 0x55",
        )  # fmt: skip


# TS-WIRE-MMIO-004  Long Write stores the bytes  [Mandatory when present]
# Covers: MMIO-004, MMIO-017
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_long_write_stores_the_bytes(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    most = min(largest_write(mmio, Transaction.LONG_WRITE), SCRATCH_SIZE - 8)

    # Steps
    # 1. Long Write the most one write can carry at R + 2 (Size = N + 10).  Long Read it back.
    data = known_bytes(most)
    write = long_write(link, mmio, scratch + 2, data)
    read_back = long_read(link, mmio, scratch + 2, most)

    # 2. Long Write 8 bytes of 0xEE at address 2^32 + R.  Read 8 bytes at R.
    before = read_span(link, mmio, scratch, 8)
    high_write = long_write(link, mmio, (1 << 32) + scratch, bytes([0xEE]) * 8)
    after = read_span(link, mmio, scratch, 8)

    # 3. Fill N + 1 bytes at R with 0xAA, then Long Write N bytes of 0x55 at R (Size = N + 10),
    #    for N = 1, 64 and the most one write can carry.  Read N + 1 bytes.
    around = {}
    for size in (1, 64, most):
        fill(link, mmio, scratch, size + 1, 0xAA)
        long_write(link, mmio, scratch, bytes([0x55]) * size)
        around[size] = read_span(link, mmio, scratch, size + 1)

    # Checks
    check.equal("MMIO-004", write.status, Status.SUCCESS, "Status of the Long Write")
    check.equal("MMIO-004", len(write.payload), MMIO_HEADER_SIZE, "payload of the Long Write")
    check.equal("MMIO-004", read_back.data, data, "bytes read back after the Long Write")
    check.equal(
        "MMIO-004", high_write.status, ADDRESS_OUT_OF_RANGE, "Status of the write at 2^32 + R"
    )
    check.equal("MMIO-004", after, before, "the 8 bytes at R after the refused write")
    for size, after_write in around.items():
        expected = bytes([0x55]) * size + bytes([0xAA])
        check.equal(
            "MMIO-017", after_write, expected,
            f"the {size + 1} bytes at R after a Long Write of {size} bytes of 0x55",
        )  # fmt: skip


# TS-WIRE-MMIO-012  Data integrity over a span  [Mandatory when present]
# Covers: MMIO-011
# Needs: usb-host
@pytest.mark.slow
@pytest.mark.requires(*REQUIRES_R)
def test_data_integrity_over_a_span(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    seed = 11
    lengths = (1, 2, 3, 5, 7, 8, 13, 31, 63, 64, 65, "most")

    # Steps
    # 1. Keep a model of the 512 bytes at R.  Fill them with a known pattern.
    model = bytearray(known_bytes(SCRATCH_SIZE))
    write_span(link, mmio, scratch, bytes(model))

    # 2. Run 40 writes, alternating Short and Long Write, at random unaligned offsets (seed 11).
    #    Lengths come from the list, "most" being the most one write carries, capped at the span.
    #    Update the model after each.
    chooser = random.Random(seed)
    refused = []
    for number in range(40):
        transaction = Transaction.SHORT_WRITE if number % 2 == 0 else Transaction.LONG_WRITE
        length = chooser.choice(lengths)
        if length == "most":
            length = largest_write(mmio, transaction)
        length = min(length, SCRATCH_SIZE)
        offset = chooser.randrange(SCRATCH_SIZE - length + 1)
        data = known_bytes(length, start=number)
        response = write_with(link, mmio, transaction, scratch + offset, data)
        if response.status != Status.SUCCESS:
            refused.append(f"write {number} ({transaction.name}, {length} bytes at R + {offset})")
        model[offset : offset + length] = data

    # 3. Read the span in chunks of at most the most one read can move.
    read_back = read_span(link, mmio, scratch, SCRATCH_SIZE)

    # Checks
    check.equal("MMIO-011", refused, [], f"writes refused (seed {seed})")
    check.equal(
        "MMIO-011", read_back, bytes(model),
        f"the span against the model (seed {seed}): {first_difference(read_back, bytes(model))}",
    )  # fmt: skip


# TS-WIRE-MMIO-021  All four transactions see the same memory  [Recommended]
# Covers: MMIO-005
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_all_four_transactions_see_the_same_memory(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.

    # Steps
    # 1. Short Write 01 02 03 04 at R + 16, then Long Read 4 bytes at R + 16.
    short_write_response = short_write(link, mmio, scratch + 16, bytes([1, 2, 3, 4]))
    long_read_response = long_read(link, mmio, scratch + 16, 4)

    # 2. Long Write AA BB at R + 18, then Short Read 4 bytes at R + 16.
    long_write_response = long_write(link, mmio, scratch + 18, bytes([0xAA, 0xBB]))
    short_read_response = short_read(link, mmio, scratch + 16, 4)

    # Checks
    responses = (short_write_response, long_read_response, long_write_response, short_read_response)
    check.equal(
        "MMIO-005", [r.status for r in responses], [Status.SUCCESS] * 4, "Status of the four"
    )
    check.equal(
        "MMIO-005", long_read_response.data, bytes([1, 2, 3, 4]), "Long Read after Short Write"
    )
    check.equal(
        "MMIO-005",
        short_read_response.data,
        bytes([1, 2, 0xAA, 0xBB]),
        "Short Read after Long Write",
    )
