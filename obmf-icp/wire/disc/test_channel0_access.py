# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: how Channel 0 answers MMIO requests (Short transactions, malformed requests).

Test spec: TS-WIRE-DISC-001, 002, 003, 004, 022, 023, 024, 030, 033, 034, 044.

Reading guide: a response is a `Message` (`.status`, `.data` without the 2-byte MMIO header,
`.payload` with it). A request is plain `bytes`, built by `short_read`, `short_write` or a
function of `defects.py`. `S` is the start of a writable Channel 0 location that takes the data of
the test (`find_writable_address`); a Device without a vendor-defined region has none, and the
test that needs `S` is skipped.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    CH_HEADER_SIZE,
    CH_NAME,
    OBMF_VER_BYTES,
    find_writable_address,
    find_writable_region,
    read_channel_table,
    read_register,
    write_register,
)
from utils.obmf.defects import (
    long_read_request,
    long_write_request,
    reserved_mmio_type_request,
    short_write_without_data,
    truncated_short_read,
    truncated_short_write,
    with_mmio_header,
)
from utils.obmf.discovery import (
    power_cycle,
    read_channel_header,
    read_obmf_ver_response,
    short_reads,
)
from utils.obmf.messages import Status, byte_pattern, send_request, short_read, short_write
from utils.obmf.mmio import ADDRESS_OUT_OF_RANGE
from utils.obmf.reset_kinds import skip_when_power_cycle_was_left_out
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

OFFSETS_AROUND_S = (0, 1, 3, 0x2D)  # alignments the Device has to accept
SIXTY_FOUR = 64
RESERVED_MMIO_TYPES = (0x04, 0x07)  # Table 5: 0 Short Read, 1 Short Write, 2 and 3 Long
# §5.15 uses the Table 5 MMIO header. A failed read omits Data (Table 9) and
# a write has no transaction payload (Table 11); both still carry that header (OQ-19).
SHORT_READ_HEADER = b"\x00\x00"
SHORT_WRITE_HEADER = b"\x01\x00"


