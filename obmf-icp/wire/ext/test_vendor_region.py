# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: the vendor-defined configuration region (VENDOR_CONFIGURATION_OFFSET is not 0).

Test spec: TS-WIRE-EXT-001, 002 and TS-WIRE-SEC-001 (the same read, asked by a security row).
TS-WIRE-DISC-043, which writes and reads the region back, is in `wire/disc/test_identity.py`.

The content of the region is vendor-defined, so these tests check where it is and that it can be
read, never what it holds.  They run when the device config says `vendor_region: true`.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.discovery import (
    channel_span,
    offset_table_end,
    read_channel_headers,
    short_reads,
    vendor_region_offset,
)
from utils.obmf.messages import Status
from utils.usb.usb import WireInterface

READ_BYTES = 16


# TS-WIRE-EXT-001  Vendor region avoids channel spaces  [Mandatory when present]
# Covers: EXT-005
# Needs: usb-host
# Gate: the device config says the Device has a vendor-defined configuration region.
@pytest.mark.requires("vendor_region")
def test_vendor_region_avoids_channel_spaces(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The device config says the Device has a vendor region, so the offset is not 0.

    # Steps
    # 1. Read VENDOR_CONFIGURATION_OFFSET as V and NUM_OF_CHANNELS as N.
    vendor_offset = vendor_region_offset(link)
    table_end = offset_table_end(link)  # CHANNEL_OFFSET table + 4 x N

    # 2. Read every CHANNEL_OFFSET entry and the CONFIG_SIZE of each channel.
    # 3. Take the range of each channel: its header and its configuration data.
    channel_ranges = {header.number: channel_span(header) for header in read_channel_headers(link)}

    # Checks
    check.at_least(
        "EXT-005", vendor_offset, table_end, "V against the end of the CHANNEL_OFFSET table"
    )
    inside = {number: span for number, span in channel_ranges.items() if vendor_offset in span}
    check.equal("EXT-005", inside, {}, f"channel spaces that contain V ({vendor_offset:#x})")


# TS-WIRE-EXT-002  Vendor configuration region is readable  [Optional]
# Covers: EXT-001
# Needs: usb-host
# Gate: the device config says the Device has a vendor-defined configuration region.
@pytest.mark.requires("vendor_region")
def test_vendor_configuration_region_is_readable(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The device config says the Device has a vendor region, so the offset is not 0.

    # Steps
    # 1. Read VENDOR_CONFIGURATION_OFFSET (4 bytes).
    vendor_offset = vendor_region_offset(link)

    # 2. Send a Channel 0 MMIO Short Read of 16 bytes at that offset.
    responses = short_reads(link, vendor_offset, READ_BYTES)

    # Checks
    statuses = [response.status for response in responses]
    check.equal("EXT-001", statuses, [Status.SUCCESS], "status of the Short Read at V")
    check.equal("EXT-001", sum(len(r.data) for r in responses), READ_BYTES, "bytes read at V")


# TS-WIRE-SEC-001  Vendor region readable for trace data  [Optional]
# Covers: SEC-014
# Needs: usb-host
# Gate: the device config says the Device has a vendor-defined configuration region.
@pytest.mark.requires("vendor_region")
def test_vendor_region_is_readable_for_trace_data(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The device config says the Device has a vendor region, so the offset is not 0.

    # Steps
    # 1. Read VENDOR_CONFIGURATION_OFFSET (4 bytes).
    vendor_offset = vendor_region_offset(link)

    # 2. Send a Channel 0 MMIO Short Read of 16 bytes at that offset.
    responses = short_reads(link, vendor_offset, READ_BYTES)

    # Checks
    statuses = [response.status for response in responses]
    check.equal("SEC-014", statuses, [Status.SUCCESS], "status of the Short Read at V")
    check.equal("SEC-014", sum(len(r.data) for r in responses), READ_BYTES, "bytes read at V")
