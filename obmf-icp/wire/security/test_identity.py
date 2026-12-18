# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, security: the identity registers are a manufacturing trace that nothing rewrites.

Test spec: TS-WIRE-SEC-011.
"""

from __future__ import annotations

from utils.checks import Checks
from utils.obmf.channel0 import OBMF_VER, read_obmf_version
from utils.obmf.discovery import DEVICE_ID, VENDOR_ID, read_device_id, read_vendor_id
from utils.obmf.faults import Reset, reset_device_by
from utils.obmf.messages import send_request, short_write
from utils.obmf.multichannel import DataChannel, DataChannels
from utils.obmf.reset_kinds import resets_available, skip_when_power_cycle_was_left_out
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

OVERWRITE = b"\x5a\x5a"
# A VENDOR_ID of 0xFFFF (a vendor with no PCI-SIG ID) is accepted: the case only asks that the
# value stays what it was.


def read_identity(link: WireInterface) -> tuple[int, int, int]:
    """VENDOR_ID, DEVICE_ID and OBMF_VER."""
    return read_vendor_id(link), read_device_id(link), read_obmf_version(link)


# TS-WIRE-SEC-011  Manufacturing trace  [Optional]
# Covers: SEC-007
# Needs: usb-host, power-cycle (for the power-cycle step; the others run without it)
def test_manufacturing_trace(
    link: WireInterface,
    channels: DataChannels,
    optional_power_switch: PowerSwitch | None,
    check: Checks,
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    readings = {}

    # Steps
    # 1. Read VENDOR_ID, DEVICE_ID and OBMF_VER.
    readings["at the start"] = read_identity(link)

    # 2. Write 0x5A bytes to each of the three fields. Enable and disable every channel.
    #    A Device may refuse the writes; what matters is that the fields do not change.
    for address in (VENDOR_ID, DEVICE_ID, OBMF_VER):
        send_request(link, short_write(address, OVERWRITE))  # a refusal is allowed
    for which in DataChannel:
        channels.disable(link, which)
        channels.enable(link, which)
    readings["after the writes and the enable cycle"] = read_identity(link)

    # 3. Reset the Device by USB bus reset and by power cycle. Read the three fields after each
    #    step.  A bench with no power switch does the bus reset only.
    bus_reset_and_power_cycle = [
        kind for kind in resets_available(optional_power_switch) if kind is not Reset.PORT
    ]
    for kind in bus_reset_and_power_cycle:
        reset_device_by(kind, link, optional_power_switch)
        readings[f"after the {kind.value}"] = read_identity(link)

    # Checks
    start = readings["at the start"]
    for step, values in readings.items():
        check.equal("SEC-007", values, start, f"(VENDOR_ID, DEVICE_ID, OBMF_VER) {step}")
    skip_when_power_cycle_was_left_out(optional_power_switch)
