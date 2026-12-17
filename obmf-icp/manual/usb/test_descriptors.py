# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run: the descriptors the Device reports.

Test spec: TS-WIRE-USB-001, 002, 007, 009, 010, 014, 015, 018.

Reference only (no test checks the topology): what the Device under test looks like.

    Host (BMC / HMC)
      |  USB 2.0, upstream port
      v
    +-------------------------------------------------------------------------------+
    | USB hub                                                                       |
    |   Device descriptor: class 0x09 (hub). Standard hub interface, not OBMF-ICP.  |
    |                                                                               |
    |   downstream ports 1..4  -->  ordinary USB devices                            |
    |                                                                               |
    |   internal port          -->  OBMF-ICP node: a USB device of its own          |
    |                               (the Device under test; bridges GPIO, I2C, UART)|
    +-------------------------------------------------------------------------------+

    In sysfs, with the hub on host port 2 and the node on the hub's internal port 5:

        usb1                    root hub
        +-- 1-2                 the USB hub                      bDeviceClass 0x09
            +-- 1-2.5           the OBMF-ICP node                bDeviceClass 0x00
                +-- 1-2.5:1.0   OBMF-ICP interface, class triple 0xEF / 0x09 / 0x01
                                = the value of --usb-path

    ASSUMPTION, to confirm with the hub owners: the class spec requires bDeviceClass 0x00
    on the device that carries the OBMF-ICP interface (requirement USB-004), and a hub has
    class 0x09, so the node cannot share the hub's device descriptor. The node is therefore
    drawn as a separate (embedded) USB device behind the hub. A hub that has several nodes
    shows one interface per node on that one device (TS-WIRE-USB-018).

    What the node reports (USB class spec §5), as the tests read it:

        Device descriptor            18 bytes   bytes 4-6 = 0x00 0x00 0x00 (composite)
        `-- Configuration descriptor  wTotalLength bytes
            `-- Interface descriptor   9 bytes   class 0xEF, subclass 0x09, protocol 0x01
                |                                 iInterface -> string "OCP OBMF"
                |-- OCP_OBMF_FUNCTIONAL 14 bytes  CS_INTERFACE 0x24, subtype 0x01
                |       3       bMultimessageSupport   0x00
                |       4-5     wMaxWrTransferSize     >= 74
                |       6-7     wMaxRdTransferSize     >= 70
                |       8-9     wMaxWrInterruptSize    0 when no Interrupt OUT
                |       10-11   wMaxRdInterruptSize    0 when no Interrupt IN
                |       12-13   bcdOCPOBMFVersion      0x0100
                |-- Endpoint  Bulk OUT                 mandatory
                |-- Endpoint  Bulk IN                  mandatory
                |-- Endpoint  Interrupt IN             optional (notifications)
                `-- Endpoint  Interrupt OUT            optional

    Driver run: see driver/usb/test_descriptors.py.

Only the cases that need equipment are here.
The others are in ``wire/usb/test_descriptors.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.usb.descriptors import (
    ENDPOINT_DESCRIPTOR_LENGTH,
    DescriptorType,
    Direction,
    TransferType,
)
from utils.usb.usb import INTERRUPT_INTERVALS, Speed, SpeedControl

INTERRUPT = TransferType.INTERRUPT
IN, OUT = Direction.IN, Direction.OUT


# TS-WIRE-USB-009  Interrupt endpoint descriptors  [Mandatory when present]
# Covers: USB-024, 025, 027
# Run: manual
# Needs: usb-host, usb-speed
# Gate: the Device has an interrupt endpoint.
@pytest.mark.requires("interrupt_endpoint")
def test_interrupt_endpoint_descriptors(
    speed_control: SpeedControl, claimed_speeds: list[Speed], check: Checks
) -> None:
    # Setup
    #   The Device has at least one interrupt endpoint (gate `interrupt_endpoint`).
    #   No OBMF-ICP request is sent.

    # Steps
    # 1. Enumerate at full speed and at high speed. Save the endpoint descriptors and the
    #    functional descriptor at each speed.
    seen = {}
    for speed in claimed_speeds:
        if speed in INTERRUPT_INTERVALS:  # full and high
            with speed_control.connect_at(speed) as at_speed:
                seen[speed] = at_speed.obmf_interface()

    # Checks
    check.true("USB-025", bool(seen), "the Device claims full speed or high speed")
    for speed, block in seen.items():
        if not block.functional:
            check.equal("USB-027", len(block.functional), 1, f"{speed.value} speed: functional")
            continue
        functional = block.functional[0]
        low, high = INTERRUPT_INTERVALS[speed]
        sizes = (  # (endpoints, size the functional descriptor gives for them)
            (block.endpoints(INTERRUPT, OUT), functional.w_max_wr_interrupt_size),
            (block.endpoints(INTERRUPT, IN), functional.w_max_rd_interrupt_size),
        )
        for endpoint in block.endpoints(INTERRUPT):
            where = f"{speed.value} speed, endpoint {endpoint.b_endpoint_address:#04x}"
            check.equal(
                "USB-024",
                (endpoint.b_length, endpoint.b_descriptor_type),
                (ENDPOINT_DESCRIPTOR_LENGTH, DescriptorType.ENDPOINT),
                f"{where}: bLength, bDescriptorType",
            )
            check.in_range("USB-025", endpoint.b_interval, low, high, f"{where}: bInterval")
        for endpoints, size in sizes:
            for endpoint in endpoints:
                check.in_range(
                    "USB-027",
                    size,
                    4,
                    endpoint.w_max_packet_size,
                    f"{speed.value} speed: interrupt size against wMaxPacketSize",
                )
