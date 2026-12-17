# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, reliability: USB suspend and resume.

Test spec: TS-WIRE-RAS-025.

It needs no instrument: the host suspends the one device through its USB power control (runtime
autosuspend), and the helper skips with "this host cannot suspend the port" if it cannot.  It is
nightly because it sleeps the link, and carries the `slow` marker that selects the nightly run.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.discovery import read_obmf_ver_response
from utils.obmf.faults import suspend_and_resume, usb_address
from utils.obmf.multichannel import DataChannels, read_state
from utils.usb.usb import WireInterface

SUSPEND_SECONDS = 2.0
VERSION_1_0 = b"\x00\x01"


# TS-WIRE-RAS-025  USB suspend and resume  [Recommended]
# Covers: RAS-028
# Needs: usb-host
# Run: nightly
@pytest.mark.slow  # the marker is what selects the nightly run (the sleep itself is short)
def test_usb_suspend_and_resume(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. The host
    #   can suspend and resume the port.
    address_before = usb_address(link)
    descriptors_before = link.configuration_descriptors()

    # Steps
    # 1. Read CHANNEL_STATUS and CONFIGURATION_DATA of every channel.
    registers_before = read_state(link, channels)

    # 2. Suspend the port for 2 s, then resume it.
    suspend_and_resume(link, SUSPEND_SECONDS)

    # 3. Send a Channel 0 MMIO Short Read of OBMF_VER (address 0x00, length 2). Read the same
    #    registers again.
    version = read_obmf_ver_response(link)
    registers_after = read_state(link, channels)

    # Checks
    check.equal("RAS-028", usb_address(link), address_before, "the USB address after resume")
    check.equal(
        "RAS-028",
        link.configuration_descriptors(),
        descriptors_before,
        "the configuration descriptors after resume",
    )
    check.equal(
        "RAS-028",
        (version.channel, version.rq_resp, version.status, bytes(version.payload)),
        (0, 1, 0x00, VERSION_1_0),
        "channel, RqResp, status and data of the OBMF_VER response",
    )
    check.equal(
        "RAS-028",
        registers_after.differences_from(registers_before),
        [],
        "channel registers that changed across the suspend",
    )
