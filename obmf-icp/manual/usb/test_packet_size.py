# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run: how messages are cut into packets and ended on the bulk pipes.

Test spec: TS-WIRE-USB-003, 004, 005, 006, 016.

A message ends with a short packet, or with a zero-length packet (ZLP) when its length is an
exact multiple of wMaxPacketSize. Message sizes below are written the way the spec writes them:
`mps` is wMaxPacketSize of the bulk endpoints at the current speed.

Only the cases that need equipment are here.
The others are in ``wire/usb/test_packet_size.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.transfer_sizes import observe_response_endings
from utils.usb.usb import Speed, SpeedControl


# TS-WIRE-USB-004  Bulk IN message termination  [Mandatory]
# Covers: USB-015, 028
# Run: manual
# Needs: usb-host, usb-speed
# The part at the speed the link has now is TS-WIRE-USB-019 in ``wire/usb/test_packet_size.py``.
def test_bulk_in_message_termination(
    speed_control: SpeedControl, claimed_speeds: list[Speed], check: Checks, record_property
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports, then at each other claimed
    #   speed (`speed_control`). No OBMF-ICP request is sent before the steps.

    # Steps
    # 1. For each USB speed the Device claims, send Short Reads whose response is
    #    N x wMaxPacketSize - 1, N x wMaxPacketSize and N x wMaxPacketSize + 1 bytes long,
    #    for N = 1 and N = 2.
    # 2. Read Bulk IN one packet at a time. After each response read Bulk IN for 100 ms more.
    #    (`observe_response_endings` does both steps at the speed of the link.)
    tested_speeds = []
    for speed in claimed_speeds:
        with speed_control.connect_at(speed) as link:
            endings = observe_response_endings(link)
        if not endings:
            record_property(f"untestable_{speed.name.lower()}", "wMaxRdTransferSize < mps - 1")
            continue
        tested_speeds.append(speed)

        # Checks
        for ending in endings:
            where = f"{speed.value} speed, response of {ending.response_size} bytes"
            if ending.is_exact_multiple:
                check.equal(
                    "USB-015",
                    (len(ending.message.data), ending.message.ended_by_zlp, ending.zlps),
                    (ending.response_size, True, 1),
                    f"{where}: length, ended by a ZLP, number of ZLPs",
                )
            else:
                check.equal("USB-028", ending.after, [], f"{where}: Bulk IN in the next 100 ms")

    if not tested_speeds:
        pytest.skip(
            "wMaxRdTransferSize is below one packet at every claimed speed: nothing to test"
        )
