# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: how messages are cut into packets and ended on the bulk pipes.

Test spec: TS-WIRE-USB-003, 004, 005, 006, 016, 019.

A message ends with a short packet, or with a zero-length packet (ZLP) when its length is an
exact multiple of wMaxPacketSize. Message sizes below are written the way the spec writes them:
`mps` is wMaxPacketSize of the endpoint carrying that message at the current speed.

The cases that need equipment are in ``manual/usb/test_packet_size.py``: TS-WIRE-USB-004 is
TS-WIRE-USB-019 at every USB speed the Device claims, which needs a port that limits the speed.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    OBMF_VER,
    OBMF_VERSION_1_0,
    find_writable_region,
    largest_requests,
    read_obmf_version,
    read_register,
)
from utils.obmf.messages import (
    HEADER,
    SHORT_READ_RESPONSE_OVERHEAD,
    SHORT_WRITE_OVERHEAD,
    Status,
    byte_pattern,
    parse_message,
    read_in_single_packets,
    send_request,
    short_read,
    short_write,
)
from utils.obmf.transfer_sizes import observe_response_endings
from utils.usb.usb import WireInterface


# TS-WIRE-USB-003  Zero-length packet ends an exact-multiple request  [Mandatory]
# Covers: USB-014, 029
# Needs: usb-host
def test_zero_length_packet_ends_an_exact_multiple_request(
    link: WireInterface, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   The Device accepts the sizes used: wMaxWrTransferSize is at least mps for step 1 and at
    #   least 2 x mps for step 4 (USB-011 requires only 74, so a Device may advertise less).
    #   Pick a writable Channel 0 location that takes the data length used.
    mps = link.max_out_packet_size
    largest_write = link.functional().w_max_wr_transfer_size
    # At full speed an 8-byte packet cannot hold the 10-byte header and one data byte
    # (Errata 1 Issue 1). Use the first exact multiple that can hold a Short Write.
    first_size = mps if mps > SHORT_WRITE_OVERHEAD else 2 * mps
    if largest_write < first_size:
        pytest.skip("no exact-multiple Short Write fits wMaxWrTransferSize")
    two_packets_fit = largest_write >= 2 * mps
    first_data = b"\xa5" * (first_size - SHORT_WRITE_OVERHEAD)
    two_packets = byte_pattern(2 * mps - SHORT_WRITE_OVERHEAD)  # whole message: 2 x mps bytes
    address = find_writable_region(
        link, size=len(two_packets) if two_packets_fit else len(first_data)
    )

    # Steps
    # 1. Send the first exact multiple without a zero-length packet.
    link.send_message(short_write(address, first_data), zlp=False)

    # 2. Read Bulk IN for 100 ms. Then send the zero-length packet and read Bulk IN for 100 ms.
    before_zlp = link.bulk_in_messages()
    link.send_zlp()
    after_zlp = link.bulk_in_messages()
    # A message too short for a header has no Status and is left out of the list, so the check
    # below fails on it instead of the test stopping here.
    statuses_after_zlp = [
        parse_message(message.data).status
        for message in after_zlp
        if len(message.data) >= HEADER.size
    ]

    # 3. Send a Short Read of OBMF_VER.
    obmf_ver = read_obmf_version(link)

    # 4. Repeat steps 1 to 2 with a message 2 x wMaxPacketSize bytes long, sending the
    #    zero-length packet at once. Short Read the location.  (Left out when the Device
    #    advertises a wMaxWrTransferSize below 2 x wMaxPacketSize.)
    if two_packets_fit:
        link.send_message(short_write(address, two_packets))  # the default sends the ZLP
        response = parse_message(link.read_message().data)
        nothing_more = link.bulk_in_messages()
        read_back = read_register(link, address, len(two_packets))

    # Checks
    check.equal("USB-029", before_zlp, [], "Bulk IN messages before the zero-length packet")
    check.equal("USB-029", len(after_zlp), 1, "Bulk IN messages after the zero-length packet")
    check.equal(
        "USB-029",
        statuses_after_zlp,
        [Status.SUCCESS] * len(after_zlp),
        "Status of each message after the zero-length packet",
    )
    check.equal("USB-029", obmf_ver, OBMF_VERSION_1_0, "OBMF_VER read after the write")
    if two_packets_fit:
        check.equal("USB-014", response.status, Status.SUCCESS, "Status of the 2 x mps write")
        check.equal("USB-014", nothing_more, [], "a second response to the 2 x mps write")
        check.equal("USB-014", read_back, two_packets, "data read back equals data written")


# TS-WIRE-USB-005  Messages longer than one packet  [Mandatory]
# Covers: USB-016
# Needs: usb-host
# Gate: wMaxWrTransferSize or wMaxRdTransferSize exceeds wMaxPacketSize.
@pytest.mark.requires("messages_longer_than_a_packet")
def test_messages_longer_than_one_packet(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   Pick a writable Channel 0 location that takes the data length used.
    functional = link.functional()
    # The sizes of the spec (mps + 7 and 2 x mps + 1), cut to what the Device advertises.
    read_size = min(link.max_packet_size + 7, functional.w_max_rd_transfer_size)
    write_size = min(2 * link.max_out_packet_size + 1, functional.w_max_wr_transfer_size)
    read_length = read_size - SHORT_READ_RESPONSE_OVERHEAD
    written = byte_pattern(write_size - SHORT_WRITE_OVERHEAD)
    address = find_writable_region(link, size=max(read_length, len(written)))

    # Steps
    # 1. Send a Short Read whose response is wMaxPacketSize + 7 bytes long. Read the same bytes
    #    again in separate Short Reads that each fit one packet.
    long_read = send_request(link, short_read(address, read_length))
    short_reads = read_in_single_packets(link, address, read_length)

    # 2. Send a Short Write whose request is 2 x wMaxPacketSize + 1 bytes long. Read the
    #    location back.
    long_write = send_request(link, short_write(address, written))
    read_back = read_register(link, address, len(written))

    # Checks
    check.equal("USB-016", long_read.status, Status.SUCCESS, "Status of the long read")
    check.equal("USB-016", long_write.status, Status.SUCCESS, "Status of the long write")
    check.equal("USB-016", long_read.data, short_reads, "long read equals the single-packet reads")
    check.equal("USB-016", read_back, written, "read-back equals the data written")


# TS-WIRE-USB-006  Response size limit  [Mandatory]
# Covers: USB-038
# Needs: usb-host
def test_response_size_limit(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   The limit tested is the one the Device advertises, not 64 kB.
    limit = link.functional().w_max_rd_transfer_size

    # Steps
    # 1. Send a Short Read of Channel 0 with Read Length wMaxRdTransferSize - 3, so the response
    #    cannot fit with the MMIO header.
    oversized = link.exchange(short_read(OBMF_VER, limit - 3))

    # 2. Send the largest request that each enabled channel type accepts.
    others = [link.exchange(request) for request in largest_requests(link)]

    # Checks
    answers = [reply for reply in (oversized, *others) if reply is not None]
    for reply in answers:
        check.at_most("USB-038", len(reply.data), limit, "length of a Bulk IN message")
    if oversized is not None:
        # The spec fixes the length bound only; it says 0x06 ("request size not supported",
        # Table 4) is expected, not what an over-long read has to return, so any error passes.
        check.true(
            "USB-038",
            parse_message(oversized.data).status != Status.SUCCESS,
            "the oversized read, if answered, is refused (Status 0x06 expected, Table 4)",
        )


# TS-WIRE-USB-016  Bulk IN is idle when nothing is pending  [Recommended]
# Covers: USB-018
# Needs: usb-host, usb-capture
# The link only sees that nothing arrives; the NAKs themselves are in `usb_capture`.
def test_bulk_in_is_idle_when_nothing_is_pending(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.

    # Steps
    # 1. With no request outstanding, read Bulk IN for 100 ms.
    idle_before = link.bulk_in_messages()

    # 2. Send a Short Read of OBMF_VER and read the response. Read Bulk IN for 100 ms again.
    read_obmf_version(link)
    idle_after = link.bulk_in_messages()

    # Checks
    check.equal("USB-018", idle_before, [], "Bulk IN before any request")
    check.equal("USB-018", idle_after, [], "Bulk IN after the response")


# TS-WIRE-USB-019  Bulk IN message termination at the current speed  [Mandatory]
# Covers: USB-015, 028
# Needs: usb-host
def test_bulk_in_message_termination_at_the_current_speed(
    link: WireInterface, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent before the steps.
    #   Responses longer than wMaxRdTransferSize are not asked for: the Device may refuse
    #   them, and refusing is what TS-WIRE-USB-006 checks.

    # Steps
    # 1. Send Short Reads whose response is N x wMaxPacketSize - 1, N x wMaxPacketSize and
    #    N x wMaxPacketSize + 1 bytes long, for N = 1 and N = 2.
    # 2. Read Bulk IN one packet at a time. After each response read Bulk IN for 100 ms more.
    #    (`observe_response_endings` does both steps.)
    endings = observe_response_endings(link)
    if not endings:
        # wMaxRdTransferSize may be as small as 70, below one packet at this speed.  That leaves
        # nothing to test; it is not a violation of USB-015.
        pytest.skip("wMaxRdTransferSize is below wMaxPacketSize - 1: nothing to test")

    # Checks
    for ending in endings:
        where = f"response of {ending.response_size} bytes"
        if ending.is_exact_multiple:
            check.equal(
                "USB-015",
                (len(ending.message.data), ending.message.ended_by_zlp, ending.zlps),
                (ending.response_size, True, 1),
                f"{where}: length, ended by a ZLP, number of ZLPs",
            )
        else:
            check.equal("USB-028", ending.after, [], f"{where}: Bulk IN in the next 100 ms")
