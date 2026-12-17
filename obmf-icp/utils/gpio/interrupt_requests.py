# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Waiting for the Set Interrupt Config requests that the driver sends for a pin.

The driver sends them as a consequence of a user action (gpiomon starting or stopping), not
inside it, and the capture lags a little behind the wire.  A test that reads the capture right
after the action can see too few requests.  ``wait_for_interrupt_config_requests`` polls the
capture until the expected number of requests, all of them answered, is there.
"""

from __future__ import annotations

from utils.driver import InterruptConfigRequest, interrupt_config_requests
from utils.linux.sysfs import wait_until
from utils.params import HARNESS_WAIT_S
from utils.usb.usb import UsbCapture

NO_RESPONSE = -1  # the status ``interrupt_config_requests`` gives a request without a response
POLL_S = 0.05


def wait_for_interrupt_config_requests(
    capture: UsbCapture, pin_index: int, count: int, timeout_s: float = HARNESS_WAIT_S
) -> list[InterruptConfigRequest]:
    """The Set Interrupt Config requests for the pin once there are ``count`` of them, each with
    its response; after ``timeout_s`` whatever the capture holds, which is fewer.  The caller's
    checks report the shortfall."""

    def complete() -> bool:
        found = interrupt_config_requests(capture, pin_index)
        return len(found) >= count and all(item.status != NO_RESPONSE for item in found)

    wait_until(complete, timeout_s, POLL_S)
    return interrupt_config_requests(capture, pin_index)
