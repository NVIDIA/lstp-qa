# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pads that belong to another channel, for the access-isolation test case.

On a hub node with shared pads (profile in the hub design) some pads are driven by an I2C
Controller or a Serial channel.  A GPIO request for such a pad is refused with status 0x40
(GPIO Table 17: index not usable), and the owning channel must not notice.

The device file says which pads: the ``uses_gpio`` list of the channel that takes them.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils.device_config import DeviceConfig
from utils.usb.usb import WireInterface

from .multichannel import DataChannel, DataChannels

OWNERS = {"i2c_controller": DataChannel.I2C, "serial": DataChannel.SERIAL}


@dataclass(frozen=True)
class ClaimedPad:
    """A GPIO_INDEX that another enabled channel drives, and which channel."""

    index: int
    owner: DataChannel


def claimed_pads(device: DeviceConfig) -> list[ClaimedPad]:
    """The pads the device config lists as taken by another enabled channel (``uses_gpio`` of an
    I2C Controller or Serial channel).  Empty on a Device without the profile, and the test
    skips."""
    return [
        ClaimedPad(index, OWNERS[channel.type])
        for channel in device.channels
        if channel.type in OWNERS
        for index in channel.uses_gpio
    ]


def unowned_pad(link: WireInterface | None, channels: DataChannels, device: DeviceConfig) -> int:
    """GPIO_INDEX of an input pad that Get Values accepts and no other channel claims.

    ``link`` is not used any more; it stays so that the callers need no change.

    Picks from ``channels.gpio.input_pins``, the inputs that Get Values answered when the channel
    was found, so a pad that a device file leaves out of ``uses_gpio`` but the GPIO channel
    refuses is not returned.  Raises ``LookupError`` when none is left; the caller skips.
    """
    taken = {pad for channel in device.channels for pad in channel.uses_gpio}
    free = [pin for pin in channels.gpio.input_pins if pin not in taken]
    if not free:
        raise LookupError("every GPIO input the channel accepts is claimed by another channel")
    return free[0]
