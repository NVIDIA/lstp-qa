# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Requests that the Device sends on its own (RqResp 0) on one channel, including those that an
earlier ``send_request`` passed over.

``send_request`` moves a Device request that arrives before the response it waits for into
``link.passed_over``.  A test that writes a trigger and then waits for the Device's request must
look there first, or a request that raced the trigger's response is lost.
"""

from __future__ import annotations

from utils.obmf.configuration import device_requests_within
from utils.obmf.messages import Message, is_device_request, parse_message
from utils.usb.usb import WireInterface


def take_passed_over_requests(link: WireInterface, channel: int) -> list[Message]:
    """The Device requests on ``channel`` in ``link.passed_over``, which are removed from it."""
    taken, kept = [], []
    for bulk in link.passed_over:
        if is_device_request(bulk.data) and parse_message(bulk.data).channel == channel:
            taken.append(parse_message(bulk.data))
        else:
            kept.append(bulk)
    link.passed_over[:] = kept
    return taken


def device_requests_on_channel(link: WireInterface, channel: int, window_s: float) -> list[Message]:
    """The requests of the Device on ``channel``: those passed over earlier, else those that
    arrive on Bulk IN within ``window_s``.  Returns at once when some were passed over."""
    already_here = take_passed_over_requests(link, channel)
    if already_here:
        return already_here
    return [m for m in device_requests_within(link, window_s) if m.channel == channel]
