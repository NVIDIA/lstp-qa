# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, MMIO channel: what is behind the addresses, region by region.

Test spec: TS-WIRE-MMIO-017, 018, 020, 023, 024, 025.

What a window holds is the vendor's: one flat memory, or registers, a write-only command buffer and
read-only storage side by side.  The device config lists the regions (``mmio.regions``, see
``MmioSettings``), and these cases read, compare and probe them.  A "readable region" is a stable
region with access ``r`` or ``rw``; with no regions listed it is the whole window.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import MmioSettings
from utils.obmf.device_requests import device_requests_on_channel
from utils.obmf.messages import HEADER, RESPONSE_BIT, Status
from utils.obmf.mmio import (
    ACCESS_DENIED,
    MMIO_HEADER_SIZE,
    MmioChannel,
    Transaction,
    first_difference,
    long_read,
    read_configuration,
    read_span,
    read_status,
    short_read,
    short_write,
)
from utils.obmf.mmio_edges import edges_of, read_edges_one_byte_at_a_time
from utils.usb.usb import WireInterface

REQUIRES_READ = ("mmio_channel", "mmio_readable_region")
SAMPLE = 64  # bytes read at each end of a region
REQUEST_WAIT_S = 2.0  # how long the Device has to send the request that the trigger asks for


