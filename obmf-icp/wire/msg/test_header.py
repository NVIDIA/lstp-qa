# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: the message header, and what a Device does with a malformed message.

Test spec: TS-WIRE-MSG-001, 002, 003, 007, 009.

Reading guide: a response is a `Message` (`.raw` is every byte, `.status`, `.size`, `.data`).
A request is plain `bytes`, built by `short_read`, `short_write` or a function of `defects.py`.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.battery import send_valid_requests
from utils.obmf.channel0 import (
    OBMF_VER,
    OBMF_VERSION_1_0,
    enable_channel,
    read_channel_list,
    read_obmf_version,
    write_default_configuration,
)
from utils.obmf.defects import (
    empty_request,
    oversized_request,
    reserved_mmio_request,
    unlisted_channel_number,
    with_size,
    with_status_bits,
)
from utils.obmf.messages import Status, send_request, short_read, short_write
from utils.obmf.registers import apply_configuration as apply_channel_configuration
from utils.obmf.registers import (
    acknowledge_channel_resets,
    channel_name_address,
    channel_name_preserved,
    read_channel_limits,
    read_channel_name,
    reset_device,
    snapshot_registers,
)
from utils.obmf.reserved import reserved_register_bits_set, reserved_response_bits_set
from utils.params import SILENCE_WINDOW_S
from utils.usb.usb import WireInterface

# Channel 0, Short Read of 2 bytes at address 0x00, with Size 8 (2 MMIO header + 4 address + 2
# length), written byte by byte so that the header layout is visible in the test.
RAW_SHORT_READ_OF_OBMF_VER = bytes.fromhex(
    "00 00 08 00"  # header: channel 0, RqResp 0 and Status 0, Size 8 (low byte first)
    "00 00"  # MMIO header: Short Read
    "00 00 00 00"  # address 0x00
    "02 00"  # length 2
)