# TS-WIRE-DISC-001  Channel 0 answers after every reset  [Mandatory]
# Covers: DISC-001
# Needs: usb-host, power-cycle (for step 3; steps 1 and 2 run without it)
def test_channel0_answers_after_every_reset(
    link: WireInterface, optional_power_switch: PowerSwitch | None, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel other than Channel 0 is disabled: no request has enabled one.

    # Steps
    # 1. Send Channel 0 Short Read at address 0x00, Read Length 2. Save the response.
    answers = {"at start": read_obmf_ver_response(link)}

    # 2. Reset the USB port, wait for enumeration and repeat step 1.
    link.reset_port()
    answers["after a USB bus reset"] = read_obmf_ver_response(link)

    # 3. Power-cycle the Device, wait for enumeration and repeat step 1.  A bench with no power
    #    switch leaves this step out; the test is skipped after its checks.
    if optional_power_switch is not None:
        power_cycle(link, optional_power_switch)
        answers["after a power cycle"] = read_obmf_ver_response(link)

    # 4. Where the Device offers an OBMF or interface reset (OQ-20), perform it and repeat
    #    step 1. The Device has none that the benches can trigger yet.

    # Checks
    for when, response in answers.items():
        seen = (response.channel, response.rq_resp, response.status, response.data)
        check.equal("DISC-001", seen, (0, 1, Status.SUCCESS, OBMF_VER_BYTES), f"response {when}")
    skip_when_power_cycle_was_left_out(optional_power_switch)


# TS-WIRE-DISC-002  Channel 0 usable before any channel is enabled  [Mandatory]
# Covers: DISC-018
# Needs: usb-host, power-cycle
def test_channel0_usable_before_any_channel_is_enabled(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Power-cycle the Device and wait for enumeration.
    power_cycle(link, power_switch)

    # 2. As the first traffic, send Channel 0 Short Read at address 0x00, Read Length 2.
    first_answer = read_obmf_ver_response(link)

    # 3. Read the header of every listed channel.
    bases = [base for _, base in read_channel_table(link)]
    if not bases:
        pytest.skip("the Device has no channel 1 for the CHANNEL_NAME write")
    header_reads = [short_reads(link, base, CH_HEADER_SIZE) for base in bases]

    # 4. Write CHANNEL_NAME of channel 1 with the 16 bytes read from it.
    first_channel = read_channel_header(link, 1, bases[0])
    name_write = send_request(link, short_write(bases[0] + CH_NAME, first_channel.name))

    # Checks
    # No request has enabled a channel: the Host has sent nothing but the requests above.
    check.equal(
        "DISC-018",
        (first_answer.status, first_answer.data),
        (Status.SUCCESS, OBMF_VER_BYTES),
        "first read",
    )
    header_statuses = {r.status for reads in header_reads for r in reads}
    check.equal("DISC-018", header_statuses, {Status.SUCCESS}, "statuses of the header reads")
    check.equal("DISC-018", name_write.status, Status.SUCCESS, "status of the CHANNEL_NAME write")


# TS-WIRE-DISC-003  Short transactions of 64 data bytes  [Mandatory]
# Covers: DISC-002, 021
# Needs: usb-host
def test_short_transactions_of_64_data_bytes(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Send Short Read of 64 bytes at addresses 0x00, 0x01, 0x03 and 0x2D.
    reads_at_start = [send_request(link, short_read(n, SIXTY_FOUR)) for n in OFFSETS_AROUND_S]

    # The reads are checked before the writes are set up: a Device without a writable location
    # skips the rest of the case, and a skip keeps the checks that were already made.
    # The response is the 2-byte MMIO header and the 64 data bytes: a payload of 66 bytes.
    for n, read in zip(OFFSETS_AROUND_S, reads_at_start):
        check.equal(
            "DISC-021", (read.status, len(read.payload)), (Status.SUCCESS, 66), f"read {n:#x}"
        )

    # Setup for the writes
    #   Pick a writable Channel 0 location (call it W) from which the 64 bytes written at W+0x2D
    #   still fit: the start of the vendor-defined region, 0x2D + 64 bytes of it.
    #   `find_writable_region` puts the old bytes back; so does the test.
    #   The data is a pattern that differs from byte to byte and is not zero, so a Device that
    #   ignores the writes, or returns the data shifted, does not read back what was written.
    reach = max(OFFSETS_AROUND_S) + SIXTY_FOUR
    writable = find_writable_region(link, reach)
    pattern = byte_pattern(SIXTY_FOUR)
    saved = read_register(link, writable, reach)
    writes, reads_at_w = [], []

    try:
        # 2. At each of W+0, W+1, W+3 and W+0x2D send a Short Write of the 64-byte pattern
        #    (Size 70), then a Short Read of 64 bytes at the same address.
        for offset in OFFSETS_AROUND_S:
            writes.append(send_request(link, short_write(writable + offset, pattern)))
            reads_at_w.append(send_request(link, short_read(writable + offset, SIXTY_FOUR)))
    finally:
        write_register(link, writable, saved)

    # Checks of the writes
    for n, write in zip(OFFSETS_AROUND_S, writes):
        check.equal(
            "DISC-002", (write.status, write.data), (Status.SUCCESS, b""), f"write W+{n:#x}"
        )
    for n, read in zip(OFFSETS_AROUND_S, reads_at_w):
        check.equal(
            "DISC-002", (read.status, read.data), (Status.SUCCESS, pattern), f"read W+{n:#x}"
        )


# TS-WIRE-DISC-004  OBMF_VER  [Mandatory]
# Covers: DISC-004
# Needs: usb-host
def test_obmf_ver(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Send Channel 0 Short Read at address 0x00, Read Length 2. Save the response.
    response = read_obmf_ver_response(link)

    # Checks
    # VERSION_MINOR_BCD 0x00 is byte 0 and VERSION_MAJOR_BCD 0x01 is byte 1: version 1.0.
    check.equal("DISC-004", response.status, Status.SUCCESS, "status")
    check.equal("DISC-004", response.data, OBMF_VER_BYTES, "OBMF_VER bytes, low byte first")


# TS-WIRE-DISC-022  Reserved MMIO transaction types on Channel 0  [Mandatory]
# Covers: DISC-023
# Needs: usb-host
def test_reserved_mmio_transaction_types(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   S is a writable Channel 0 location that takes 64 data bytes, so that "unchanged" can be
    #   checked on storage (`find_writable_address` skips the test when the Device has none).
    scratch = find_writable_address(link, SIXTY_FOUR)

    # Steps
    # 1. Read 64 bytes at S and keep them.
    before = read_register(link, scratch, SIXTY_FOUR)

    # 2. Send MMIO transaction type 0x04, then 0x07, each with an 8-byte address 0, a 2-byte
    #    length 8 and 8 data bytes (Size 20).
    responses = [send_request(link, reserved_mmio_type_request(t)) for t in RESERVED_MMIO_TYPES]

    # 3. Read 64 bytes at S again, then send a valid Short Read at 0x00.
    after = read_register(link, scratch, SIXTY_FOUR)
    next_read = read_obmf_ver_response(link)

    # Checks
    for transaction_type, response in zip(RESERVED_MMIO_TYPES, responses):
        what = f"MMIO transaction type {transaction_type:#04x}"
        check.equal(
            "DISC-023",
            (response.status, response.size, response.payload),
            (Status.INVALID, 0, b""),
            what,
        )
    check.equal("DISC-023", after, before, "the 64 bytes at S after the requests")
    check.equal("DISC-023", next_read.status, Status.SUCCESS, "the next valid Short Read")


# TS-WIRE-DISC-023  Truncated Channel 0 Short request  [Mandatory]
# Covers: DISC-024
# Needs: usb-host
def test_truncated_short_requests(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   S is a writable Channel 0 location that takes 64 data bytes, so that "unchanged" can be
    #   checked on storage (`find_writable_address` skips the test when the Device has none).
    scratch = find_writable_address(link, SIXTY_FOUR)

    # Steps
    # 1. Read 64 bytes at S and keep them.
    before = read_register(link, scratch, SIXTY_FOUR)

    # 2. Send a Short Read with Size 6 (no Read Length), then a Short Write with Size 4 (only 2
    #    address bytes). The USB transfer length is Size + 4 in both.
    short_read_response = send_request(link, truncated_short_read())
    short_write_response = send_request(link, truncated_short_write())

    # 3. Read 64 bytes at S again, then send a valid Short Read at 0x00.
    after = read_register(link, scratch, SIXTY_FOUR)
    next_read = read_obmf_ver_response(link)

    # Checks
    # The specification names no status for a truncated request, so the two refusals that fit
    # (request size not supported, invalid) are both accepted, as for TS-WIRE-MSG-017.
    refusals = {Status.REQUEST_SIZE_NOT_SUPPORTED, Status.INVALID}
    check.one_of("DISC-024", short_read_response.status, refusals, "truncated Short Read")
    check.one_of("DISC-024", short_write_response.status, refusals, "truncated Short Write")
    check.equal("DISC-024", after, before, "the 64 bytes at S after the requests")
    check.equal("DISC-024", next_read.status, Status.SUCCESS, "the next valid Short Read")


# TS-WIRE-DISC-044  Channel 0 write without data  [Mandatory]
# Covers: DISC-061
# Needs: usb-host
def test_write_without_data(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Errata 1 issue 1: a write request carries at least one byte of Data.  It gives no status;
    #   0x06 is the answer the program took for a zero read length (Q23).
    #   S is a writable Channel 0 location that takes 64 data bytes, so that "unchanged" can be
    #   checked on storage (`find_writable_address` skips the test when the Device has none).
    scratch = find_writable_address(link, SIXTY_FOUR)

    # Steps
    # 1. Read 64 bytes at S and keep them.
    before = read_register(link, scratch, SIXTY_FOUR)

    # 2. Send a Short Write with Size 6 (header and 4 address bytes, no data) at S.
    refusal = send_request(link, short_write_without_data(scratch))

    # 3. Read 64 bytes at S again, then send a valid Short Read at 0x00.
    after = read_register(link, scratch, SIXTY_FOUR)
    next_read = read_obmf_ver_response(link)

    # Checks
    check.equal(
        "DISC-061", refusal.status, Status.REQUEST_SIZE_NOT_SUPPORTED, "Short Write without data"
    )
    check.equal(
        "DISC-061", (refusal.size, refusal.payload), (2, SHORT_WRITE_HEADER), "Short Write refusal"
    )
    check.equal("DISC-061", after, before, "the 64 bytes at S after the request")
    check.equal("DISC-061", next_read.status, Status.SUCCESS, "the next valid Short Read")


# TS-WIRE-DISC-024  Non-zero reserved MMIO header bits on Channel 0  [Mandatory]
# Covers: DISC-025
# Needs: usb-host
def test_reserved_mmio_header_bits(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   S is a writable Channel 0 location that takes 4 data bytes (`find_writable_address`
    #   skips the test when the Device has none).
    ones = b"\xff" * 4  # data that is noticed if it lands
    scratch = find_writable_address(link, len(ones))
    short_write_of_ones = short_write(scratch, ones)

    # Steps
    # 1. Read 4 bytes at S and keep them.
    before = read_register(link, scratch, 4)

    # 2. Send a Short Write of 4 data bytes (Size 10) at S with MMIO header byte 0 = 0x09
    #    (reserved bit 3 set), then with byte 1 = 0x01.
    bit_in_first_byte = with_mmio_header(short_write_of_ones, first_byte=0x09)
    bit_in_second_byte = with_mmio_header(short_write_of_ones, first_byte=0x01, second_byte=0x01)
    responses = [send_request(link, r) for r in (bit_in_first_byte, bit_in_second_byte)]

    # 3. Read 4 bytes at S, then send a valid Short Read at 0x00.
    after = read_register(link, scratch, 4)
    next_read = read_obmf_ver_response(link)

    # Checks
    check.equal("DISC-025", responses[0].status, Status.INVALID, "reserved bit 3 of byte 0")
    check.equal("DISC-025", responses[1].status, Status.INVALID, "reserved byte 1 = 0x01")
    check.equal("DISC-025", after, before, "the 4 bytes at S after the requests")
    check.equal("DISC-025", next_read.status, Status.SUCCESS, "the next valid Short Read")


# TS-WIRE-DISC-030  Channel 0 out-of-range access  [Recommended]
# Covers: DISC-026
# Needs: usb-host
def test_out_of_range_access(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   The product definition ends Channel 0 below 0xFFFFFFF0.
    above_the_space = 0xFFFFFFF0

    # Steps
    # 1. Send Short Read at 0xFFFFFFF0, Read Length 16.
    read_response = send_request(link, short_read(above_the_space, 16))

    # 2. Send Short Write of 1 data byte at the same address.
    write_response = send_request(link, short_write(above_the_space, b"\x00"))

    # 3. Send a valid Short Read at 0x00.
    next_read = read_obmf_ver_response(link)

    # Checks
    check.equal(
        "DISC-026", read_response.status, ADDRESS_OUT_OF_RANGE, "Short Read above the space"
    )
    check.equal(
        "DISC-026",
        (read_response.size, read_response.payload),
        (2, SHORT_READ_HEADER),
        "Short Read response must contain only its MMIO header",
    )
    check.equal("DISC-026", write_response.status, ADDRESS_OUT_OF_RANGE, "Short Write above it")
    check.equal(
        "DISC-026",
        (write_response.size, write_response.payload),
        (2, SHORT_WRITE_HEADER),
        "Short Write response must contain only its MMIO header",
    )
    check.equal("DISC-026", next_read.status, Status.SUCCESS, "the next valid Short Read")


# TS-WIRE-DISC-033  Unsupported Long transactions on Channel 0  [Mandatory when present]
# Covers: DISC-003
# Needs: usb-host
@pytest.mark.requires("channel0_without_long_transactions")
def test_unsupported_long_transactions(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device does not implement Long transactions on Channel 0 (the gate fixture).
    #   S is a writable Channel 0 location that takes 64 data bytes, so that "unchanged" can be
    #   checked on storage (`find_writable_address` skips the test when the Device has none).
    scratch = find_writable_address(link, SIXTY_FOUR)

    # Steps
    # 1. Read 64 bytes at S and keep them.
    before = read_register(link, scratch, SIXTY_FOUR)

    # 2. Send transaction 2 (Long Read: address 0, Read Length 8), then transaction 3 (Long
    #    Write: address 0, 8 data bytes 0x00).
    long_read_response = send_request(link, long_read_request())
    long_write_response = send_request(link, long_write_request())

    # 3. Read 64 bytes at S again.
    after = read_register(link, scratch, SIXTY_FOUR)

    # Checks
    check.equal(
        "DISC-003",
        (long_read_response.status, long_read_response.size, long_read_response.payload),
        (Status.INVALID, 0, b""),
        "Long Read response",
    )
    check.equal(
        "DISC-003",
        (long_write_response.status, long_write_response.size, long_write_response.payload),
        (Status.INVALID, 0, b""),
        "Long Write response",
    )
    check.equal("DISC-003", after, before, "the 64 bytes at S before and after")


# TS-WIRE-DISC-034  Short transactions without an MMIO channel  [Mandatory when present]
# Covers: DISC-022
# Needs: usb-host
@pytest.mark.requires("no_mmio_channel")
def test_short_transactions_without_an_mmio_channel(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The channel list has no CHANNEL_TYPE 0x01 (the gate fixture).
    #   S is a writable Channel 0 location that takes 64 data bytes.  The Short Write is meant to
    #   succeed, so the old bytes are put back at the end.
    scratch = find_writable_address(link, SIXTY_FOUR)
    data = bytes(SIXTY_FOUR)
    saved = read_register(link, scratch, SIXTY_FOUR)

    # Steps
    try:
        # 1. Send Short Write of 64 data bytes (Size 70) at S.
        write_response = send_request(link, short_write(scratch, data))

        # 2. Send Short Read of 64 bytes at S.
        read_response = send_request(link, short_read(scratch, SIXTY_FOUR))
    finally:
        write_register(link, scratch, saved)

    # Checks
    check.equal("DISC-022", write_response.status, Status.SUCCESS, "Short Write status")
    check.equal("DISC-022", read_response.status, Status.SUCCESS, "Short Read status")
    check.equal("DISC-022", len(read_response.data), SIXTY_FOUR, "length of the read data")
