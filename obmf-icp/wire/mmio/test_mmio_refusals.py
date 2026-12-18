# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, MMIO channel: what the Device refuses, with which status, and what it leaves alone.

Test spec: TS-WIRE-MMIO-005, 006, 007, 013, 014, 015, 016, 019, 026.

OBMF-ICP 1.0.0 §5.3 Tables 4 and 7: Status 0x06 is "Request size not supported", 0x40 is "Address
out of range", 0x01 is "Invalid request".  B is the window base, S its size, R an address of a
region that can be written and read back.  After every refusal a valid Short Read shows that the
channel still answers.
"""

from __future__ import annotations

import struct

import pytest
from utils.checks import Checks
from utils.device_config import MmioSettings
from utils.obmf.messages import Message, Status, send_request
from utils.obmf.mmio import (
    ADDRESS_OUT_OF_RANGE,
    MMIO_HEADER_SIZE,
    MmioChannel,
    Transaction,
    fill,
    largest_read,
    largest_write,
    long_read,
    long_write,
    raw_request,
    read_span,
    read_with,
    short_read,
    short_write,
    write_with,
)
from utils.obmf.mmio_regions import inside_one_region
from utils.usb.usb import WireInterface

REQUIRES_R = ("mmio_channel", "mmio_scratch_region")
REQUIRES_READ = ("mmio_channel", "mmio_readable_region")


def statuses(responses: list[Message]) -> list[int]:
    return [response.status for response in responses]


def data_lengths(responses: list[Message]) -> list[int]:
    return [len(response.data) for response in responses]


# TS-WIRE-MMIO-005  Sizes above the maximum are refused, the maximum works  [Mandatory when present]
# Covers: MMIO-006, MMIO-018
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_sizes_above_the_maximum_are_refused_and_the_maximum_works(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    too_big_read = mmio.max_read_size + 1
    too_big_write = mmio.max_write_size + 1

    # Steps
    # 1. Short Read and Long Read of MAX_MMIO_READ_SIZE + 1 bytes at R.  Short Write and Long
    #    Write of MAX_MMIO_WRITE_SIZE + 1 data bytes at R (Size = MAX + 7 and MAX + 11).
    refused = [
        short_read(link, mmio, scratch, too_big_read),
        long_read(link, mmio, scratch, too_big_read),
        short_write(link, mmio, scratch, bytes(too_big_write)),
        long_write(link, mmio, scratch, bytes(too_big_write)),
    ]

    # 2. Send a valid Short Read at R.
    still_answers = short_read(link, mmio, scratch, 1)

    # 3. Short Read and Long Read of the most one read can move at R.  Short Write and Long Write
    #    of the most one write can carry at R (MAX_MMIO_WRITE_SIZE, as far as
    #    MAX_REQUEST_PAYLOAD_SIZE allows).
    short_most, long_most = (
        largest_write(mmio, t) for t in (Transaction.SHORT_WRITE, Transaction.LONG_WRITE)
    )
    maxima = [
        short_read(link, mmio, scratch, largest_read(mmio)),
        long_read(link, mmio, scratch, largest_read(mmio)),
        short_write(link, mmio, scratch, bytes(short_most)),
        long_write(link, mmio, scratch, bytes(long_most)),
    ]

    # Checks
    expected_refusals = [Status.REQUEST_SIZE_NOT_SUPPORTED] * 4
    check.equal("MMIO-006", statuses(refused), expected_refusals, "Status of the four oversize")
    check.equal("MMIO-006", data_lengths(refused), [0] * 4, "data bytes of the four oversize")
    check.equal("MMIO-006", still_answers.status, Status.SUCCESS, "Status of the Short Read after")
    check.equal("MMIO-018", statuses(maxima), [Status.SUCCESS] * 4, "Status of the four maxima")
    check.equal(
        "MMIO-018",
        data_lengths(maxima[:2]),
        [largest_read(mmio)] * 2,
        "data bytes of the two maximum reads",
    )


# TS-WIRE-MMIO-006  Out of range answers 0x40 and writes nothing  [Mandatory when present]
# Covers: MMIO-007, MMIO-020
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_out_of_range_answers_0x40_and_writes_nothing(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    first, end = mmio.window_base, mmio.window_end  # B, and B + S
    #   The spans that must stay as they are: R, and the two ends of the window when each lies
    #   in a stable readable region (a write-only or volatile region cannot be compared).
    ends = {"B": (first, 2), "B + S - 2": (end - 2, 2)}
    kept_ends = {
        name: span
        for name, span in ends.items()
        if inside_one_region(mmio_config.readable_regions, *span)
    }
    spans = [*kept_ends.values(), (scratch, 4)]

    def read_spans() -> list[bytes]:
        return [read_span(link, mmio, address, length) for address, length in spans]

    # Steps
    # 1. Fill the 4 bytes at R with 0x11.  Read and keep the 2 bytes at B and the 2 bytes at
    #    B + S - 2.
    fill(link, mmio, scratch, 4, 0x11)
    kept = read_spans()

    # 2. Short Read and Long Read 1 byte at B - 1 and at B + S, and 2 bytes at B - 1 and at
    #    B + S - 1.  Short Write and Long Write 1 byte at B - 1.
    refused = [
        short_read(link, mmio, first - 1, 1), long_read(link, mmio, first - 1, 1),
        short_read(link, mmio, end, 1), long_read(link, mmio, end, 1),
        short_read(link, mmio, first - 1, 2), long_read(link, mmio, first - 1, 2),
        short_read(link, mmio, end - 1, 2), long_read(link, mmio, end - 1, 2),
        short_write(link, mmio, first - 1, b"\x22"), long_write(link, mmio, first - 1, b"\x22"),
    ]  # fmt: skip

    # 3. Short Write 2 bytes at B - 1, Long Write 2 bytes at B + S - 1, Long Write
    #    MAX_MMIO_WRITE_SIZE + 1 bytes at R.  Read the three spans of step 1 again.
    writes = [
        short_write(link, mmio, first - 1, b"\x22\x22"),
        long_write(link, mmio, end - 1, b"\x22\x22"),
        long_write(link, mmio, scratch, bytes([0x22]) * (mmio.max_write_size + 1)),
    ]
    after = read_spans()

    # 4. Short Read 1 byte at B + S - 1.
    last_byte = short_read(link, mmio, end - 1, 1)

    # Checks
    check.equal(
        "MMIO-007", statuses(refused), [ADDRESS_OUT_OF_RANGE] * len(refused), "Status of step 2"
    )
    check.equal("MMIO-007", data_lengths(refused), [0] * len(refused), "data bytes of step 2")
    check.equal("MMIO-007", last_byte.status, Status.SUCCESS, "Status of the read at B + S - 1")
    check.equal("MMIO-007", len(last_byte.data), 1, "data bytes of the read at B + S - 1")
    check.equal(
        "MMIO-020",
        statuses(writes),
        [ADDRESS_OUT_OF_RANGE, ADDRESS_OUT_OF_RANGE, Status.REQUEST_SIZE_NOT_SUPPORTED],
        "Status of the three writes of step 3",
    )
    check.equal("MMIO-020", after[-1], bytes([0x11]) * 4, "the 4 bytes at R")
    check.equal(
        "MMIO-020", after[:-1], kept[:-1], f"the bytes at {' and at '.join(kept_ends) or 'no end'}"
    )


# TS-WIRE-MMIO-007  A failed read carries no data  [Mandatory when present]
# Covers: MMIO-015
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_a_failed_read_carries_no_data(
    link: WireInterface, mmio: MmioChannel, readable_address: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled.

    # Steps
    # 1. Short Read and Long Read 1 byte at B + S (Status 0x40).
    out_of_range = [
        short_read(link, mmio, mmio.window_end, 1),
        long_read(link, mmio, mmio.window_end, 1),
    ]

    # 2. Short Read MAX_MMIO_READ_SIZE + 1 bytes at R (Status 0x06).
    too_long = short_read(link, mmio, readable_address, mmio.max_read_size + 1)

    # Checks
    for what, response in zip(
        ("Short Read", "Long Read", "oversize Short Read"), [*out_of_range, too_long]
    ):
        check.true("MMIO-015", response.status != Status.SUCCESS, f"{what} has a non-zero Status")
        check.equal(
            "MMIO-015", len(response.payload), MMIO_HEADER_SIZE, f"payload of the failed {what}"
        )


# TS-WIRE-MMIO-013  Truncated MMIO request  [Mandatory when present]
# Covers: MMIO-025
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_truncated_mmio_request_gets_0x06_and_changes_nothing(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    short_write_header = bytes([Transaction.SHORT_WRITE, 0])
    long_write_header = bytes([Transaction.LONG_WRITE, 0])
    short_read_header = bytes([Transaction.SHORT_READ, 0])
    long_read_header = bytes([Transaction.LONG_READ, 0])

    # Steps
    # 1. Fill 8 bytes at R with 0x11.
    fill(link, mmio, scratch, 8, 0x11)

    # 2. Send a Short Write with Size 5 (header and 3 address bytes), a Long Write with Size 9, a
    #    Short Read with Size 7 and a Long Read with Size 11 (each one byte short of its Read
    #    Length).
    truncated = [
        send_request(link, raw_request(mmio, short_write_header, bytes(3))),
        send_request(link, raw_request(mmio, long_write_header, bytes(7))),
        send_request(link, raw_request(mmio, short_read_header, bytes(4) + b"\x01")),
        send_request(link, raw_request(mmio, long_read_header, bytes(8) + b"\x01")),
    ]

    # 3. Read the 8 bytes at R, then send a valid Short Read at R.
    kept = read_span(link, mmio, scratch, 8)
    still_answers = short_read(link, mmio, scratch, 1)

    # Checks
    check.equal(
        "MMIO-025",
        statuses(truncated),
        [Status.REQUEST_SIZE_NOT_SUPPORTED] * 4,
        "Status of the four truncated requests",
    )
    check.equal("MMIO-025", kept, bytes([0x11]) * 8, "the 8 bytes at R")
    check.equal("MMIO-025", still_answers.status, Status.SUCCESS, "Status of the Short Read after")


# TS-WIRE-MMIO-014  Reserved MMIO transaction types  [Mandatory when present]
# Covers: MMIO-026
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_reserved_transaction_types_get_0x01_and_change_nothing(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    reserved_types = (4, 5, 6, 7)

    # Steps
    # 1. Fill 4 bytes at R with 0x11.
    fill(link, mmio, scratch, 4, 0x11)

    # 2. For each type 4, 5, 6 and 7, send a request with that type in byte 0 and the body of a
    #    Short Write (address R, 4 data bytes of 0xEE, Size 10).
    short_write_body = struct.pack("<I", scratch) + bytes([0xEE]) * 4
    refused = [
        send_request(link, raw_request(mmio, bytes([kind, 0]), short_write_body))
        for kind in reserved_types
    ]

    # 3. Read the 4 bytes at R, then send a valid Short Read at R.
    kept = read_span(link, mmio, scratch, 4)
    still_answers = short_read(link, mmio, scratch, 1)

    # Checks
    check.equal("MMIO-026", statuses(refused), [Status.INVALID] * 4, "Status of types 4 to 7")
    check.equal("MMIO-026", kept, bytes([0x11]) * 4, "the 4 bytes at R")
    check.equal("MMIO-026", still_answers.status, Status.SUCCESS, "Status of the Short Read after")


# TS-WIRE-MMIO-015  Non-zero reserved MMIO header bits  [Mandatory when present]
# Covers: MMIO-027
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_reserved_header_bits_get_0x01(
    link: WireInterface, mmio: MmioChannel, readable_address: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled.
    read_body = struct.pack("<IH", readable_address, 4)  # a Short Read of 4 bytes at R

    # Steps
    # 1. Short Read 4 bytes at R with byte 0 = 0x08, 0x80 and 0xF8, each with byte 1 = 0x00.
    # 2. Short Read 4 bytes at R with byte 0 = 0x00 and byte 1 = 0x01 and 0xFF.
    headers = [bytes([byte0, 0x00]) for byte0 in (0x08, 0x80, 0xF8)]
    headers += [bytes([0x00, byte1]) for byte1 in (0x01, 0xFF)]
    refused = {
        header: send_request(link, raw_request(mmio, header, read_body)) for header in headers
    }

    # 3. Send a valid Short Read at R.
    still_answers = short_read(link, mmio, readable_address, 4)

    # Checks
    for header, response in refused.items():
        check.equal(
            "MMIO-027", response.status, Status.INVALID, f"Status of header bytes {header.hex()}"
        )
    check.equal("MMIO-027", still_answers.status, Status.SUCCESS, "Status of the Short Read after")


# TS-WIRE-MMIO-016  Zero read length  [Mandatory when present]
# Covers: MMIO-028
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_zero_read_length_gets_0x06(
    link: WireInterface, mmio: MmioChannel, readable_address: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled.

    # Steps
    # 1. Send a Short Read and a Long Read with Read Length 0 at R.
    zero_length = [
        read_with(link, mmio, Transaction.SHORT_READ, readable_address, 0),
        read_with(link, mmio, Transaction.LONG_READ, readable_address, 0),
    ]

    # 2. Send a valid Short Read at R.
    still_answers = short_read(link, mmio, readable_address, 1)

    # Checks
    for what, response in zip(("Short Read", "Long Read"), zero_length):
        check.equal(
            "MMIO-028", response.status, Status.REQUEST_SIZE_NOT_SUPPORTED, f"Status of {what}"
        )
        check.equal("MMIO-028", len(response.payload), MMIO_HEADER_SIZE, f"payload of {what}")
    check.equal("MMIO-028", still_answers.status, Status.SUCCESS, "Status of the Short Read after")


# TS-WIRE-MMIO-026  MMIO write without data  [Mandatory when present]
# Covers: MMIO-037
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_write_without_data_gets_0x06_and_one_byte_still_lands(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.
    #   Errata 1 issue 1: a write request carries at least one byte of Data.  It gives no status;
    #   0x06 is the answer the program took for a zero read length (Q23).
    last_byte = scratch + 7

    # Steps
    # 1. Fill 8 bytes at R with 0x11.
    fill(link, mmio, scratch, 8, 0x11)

    # 2. Send a Short Write with Size 6 (no data) and a Long Write with Size 10 (no data) at R + 7.
    without_data = [
        write_with(link, mmio, Transaction.SHORT_WRITE, last_byte, b""),
        write_with(link, mmio, Transaction.LONG_WRITE, last_byte, b""),
    ]

    # 3. Send a Short Write of 1 byte 0xEE at R + 7 (Size 7), then read the 8 bytes at R.
    smallest_write = short_write(link, mmio, last_byte, b"\xee")
    after = read_span(link, mmio, scratch, 8)

    # Checks
    for what, response in zip(("Short Write", "Long Write"), without_data):
        check.equal(
            "MMIO-037",
            response.status,
            Status.REQUEST_SIZE_NOT_SUPPORTED,
            f"Status of a {what} without data",
        )
        check.equal(
            "MMIO-037", len(response.payload), MMIO_HEADER_SIZE, f"payload of the {what} refusal"
        )
    check.equal("MMIO-037", smallest_write.status, Status.SUCCESS, "Status of the 1-byte write")
    check.equal("MMIO-037", after, bytes([0x11]) * 7 + b"\xee", "the 8 bytes at R")


# TS-WIRE-MMIO-019  A 32-bit range does not wrap  [Mandatory when present]
# Covers: MMIO-031
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_a_32_bit_range_does_not_wrap(
    link: WireInterface, mmio: MmioChannel, readable_address: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled.

    # Steps
    # 1. Short Read 2 bytes at 0xFFFFFFFF, 4 bytes at 0xFFFFFFFE and 8 bytes at 0xFFFFFFFC.
    reads = [
        short_read(link, mmio, 0xFFFF_FFFF, 2),
        short_read(link, mmio, 0xFFFF_FFFE, 4),
        short_read(link, mmio, 0xFFFF_FFFC, 8),
    ]

    # 2. Short Write 2 bytes at 0xFFFFFFFF.
    write = write_with(link, mmio, Transaction.SHORT_WRITE, 0xFFFF_FFFF, b"\x22\x22")

    # 3. Short Read 2 bytes at R.
    still_answers = short_read(link, mmio, readable_address, 2)

    # Checks
    refused = [*reads, write]
    check.equal(
        "MMIO-031", statuses(refused), [ADDRESS_OUT_OF_RANGE] * 4, "Status of steps 1 and 2"
    )
    check.equal("MMIO-031", data_lengths(refused), [0] * 4, "data bytes of steps 1 and 2")
    check.equal("MMIO-031", still_answers.status, Status.SUCCESS, "Status of the read at R")