# TS-WIRE-MMIO-017  Short Read and Long Read agree  [Mandatory when present]
# Covers: MMIO-029
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_short_read_and_long_read_agree(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; a readable region is a stable region with access r or rw.
    differences = []

    # Steps
    for region in mmio_config.readable_regions:
        # 1. For each readable region, Short Read and Long Read its first 64 bytes and its last
        #    64 bytes.
        length = min(SAMPLE, region.size)
        for start in (region.address, region.address + region.size - length):
            short = short_read(link, mmio, start, length)
            long = long_read(link, mmio, start, length)
            if short.status != Status.SUCCESS or long.status != Status.SUCCESS:
                differences.append(f"{region.name} at {start:#x}: a read was refused")
            elif short.data != long.data:
                differences.append(
                    f"{region.name} at {start:#x}: {first_difference(long.data, short.data)}"
                )

        # 2. For each readable region, read the whole region in chunks of the most one read can
        #    move, once with Short Read and once with Long Read.
        by_short = read_span(link, mmio, region.address, region.size, Transaction.SHORT_READ)
        by_long = read_span(link, mmio, region.address, region.size, Transaction.LONG_READ)
        if by_short != by_long:
            differences.append(f"{region.name} in chunks: {first_difference(by_long, by_short)}")

    # Checks
    check.equal("MMIO-029", differences, [], "Short Read against Long Read of the same range")


# TS-WIRE-MMIO-018  Any alignment and length  [Mandatory when present]
# Covers: MMIO-030
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_any_alignment_and_length(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; a readable region is a stable region with access r or rw.
    differences = []

    for region in mmio_config.readable_regions:
        # Steps
        # 1. For each readable region, read it in chunks and keep it as the reference.  Read its
        #    first and last 64 bytes one byte at a time with Short Read and compare them with it
        #    (a read of one byte costs a round trip, so the rest of the region is not read so).
        reference = read_span(link, mmio, region.address, region.size)
        one_byte_edges = read_edges_one_byte_at_a_time(link, mmio, region.address, region.size)
        if one_byte_edges != edges_of(reference):
            differences.append(f"{region.name}: one-byte reads differ from the chunked read")

        # 2. Short Read and Long Read lengths 1 to 16 at each start offset 0 to 7 of the region.
        for offset in range(8):
            for length in range(1, 17):
                for read in (short_read, long_read):
                    response = read(link, mmio, region.address + offset, length)
                    expected = reference[offset : offset + length]
                    if response.status != Status.SUCCESS or response.data != expected:
                        differences.append(
                            f"{region.name} {read.__name__} of {length} at +{offset}: "
                            f"Status {response.status:#04x}, "
                            f"{first_difference(response.data, expected)}"
                        )

        # 3. Short Read and Long Read lengths 1, 2, 3 and 7 ending on the last byte of the region.
        for length in (1, 2, 3, 7):
            start = region.address + region.size - length
            for read in (short_read, long_read):
                response = read(link, mmio, start, length)
                expected = reference[-length:]
                if response.status != Status.SUCCESS or response.data != expected:
                    difference = first_difference(response.data, expected)
                    differences.append(
                        f"{region.name} {read.__name__} of {length} at the end: "
                        f"Status {response.status:#04x}, {difference}"
                    )

    # Checks
    check.equal("MMIO-030", differences, [], "reads against the one-byte reads of step 1")


# TS-WIRE-MMIO-020  A read changes nothing  [Mandatory when present]
# Covers: MMIO-032
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_READ)
def test_a_read_changes_nothing(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; a readable region is a stable region with access r or rw.
    #   A region that is volatile by design is not marked stable in the device config.
    differences = []

    for region in mmio_config.readable_regions:
        # Steps
        # 1. Read each readable region in full with Short Read and keep it.
        first = read_span(link, mmio, region.address, region.size)

        # 2. Read each region twice more: with Long Read, and with 1-byte Short Reads (of the
        #    first and last 64 bytes only: a read of one byte costs a round trip).
        by_long = read_span(link, mmio, region.address, region.size, Transaction.LONG_READ)
        edges_by_byte = read_edges_one_byte_at_a_time(link, mmio, region.address, region.size)

        # 3. Read MMIO_STATUS, then read each region once more with Short Read.
        read_status(link, mmio)
        again = read_span(link, mmio, region.address, region.size)

        for what, read in (("Long Read", by_long), ("last", again)):
            if read != first:
                differences.append(f"{region.name}, {what}: {first_difference(read, first)}")
        for what, read, expected in zip(
            ("first 64 bytes", "last 64 bytes"), edges_by_byte, edges_of(first), strict=True
        ):
            if read != expected:
                differences.append(
                    f"{region.name}, 1-byte reads of the {what}: {first_difference(read, expected)}"
                )

    # Checks
    check.equal("MMIO-032", differences, [], "reads of steps 2 and 3 against step 1")


# TS-WIRE-MMIO-023  Window and regions are documented  [Recommended]
# Covers: MMIO-033
# Needs: usb-host, vendor-doc
@pytest.mark.requires("mmio_channel")
def test_window_and_regions_are_documented(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, check: Checks
) -> None:
    # Setup
    #   The vendor documentation of the MMIO channel and the device config are available.  The
    #   comparison with the vendor document is an inspection (the device config is what the
    #   reviewer keeps equal to it); the Device is the witness for the window.

    # Steps
    # 1. List the regions of the vendor documentation with address, size and access.
    #    (The list is mmio.regions of the device config, kept equal to the document.)
    listed = mmio_config.regions

    # 2. Compare the lowest and the highest documented address with MMIO_WINDOW_BASE_ADDRESS and
    #    MMIO_WINDOW_SIZE.  Compare the list with mmio.regions of the device config.
    window = read_configuration(link, mmio)
    outside = [
        region.name
        for region in listed
        if region.address < window.window_base
        or region.address + region.size > window.window_base + window.window_size
    ]

    # Checks
    check.equal("MMIO-033", outside, [], "regions that are not inside B to B + S - 1")
    check.equal(
        "MMIO-033",
        (mmio_config.window_base, mmio_config.window_size),
        (window.window_base, window.window_size),
        "the window of the device config against the window the Device reports",
    )


# TS-WIRE-MMIO-024  Access denied range  [Optional]
# Covers: MMIO-008
# Needs: usb-host, vendor-doc
@pytest.mark.requires("mmio_channel", "mmio_privileged_regions")
def test_access_denied_range(
    link: WireInterface, mmio: MmioChannel, mmio_config: MmioSettings, check: Checks
) -> None:
    # Setup
    #   The vendor documents the privileged MMIO ranges (the regions with ``privileged: true`` in
    #   the device config).  The Host is at its normal privilege level.

    # Steps
    # 1. List the privileged ranges and the privilege rule in the vendor documentation.
    #    (An inspection: the privilege rule is in the document, not on the wire.)
    ranges = mmio_config.privileged_regions

    # 2. Short Read 1 byte at the start of each listed range.
    responses = {region.name: short_read(link, mmio, region.address, 1) for region in ranges}

    # Checks
    for name, response in responses.items():
        check.equal("MMIO-008", response.status, ACCESS_DENIED, f"Status of the read in {name}")
        check.equal(
            "MMIO-008", len(response.payload), MMIO_HEADER_SIZE, f"payload of the read in {name}"
        )


# TS-WIRE-MMIO-025  Device-initiated MMIO request  [Optional]
# Covers: MMIO-012
# Needs: usb-host, vendor-trigger
@pytest.mark.requires("mmio_channel", "mmio_request_trigger", "mmio_readable_region")
def test_device_initiated_mmio_request(
    link: WireInterface,
    mmio: MmioChannel,
    mmio_config: MmioSettings,
    readable_address: int,
    check: Checks,
) -> None:
    # Setup
    #   An MMIO channel is enabled.  The device config names a write (``mmio.trigger``) that
    #   makes the Device send an MMIO request, and a readable region R that step 3 reads: the
    #   test writes nothing but the trigger, so it needs no read/write region.
    trigger_address, trigger_data = mmio_config.trigger

    # Steps
    # 1. Capture Bulk IN.  Cause the vendor trigger.  (A request that arrives before the
    #    response to the trigger write was passed over by the write: it counts.)
    short_write(link, mmio, trigger_address, trigger_data)
    sent = device_requests_on_channel(link, mmio.number, REQUEST_WAIT_S)
    assert sent, f"the Device sent no MMIO request within {REQUEST_WAIT_S} s of the trigger"
    request = sent[0]

    # 2. Answer the captured request with a response (RqResp 1, Status 0x00, the same transaction
    #    type).  A write needs no data; a read is answered with zeros of the length it asked for.
    transaction = request.payload[0] & 0x07
    answer = request.payload[:MMIO_HEADER_SIZE]
    if transaction in (Transaction.SHORT_READ, Transaction.LONG_READ):
        length = int.from_bytes(request.payload[-2:], "little")
        answer += bytes(length)
    link.send_message(HEADER.pack(mmio.number, RESPONSE_BIT | Status.SUCCESS, len(answer)) + answer)

    # 3. Send a Short Read at R (a readable address) from the Host.
    still_answers = short_read(link, mmio, readable_address, 1)

    # Checks
    check.equal("MMIO-012", request.rq_resp, 0, "RqResp of the captured request")
    check.equal("MMIO-012", request.status, Status.SUCCESS, "Status of the captured request")
    check.equal("MMIO-012", request.channel, mmio.number, "channel number of the captured request")
    check.true(
        "MMIO-012",
        transaction in tuple(Transaction),
        "the captured request has a valid transaction",
    )
    check.equal(
        "MMIO-012",
        request.size,
        len(request.payload),
        "Size of the captured request against its payload",
    )
    check.equal("MMIO-012", still_answers.status, Status.SUCCESS, "Status of the Short Read after")
