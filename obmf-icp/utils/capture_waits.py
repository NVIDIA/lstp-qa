# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Waiting for traffic to appear in a running USB capture, instead of sleeping a fixed time.

A client program takes a variable time to start and to make the driver send its request.  A test
that must act "while the request is outstanding" waits here until the request is on the wire.
"""

from __future__ import annotations

import time

from utils.driver import host_requests
from utils.linux.sysfs import wait_until
from utils.params import HARNESS_WAIT_S
from utils.usb.usb import UsbCapture

POLL_S = 0.02


def host_requests_on_channel(capture: UsbCapture, channel: int) -> int:
    """Count only requests, excluding the Host's answers to Device notifications."""
    return sum(message.channel == channel for message in host_requests(capture))


def wait_for_host_requests(
    capture: UsbCapture, channel: int, count: int, timeout_s: float = HARNESS_WAIT_S
) -> int:
    """Wait until the Host has sent ``count`` requests for ``channel``, or ``timeout_s`` passes.

    Returns how many it has sent then, which is fewer than ``count`` after a timeout: the caller's
    checks report that.
    """
    wait_until(lambda: host_requests_on_channel(capture, channel) >= count, timeout_s, POLL_S)
    return host_requests_on_channel(capture, channel)


def wait_until_bus_is_quiet(
    capture: UsbCapture, quiet_s: float = 0.5, timeout_s: float = HARNESS_WAIT_S
) -> bool:
    """Wait until the capture has held the same number of Bulk packets for ``quiet_s`` seconds.

    For a test that must see everything the driver says in answer to something, before it
    concludes the driver said nothing.  Returns False when the bus did not go quiet within
    ``timeout_s``.
    """

    def packets() -> int:
        return len(capture.bulk_out()) + len(capture.bulk_in())

    deadline = time.monotonic() + timeout_s
    count, since = packets(), time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        now = packets()
        if now != count:
            count, since = now, time.monotonic()
        elif time.monotonic() - since >= quiet_s:
            return True
    return False
