# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: the channel list that Channel 0 reports, and the header of each channel.

Test spec: TS-WIRE-DISC-011, 012, 015, 019, 025, 028, 031, 038, 039, 040, 041, 042.

Reading guide: `ChannelHeader` (`utils/obmf/discovery.py`) is one channel header as the Device
reports it: `.entry` is its position in the CHANNEL_OFFSET table (from 1), `.number` the number
in its header. DISC-019 compares the list with `capabilities:` of the device config (the product
definition), the superset of every layout the product supports; without that key, with `channels:`.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import ROLES, DeviceConfig, channels_outside
from utils.obmf.channel0 import ChannelType, enable_channel, read_register
from utils.obmf.discovery import (
    DEFINED_ROLES,
    blocks_of,
    channel_span,
    channel_type_is_defined,
    expected_config_size,
    listed_channel,
    nul_padded_utf8_problem,
    offset_table_end,
    read_channel_count,
    read_channel_header,
    read_channel_headers,
    read_offset_table,
    short_reads,
)
from utils.obmf.messages import Status, frame, send_request
from utils.usb.usb import WireInterface

UNKNOWN_CHANNEL = Status.UNKNOWN_CHANNEL


def headers_of_type(link: WireInterface, channel_type: ChannelType):
    return [h for h in read_channel_headers(link) if h.type == channel_type]


