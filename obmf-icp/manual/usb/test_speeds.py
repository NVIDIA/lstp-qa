# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run: behaviour that depends on the negotiated USB speed.

Test spec: TS-WIRE-USB-008, 017.

Both tests re-enumerate the Device, so they do not use the `link` fixture. They take
`speed_control` and open the interface themselves with `speed_control.connect_at(speed)`.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import OBMF_VERSION_1_0, read_channel_list, read_obmf_version
from utils.usb.descriptors import TransferType
from utils.usb.usb import BULK_PACKET_SIZES, Speed, SpeedControl, UsbError


# TS-WIRE-USB-008  Bulk packet size at each speed  [Mandatory when present]
# Covers: USB-023
# Run: manual
# Needs: usb-host, usb-speed
# Gate: the Device runs at full speed or at high speed.
@pytest.mark.requires("full_or_high_speed")
def test_bulk_packet_size_at_each_speed(
    speed_control: SpeedControl, claimed_speeds: list[Speed], check: Checks
) -> None:
    # Setup
    #   The Device can be enumerated at full speed and at high speed.
    #   Only the speeds it claims are used (gate `full_or_high_speed`).

    # Steps
    # 1. Enumerate the Device at full speed. Read bytes 4-5 of each bulk endpoint descriptor.
    # 2. Enumerate the Device at high speed. Read bytes 4-5 of each bulk endpoint descriptor.
    packet_sizes: dict[Speed, list[int]] = {}
    for speed in (Speed.FULL, Speed.HIGH):
        if speed in claimed_speeds:
            with speed_control.connect_at(speed) as at_speed:
                bulk = at_speed.obmf_interface().endpoints(TransferType.BULK)
                packet_sizes[speed] = [endpoint.w_max_packet_size for endpoint in bulk]

    # Checks
    for speed, sizes in packet_sizes.items():
        for size in sizes:
            check.one_of(
                "USB-023",
                size,
                BULK_PACKET_SIZES[speed],
                f"bulk wMaxPacketSize at {speed.value} speed",
            )


# TS-WIRE-USB-017  Enumeration at each claimed speed  [Optional]
# Covers: USB-019
# Run: manual
# Needs: usb-host, usb-speed
def test_enumeration_at_each_claimed_speed(
    speed_control: SpeedControl, claimed_speeds: list[Speed], check: Checks
) -> None:
    # Setup
    #   A port that limits the link to full speed (12 Mb/s) and one for high speed (480 Mb/s).

    # Steps
    # 1. Connect the Device at each speed that it claims.
    for speed in claimed_speeds:
        # 2. Enumerate. Send a Short Read of OBMF_VER and read the channel list.
        try:
            with speed_control.connect_at(speed) as at_speed:
                obmf_ver = read_obmf_version(at_speed)
                channels = read_channel_list(at_speed)
        except UsbError as error:
            check.true(
                "USB-019", False, f"the interface enumerates at {speed.value} speed: {error}"
            )
            continue  # the other speeds are still tried

        # Checks
        check.equal("USB-019", obmf_ver, OBMF_VERSION_1_0, f"OBMF_VER at {speed.value} speed")
        check.true("USB-019", bool(channels), f"channel list is read at {speed.value} speed")