# TS-WIRE-MSG-001  Header layout and byte order  [Mandatory]
# Covers: MSG-001, 002
# Needs: usb-host
def test_header_layout_and_byte_order(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Channel 0 answers requests. No other request is outstanding.

    # Steps
    # 1. Send the raw bytes of a 2-byte Short Read at address 0x00 on Channel 0, with Size 8.
    #    Read the response and save every byte.
    two_byte_read = send_request(link, RAW_SHORT_READ_OF_OBMF_VER)

    # 2. Send a 64-byte Short Read at address 0x00. Save the response.
    sixty_four_byte_read = send_request(link, short_read(0x00, 64))

    # Checks
    # A response is 4 header bytes, then 2 MMIO header bytes, then the data.
    check.equal("MSG-001", two_byte_read.raw[0], 0x00, "byte 0 (channel)")
    check.equal("MSG-001", two_byte_read.raw[1], 0x80, "byte 1 (RqResp 1, Status 0)")
    check.equal("MSG-001", two_byte_read.size, len(two_byte_read.raw) - 4, "Size = length - 4")
    check.equal("MSG-001", two_byte_read.raw[-2:], b"\x00\x01", "the data, OBMF_VER low byte first")

    # Size counts the 2-byte MMIO header, so a 64-byte read has Size 66 = 0x42 0x00.
    check.equal("MSG-002", len(sixty_four_byte_read.data), 64, "data length")
    check.equal("MSG-002", sixty_four_byte_read.raw[2:4], b"\x42\x00", "bytes 3:2 (66, low first)")


# TS-WIRE-MSG-002  Size field must match the transfer  [Mandatory]
# Covers: MSG-003
# Needs: usb-host
def test_size_field_must_match_the_transfer(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   CHANNEL_NAME of one channel is read-write.
    channel = read_channel_list(link)[0]
    name_address = channel_name_address(channel)
    reference = b"\x11" * 8
    different = b"\x22" * 8  # other data, so that a write that took effect is noticed
    consistent_write = short_write(name_address, reference)
    mismatched_writes = [
        with_size(short_write(name_address, different), len(different) + 6 + 2),  # Size too big
        with_size(short_write(name_address, different), len(different) + 6 - 2),  # Size too small
    ]

    with channel_name_preserved(link, channel):
        # Steps
        # 1. Write 0x11 x 8 to CHANNEL_NAME with a consistent Short Write. Read CHANNEL_NAME and
        #    save it as the reference.
        send_request(link, consistent_write)
        name_before = read_channel_name(link, channel)[:8]

        # 2. Send a Short Write of 0x22 x 8 with Size 16 and the transfer length unchanged.
        #    Read Bulk IN for {SILENCE_WINDOW}.
        # 3. Repeat step 2 with Size 12.
        answers = []
        for request in mismatched_writes:
            link.send_message(request)
            answers.append(link.bulk_in_messages(SILENCE_WINDOW_S))

        # 4. Read CHANNEL_NAME. Short Read OBMF_VER.
        name_after = read_channel_name(link, channel)[:8]
        version = send_request(link, short_read(OBMF_VER, 2))

    # Checks
    check.equal("MSG-003", answers, [[], []], "Bulk IN after the two mismatched messages")
    check.equal("MSG-003", name_before, reference, "the reference")
    check.equal("MSG-003", name_after, reference, "CHANNEL_NAME after the mismatched messages")
    check.equal("MSG-003", version.status, Status.SUCCESS, "OBMF_VER read: Status")
    check.equal("MSG-003", int.from_bytes(version.data, "little"), OBMF_VERSION_1_0, "OBMF_VER")


# TS-WIRE-MSG-003  Response header echoes the request  [Mandatory]
# Covers: MSG-004
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_response_header_echoes_the_request(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    channels = read_channel_list(link)
    channel = channels[0]
    limits = read_channel_limits(link, channel)

    # Steps
    # 1. Send a valid Short Read on Channel 0.
    # 2. Send a request to a channel number that Channel 0 does not list.
    # 3. Send a Channel 0 request with MMIO transaction type 7.
    # 4. Send a request to an enabled channel with a Size of MAX_REQUEST_PAYLOAD_SIZE + 1.
    requests = {
        "valid read": short_read(OBMF_VER, 2),
        "unlisted channel": short_read(OBMF_VER, 2, channel=unlisted_channel_number(channels)),
        "reserved MMIO type": reserved_mmio_request(),
        "oversized request": oversized_request(channel, limits),
    }
    responses = {name: send_request(link, request) for name, request in requests.items()}

    # Checks
    for name, request in requests.items():
        check.equal("MSG-004", responses[name].raw[0], request[0], f"{name}: channel number")
        check.equal("MSG-004", responses[name].rq_resp, 1, f"{name}: RqResp")


# TS-WIRE-MSG-007  Marked and empty requests  [Mandatory]
# Covers: MSG-023, 024
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_marked_and_empty_requests(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    channel = read_channel_list(link)[0]
    clean_read = short_read(OBMF_VER, 2)

    # Steps
    # 1. Send a Short Read of OBMF_VER with byte 1 equal to 0x01, then with 0x7F. After each,
    #    send a clean Short Read of OBMF_VER.
    marked, clean_after_marked = [], []
    for status_bits in (0x01, 0x7F):
        marked.append(send_request(link, with_status_bits(clean_read, status_bits)))
        clean_after_marked.append(send_request(link, clean_read))

    # 2. Read the registers of Channel 0 and of one enabled channel.
    acknowledge_channel_resets(link, [channel])
    registers_before = snapshot_registers(link, [channel])

    # 3. Send the 4-byte message 00 00 00 00 on Channel 0, then 01 00 00 00 on an enabled channel.
    empty = [
        send_request(link, empty_request(0)),
        send_request(link, empty_request(channel.number)),
    ]

    # 4. Read the same registers again. Short Read OBMF_VER.
    registers_after = snapshot_registers(link, [channel])
    version = read_obmf_version(link)

    # Checks
    for response in marked:
        check.equal("MSG-023", response.status, Status.INVALID, "marked request: Status")
    for response in clean_after_marked:
        check.equal("MSG-023", response.status, Status.SUCCESS, "clean read after it: Status")
        check.equal(
            "MSG-023", int.from_bytes(response.data, "little"), OBMF_VERSION_1_0, "OBMF_VER"
        )

    for response in empty:
        check.equal("MSG-024", response.status, Status.REQUEST_SIZE_NOT_SUPPORTED, "empty request")
    check.equal("MSG-024", registers_after, registers_before, "registers before and after")
    check.equal("MSG-024", version, OBMF_VERSION_1_0, "OBMF_VER read after the empty requests")


# TS-WIRE-MSG-009  Reserved fields and bits are zero  [Mandatory]
# Covers: MSG-011, 021
# Needs: usb-host
def test_reserved_fields_and_bits_are_zero(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   The Device has just been reset.
    reset_device(link)
    channels = read_channel_list(link)

    # Steps
    # 1. Send a Short Read and a Short Write on Channel 0, a GPIO Get Values for one input pin
    #    and a Serial transmit of 3 characters. Save the responses.
    write_default_configuration(link)  # the GPIO and Serial requests need enabled channels
    responses = send_valid_requests(link)

    # 2. Read CONFIG_STATUS and, for each channel, CHANNEL_CONTROL and the reserved bits of
    #    CHANNEL_SPECIFIC_STATUS and CHANNEL_SPECIFIC_CONTROL.
    reserved_bits_set = {"enabled and applied": reserved_register_bits_set(link)}

    # 3. Repeat step 2 after each channel is enabled, and again after each channel is applied.
    #    (Start from a reset, so that the two states are seen apart.)
    reset_device(link)
    for channel in channels:
        enable_channel(link, channel)
    reserved_bits_set["enabled"] = reserved_register_bits_set(link)
    for channel in channels:
        apply_channel_configuration(link, channel)
    reserved_bits_set["applied"] = reserved_register_bits_set(link)

    # Checks
    check.equal("MSG-011", reserved_response_bits_set(responses), [], "reserved bits set")
    for state, bits in reserved_bits_set.items():
        check.equal("MSG-021", bits, [], f"reserved register bits set, {state}")
    # The GPIO data nibble is 0 or 1; `reserved_response_bits_set` reports it when it is not.
