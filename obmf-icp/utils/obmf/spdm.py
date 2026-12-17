# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SPDM, for the one bench case that looks at the session of whole-payload encapsulation.

OBMF-ICP 1.0.0 section 6 leaves the security stack to the vendor: SPDM, a tunnelled protocol, or
none.  Device attestation was withdrawn on 2026-12-08 (outside OBMF-ICP compliance); only the
session check of TS-WIRE-SEC-009 is left, and it needs a capture from power-on.

The bench cannot know the vendor's framing, so the check recognises SPDM by its own message
header (DMTF DSP0274: version byte 0x10 to 0x1F, then the request code) at the start of a Bulk
OUT message.  A vendor whose binding wraps SPDM in another header needs its own recogniser.
"""

from __future__ import annotations

from utils.obmf.channel0 import read_obmf_version
from utils.obmf.faults import Reset, reset_device_by
from utils.stimulus import PowerSwitch
from utils.usb.capture import LinkCapture
from utils.usb.usb import UsbCapture, WireInterface

SPDM_VERSIONS = range(0x10, 0x20)
GET_VERSION, GET_CAPABILITIES, KEY_EXCHANGE, FINISH = 0x84, 0xE1, 0xE4, 0xE5
SESSION_REQUESTS = (GET_VERSION, GET_CAPABILITIES, KEY_EXCHANGE, FINISH)
HEADER_SIZE = 4  # OBMF-ICP message header
HIGH_SPEED_BULK_PACKET_SIZE = 512  # the default of ``session_precedes_first_message``


def capture_from_power_on(link: WireInterface, power_switch: PowerSwitch) -> UsbCapture:
    """Start a USB capture, power cycle the Device, and stop at the first OBMF-ICP message that
    the Host sends (a read of OBMF_VER).  Returns the capture."""
    with LinkCapture(link) as capture:
        reset_device_by(Reset.POWER_CYCLE, link, power_switch)
        read_obmf_version(link)
    return capture


def _spdm_request_code(message: bytes) -> int | None:
    """The SPDM request code at the start of ``message``, or ``None`` when it is not SPDM."""
    if len(message) >= 2 and message[0] in SPDM_VERSIONS:
        return message[1]
    return None


def session_precedes_first_message(
    capture: UsbCapture, max_packet_size: int = HIGH_SPEED_BULK_PACKET_SIZE
) -> bool:
    """True when the SPDM session set-up (VERSION, CAPABILITIES, KEY_EXCHANGE and FINISH, or the
    vendor's equivalent) is complete before the first OBMF-ICP message in ``capture``.

    The first OBMF-ICP message is the first Bulk OUT message that is not SPDM.  A message ends at
    a packet shorter than ``max_packet_size``, so pass the wMaxPacketSize of the link
    (``link.max_packet_size``): at full speed (64 bytes) a KEY_EXCHANGE of more than 64 bytes
    is several packets, and grouping them by 512 would read each continuation as a message.
    """
    seen: set[int] = set()
    for message in capture.bulk_out_messages(max_packet_size):
        data = b"".join(packet.data for packet in message.packets)
        code = _spdm_request_code(data)
        if code is None:
            return all(request in seen for request in SESSION_REQUESTS)
        seen.add(code)
    return False
