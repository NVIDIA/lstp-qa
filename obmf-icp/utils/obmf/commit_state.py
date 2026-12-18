# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an earlier commit left on the Device (OBMF-ICP 1.0.0 Errata 1 issue 7, CONFIG_STATUS).

MANUF_CONFIG_LOCKED is 1 only when Channel 0 and every channel are locked, so a unit on which
one test locked one channel still reads "not locked".  The tests that start from "nothing is
committed" use ``what_is_committed`` to see the difference.
"""

from __future__ import annotations

from utils.obmf.channel0 import CONFIGURATION_LOCKED, MANUF_CONFIG_VALID, read_channel_list
from utils.obmf.configuration import read_channel_state
from utils.obmf.discovery import read_config_status
from utils.usb.usb import WireInterface


def what_is_committed(link: WireInterface) -> list[str]:
    """What a commit has left on the Device, in words; empty when nothing is committed.

    Names MANUF_CONFIG_VALID, Channel 0 when CONFIG_STATUS says it is locked, and each channel
    that reports CONFIGURATION_LOCKED.
    """
    status = read_config_status(link)
    found = []
    if status & MANUF_CONFIG_VALID:
        found.append("MANUF_CONFIG_VALID is 1")
    if status & CONFIGURATION_LOCKED:
        found.append("Channel 0 is locked")
    found += [
        f"channel {channel.number} is locked"
        for channel in read_channel_list(link)
        if read_channel_state(link, channel).configuration_locked
    ]
    return found
