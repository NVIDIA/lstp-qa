# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, stress: every transfer length around a multiple of the USB packet size.

Test spec: TS-WIRE-STRS-003, 004.

OBMF-ICP over USB ends a message with a short packet, and with a zero-length packet when the
message is an exact multiple of wMaxPacketSize (USB class specification 1.0.0 section 6).  The
lengths N x wMaxPacketSize - 1, N x wMaxPacketSize and N x wMaxPacketSize + 1 are where a Device
that gets this wrong shows it, so both directions are swept up to the size the Device advertises.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import find_readable_address, find_writable_region, read_register
from utils.obmf.i2c_memory import pattern_of
from utils.obmf.messages import (
    SHORT_WRITE_OVERHEAD,
    parse_message,
    read_in_single_packets,
    send_request,
    short_read,
    short_write,
)
from utils.obmf.traffic import (
    packet_boundary_lengths,
    packets_of_response,
    short_read_with_response_length,
)
from utils.params import ROUND_COUNT, SILENCE_WINDOW_S
from utils.usb.usb import WireInterface

WRITE_ACK = b"\x01\x00"  # payload of a Short Write response
RESPONSE_OVERHEAD = 6  # 4-byte header and 2-byte MMIO header in front of the data
OBMF_VER_ADDRESS = 0x00
VERSION_1_0 = b"\x00\x01"


# TS-WIRE-STRS-003  Packet-boundary sweep, host to device  [Mandatory]
# Covers: STRS-007
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
def test_packet_boundary_sweep_host_to_device(link: WireInterface, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. A writable
    #   test location can hold the largest write.
    packet = link.max_out_packet_size
    lengths = packet_boundary_lengths(packet, link.functional().w_max_wr_transfer_size)
    # A full-speed 8-byte packet is smaller than a Short Write with Data (Errata 1 Issue 1).
    lengths = [length for length in lengths if length > SHORT_WRITE_OVERHEAD]
    if not lengths:
        pytest.skip("no Bulk OUT packet boundary fits wMaxWrTransferSize")
    location = find_writable_region(link, max(lengths) - SHORT_WRITE_OVERHEAD)
    outcomes: list[tuple[int, int, bytes]] = []
    not_stored: list[int] = []
    stray_messages = 0

    # Steps
    # 1. For N = 1 up to the largest N with a length of at most wMaxWrTransferSize, send
    #    Channel 0 Short Writes whose whole USB transfer, with the 4-byte header, has each of
    #    the three lengths. Follow a multiple of wMaxPacketSize with a zero-length packet.
    # 2. Repeat step 1 for ROUND_COUNT rounds. Read back the data where the target keeps it.
    #    Read Bulk IN for the silence window after each round.
    for round_number in range(ROUND_COUNT):
        for index, length in enumerate(lengths):
            # A dropped write must not read back the previous transfer's identical prefix.
            seed = round_number * len(lengths) + index
            data = pattern_of(length - SHORT_WRITE_OVERHEAD, seed=seed)
            request = short_write(location, data)
            response = send_request(link, request)  # the zero-length packet is sent as needed
            outcomes.append((length, response.status, bytes(response.payload)))
            if read_register(link, location, len(data)) != data:
                not_stored.append(length)
        stray_messages += len(link.bulk_in_messages(SILENCE_WINDOW_S))

    # Checks
    expected = [(length, 0x00, WRITE_ACK) for length in lengths] * ROUND_COUNT
    check.equal("STRS-007", outcomes, expected, "(length, status, payload) of each response")
    check.equal("STRS-007", not_stored, [], "lengths whose data did not read back as written")
    check.equal("STRS-007", stray_messages, 0, "messages on Bulk IN after the rounds")


# TS-WIRE-STRS-004  Packet-boundary sweep, device to host  [Mandatory]
# Covers: STRS-009
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
def test_packet_boundary_sweep_device_to_host(link: WireInterface, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    packet = link.max_packet_size
    lengths = packet_boundary_lengths(packet, link.functional().w_max_rd_transfer_size)
    if not lengths:
        pytest.skip("no Bulk IN packet boundary fits wMaxRdTransferSize")
    address = find_readable_address(link, max(lengths) - RESPONSE_OVERHEAD)
    different_data: list[int] = []
    wrong_ending: list[int] = []
    merged: list[int] = []

    # Steps
    # 1. For N = 1 up to the largest N with a length of at most wMaxRdTransferSize, send
    #    Channel 0 Short Reads sized so that the whole response transfer, with the 4-byte
    #    header and the 2-byte MMIO header, has each of the three lengths.
    # 2. Read each response packet by packet. After each, send a Short Read of 2 bytes. Repeat
    #    for ROUND_COUNT rounds.
    for _ in range(ROUND_COUNT):
        for length in lengths:
            packets = packets_of_response(link, short_read_with_response_length(address, length))
            data = parse_message(b"".join(packets)).data
            if data != read_in_single_packets(link, address, length - RESPONSE_OVERHEAD):
                different_data.append(length)
            ends_with_zlp = packets[-1] == b""
            if ends_with_zlp != (length % packet == 0):
                wrong_ending.append(length)
            following = send_request(link, short_read(OBMF_VER_ADDRESS, 2))
            if (following.status, bytes(following.data)) != (0x00, VERSION_1_0):
                merged.append(length)

    # Checks
    check.equal("STRS-009", different_data, [], "lengths whose data differs from a piecewise read")
    check.equal(
        "STRS-009",
        wrong_ending,
        [],
        "lengths where the zero-length packet is missing, or present when it should not be",
    )
    check.equal("STRS-009", merged, [], "lengths after which the next read returned wrong data")