# TS-WIRE-DISC-011  Channel list and offset table  [Mandatory]
# Covers: DISC-007, 008, 033, 034
# Needs: usb-host
def test_channel_list_and_offset_table(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Read NUM_OF_CHANNELS as N. Read the CHANNEL_OFFSET entries up to the lowest channel base.
    count = read_channel_count(link)
    entries = read_offset_table(link, count)
    headers = [read_channel_header(link, n, base) for n, base in enumerate(entries, 1) if base]

    # 2. For each of the N entries read CONFIG_SIZE and form the span [base, base + 0x24 +
    #    CONFIG_SIZE). (`channel_span` does this from the header.)
    spans = sorted((channel_span(header) for header in headers), key=lambda span: span.start)

    # 3. Read 0x24 + CONFIG_SIZE bytes from each base, in Short Reads of at most 64 bytes.
    reads = {h.number: short_reads(link, h.base, len(channel_span(h))) for h in headers}

    # Checks
    zero_entries = [n for n, base in enumerate(entries, 1) if base == 0]
    check.equal("DISC-007", zero_entries, [], "table entries 1 to N that are 0")
    check.equal("DISC-007", len(headers), count, "channel headers walked from the table")

    overlapping = [(a, b) for a, b in zip(spans, spans[1:]) if a.stop > b.start]
    check.equal("DISC-008", overlapping, [], "pairs of channel spaces that overlap")
    if spans:  # a Device that lists no channel has no space to place
        lowest_base = spans[0].start
        table_end = offset_table_end(link)
        check.at_least("DISC-008", lowest_base, table_end, "start of the lowest space")
        unused = read_register(link, table_end, lowest_base - table_end)
        check.equal(
            "DISC-033", unused.strip(b"\0"), b"", "bytes between the table and the first space"
        )

    for header in headers:
        responses = reads[header.number]
        expected = [(Status.SUCCESS, size) for size in blocks_of(len(channel_span(header)))]
        got = [(response.status, len(response.data)) for response in responses]
        check.equal("DISC-034", got, expected, f"reads of the space of channel {header.number}")


# TS-WIRE-DISC-012  Channel header values  [Mandatory]
# Covers: DISC-009, 010, 035, 011, 012
# Needs: usb-host
def test_channel_header_values(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Walk the channel list. For entry N read CHANNEL_TYPE, CHANNEL_NUMBER, CHANNEL_NAME and
    #    DEVICE_ROLE.
    headers = read_channel_headers(link)

    # Checks
    for header in headers:
        who = f"channel in table entry {header.entry}"
        check.true(
            "DISC-009",
            channel_type_is_defined(header.type),
            f"CHANNEL_TYPE {header.type:#04x} of {who}",
        )
        check.equal("DISC-010", header.number, header.entry, f"CHANNEL_NUMBER of {who}")
        check.equal("DISC-011", nul_padded_utf8_problem(header.name), "", f"CHANNEL_NAME of {who}")
        check.one_of("DISC-012", header.role, DEFINED_ROLES, f"DEVICE_ROLE of {who}")

    numbers = [header.number for header in headers]
    listed_twice = sorted({number for number in numbers if numbers.count(number) > 1})
    check.equal("DISC-035", listed_twice, [], "CHANNEL_NUMBER values that appear twice")


# TS-WIRE-DISC-015  Config size and configuration data readable  [Mandatory]
# Covers: DISC-015
# Needs: usb-host
def test_config_size_and_configuration_data(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. For each listed channel read CONFIG_SIZE.
    headers = read_channel_headers(link)

    # 2. Read CONFIG_SIZE bytes of CONFIGURATION_DATA, in reads of at most 64 bytes.
    reads = {
        h.number: short_reads(link, h.base + h.configuration_data, h.config_size) for h in headers
    }

    # Checks
    for header in headers:
        who = f"channel {header.number} (type {header.type:#04x})"
        expected = expected_config_size(link, header)
        if expected is not None:  # a type outside the hub profile has no value to compare with
            check.equal("DISC-015", header.config_size, expected, f"CONFIG_SIZE of {who}")
        statuses = [response.status for response in reads[header.number]]
        check.equal("DISC-015", set(statuses) - {Status.SUCCESS}, set(), f"read statuses of {who}")


# TS-WIRE-DISC-019  Supported layouts  [Mandatory]
# Covers: DISC-019
# Needs: usb-host
def test_supported_layouts(link: WireInterface, device: DeviceConfig, check: Checks) -> None:
    # Setup
    #   The device config lists the capabilities of the product: a superset of every layout
    #   that the product supports.

    # Steps
    # 1. Read NUM_OF_CHANNELS.
    count = read_channel_count(link)

    # 2. Walk the channel list and read CHANNEL_TYPE, CHANNEL_NAME and DEVICE_ROLE of each channel.
    listed = [listed_channel(header) for header in read_channel_headers(link)]

    # Checks
    # A capability covers one channel, so a layout cannot list more channels than the product has.
    check.true(
        "DISC-019",
        count <= len(device.capabilities),
        f"NUM_OF_CHANNELS is {count}, the product has {len(device.capabilities)} capabilities",
    )
    outside = [
        f"{c.name} (type {c.type}, role {c.role})"
        for c in channels_outside(device.capabilities, listed)
    ]
    check.equal("DISC-019", outside, [], "listed channels that no capability covers")


# TS-WIRE-DISC-025  Listed channel number is routable  [Mandatory]
# Covers: DISC-037
# Needs: usb-host
def test_listed_channel_number_is_routable(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Enable each listed channel.
    headers = read_channel_headers(link)
    for header in headers:
        enable_channel(link, header)

    # 2. Send each channel one request with a single payload byte 0x00. Save the status.
    statuses = {h.number: send_request(link, frame(h.number, b"\x00")).status for h in headers}

    # Checks
    # Any status but "unknown channel" passes: the byte may well be a bad request for the channel.
    for number, status in statuses.items():
        check.true(
            "DISC-037", status != UNKNOWN_CHANNEL, f"status {status:#04x} of channel {number}"
        )


# TS-WIRE-DISC-028  Consumer role declared for device-consumed channels  [Mandatory]
# Covers: DISC-040
# Needs: usb-host
@pytest.mark.requires("consumer_channel")
def test_consumer_role_declared(link: WireInterface, device: DeviceConfig, check: Checks) -> None:
    # Setup
    #   The device config marks the channels the Device consumes (role: consumer).
    headers = {header.text_name: header for header in read_channel_headers(link)}

    # Steps
    # 1. Read DEVICE_ROLE of every channel that is marked as consumed.
    # Checks
    for expected in device.consumed_channels():
        header = headers.get(expected.name)
        check.true("DISC-040", header is not None, f"channel {expected.name!r} is listed")
        if header is not None:
            # Consumer (1) is what the spec asks for; Symmetric (2) also tells the Host.
            check.one_of(
                "DISC-040", header.role, (ROLES["consumer"], ROLES["symmetric"]), expected.name
            )


# TS-WIRE-DISC-031  Channel number is never 0  [Recommended]
# Covers: DISC-036
# Needs: usb-host
def test_channel_number_is_never_zero(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Read CHANNEL_NUMBER of every listed channel.
    numbers = [header.number for header in read_channel_headers(link)]

    # Checks
    check.equal("DISC-036", 0 in numbers, False, f"Channel 0 listed in the channel list {numbers}")


# TS-WIRE-DISC-038  CONFIG_SIZE of MMIO channel  [Mandatory when present]
# Covers: DISC-046
# Needs: usb-host
@pytest.mark.requires("mmio_channel")
def test_config_size_of_mmio_channel(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The channel list has a channel of CHANNEL_TYPE 0x01 (the gate fixture).

    # Steps
    # 1. Read CONFIG_SIZE of each CHANNEL_TYPE 0x01 channel.
    sizes = {h.number: h.config_size for h in headers_of_type(link, ChannelType.MMIO)}

    # Checks
    # MAX_MMIO_READ_SIZE 2 + MAX_MMIO_WRITE_SIZE 2 + window base 4 + window size 4 = 12.
    for number, size in sizes.items():
        check.equal("DISC-046", size, 12, f"CONFIG_SIZE of MMIO channel {number}")


# TS-WIRE-DISC-039  CONFIG_SIZE of GPIO channel  [Mandatory when present]
# Covers: DISC-047
# Needs: usb-host
@pytest.mark.requires("gpio_channel")
def test_config_size_of_gpio_channel(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The channel list has a channel of CHANNEL_TYPE 0x02 (the gate fixture).

    # Steps
    # 1. Read GPIO_COUNT and CONFIG_SIZE of each CHANNEL_TYPE 0x02 channel.
    channels = headers_of_type(link, ChannelType.GPIO)
    expected = {h.number: expected_config_size(link, h) for h in channels}  # 2 + 50 * GPIO_COUNT

    # Checks
    for header in channels:
        check.equal(
            "DISC-047",
            header.config_size,
            expected[header.number],
            f"CONFIG_SIZE of GPIO channel {header.number}",
        )


# TS-WIRE-DISC-040  CONFIG_SIZE of Serial channel  [Mandatory when present]
# Covers: DISC-048
# Needs: usb-host
@pytest.mark.requires("serial_channel")
def test_config_size_of_serial_channel(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The channel list has a channel of CHANNEL_TYPE 0x03 (the gate fixture).

    # Steps
    # 1. Read CONFIG_SIZE of each CHANNEL_TYPE 0x03 channel.
    sizes = {h.number: h.config_size for h in headers_of_type(link, ChannelType.SERIAL)}

    # Checks
    # UART_SPEED_HZ 4 + UART_DATA_BITS 1 + UART_STOP_BITS 1 + UART_LINE_CONTROL 1 = 7.
    for number, size in sizes.items():
        check.equal("DISC-048", size, 7, f"CONFIG_SIZE of Serial channel {number}")


# TS-WIRE-DISC-041  CONFIG_SIZE of I2C controller channel  [Mandatory when present]
# Covers: DISC-049
# Needs: usb-host
@pytest.mark.requires("i2c_controller_channel")
def test_config_size_of_i2c_controller_channel(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The channel list has a channel of CHANNEL_TYPE 0x04 (the gate fixture).

    # Steps
    # 1. Read CONFIG_SIZE of each CHANNEL_TYPE 0x04 channel.
    sizes = {h.number: h.config_size for h in headers_of_type(link, ChannelType.I2C_CONTROLLER)}

    # Checks
    # speed 1 + options 1 + GLITCH_FILTER_WIDTH_NS 2 + two timeouts 1 + 1 + retries 1 = 7
    # (Errata 1 issue 9).
    for number, size in sizes.items():
        check.equal("DISC-049", size, 7, f"CONFIG_SIZE of I2C controller channel {number}")


def names_by_type(channels) -> dict[str, list[str]]:
    """The channel names of each type, in the order given."""
    names: dict[str, list[str]] = {}
    for channel in channels:
        names.setdefault(channel.type, []).append(channel.name)
    return names


# TS-WIRE-DISC-042  Channel names match the device config  [Mandatory]
# Covers: DISC-019
# Needs: usb-host
# The device config gives every channel of the boot layout its name and type (``channels:``).
# The names are compared type by type, in table order, so a failure says which kind of channel
# came back with another name, or with another number of channels.
def test_channel_names_match_the_device_config(
    link: WireInterface, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   The device config lists the channels of the boot layout, each with a name and a type.
    expected = names_by_type(device.channels)

    # Steps
    # 1. Walk the channel list and read CHANNEL_TYPE and CHANNEL_NAME of each channel.
    listed = names_by_type(listed_channel(header) for header in read_channel_headers(link))

    # Checks
    # A type that only one side has is compared with an empty list, so it fails too.
    for channel_type in sorted(expected.keys() | listed.keys()):
        check.equal(
            "DISC-019",
            listed.get(channel_type, []),
            expected.get(channel_type, []),
            f"CHANNEL_NAME of the {channel_type} channels, in table order",
        )
