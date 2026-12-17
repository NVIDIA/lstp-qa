# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: does the driver keep reading Bulk IN?

Test spec: TS-DRV-USB-004 (Host driver, requirement USB-032).
"""

from __future__ import annotations

import time

from utils.checks import Checks
from utils.driver import longest_time_without_pending_read, rebind_driver
from utils.linux.usbmon import UsbmonCapture
from utils.params import CAPTURE_WINDOW_S, RESUBMIT_GAP_S
from utils.usb.usb import UsbLocation


# TS-DRV-USB-004  Host keeps a Bulk IN read pending  [Recommended]
# Covers: USB-032
# Needs: linux-driver, usb-capture
# The capture starts before the driver is bound again, so that the driver's own submits are in
# it: a read submitted before the capture began is invisible to usbmon.  The window that counts
# is the idle one after discovery.  A tolerance for the gap between one read ending and the next
# being submitted is a program choice (RESUBMIT_GAP).
def test_host_keeps_a_bulk_in_read_pending(
    bound_location: UsbLocation, usb_capture: UsbmonCapture, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound. No request is outstanding (fixture `bound_location`).
    #   The driver is bound again inside the capture, to put its submits in view.

    # Steps
    # 1. Capture the link for CAPTURE_WINDOW with no request sent through the driver.
    with usb_capture:
        rebind_started = time.monotonic()
        rebind_driver(bound_location)
        rebind_s = time.monotonic() - rebind_started  # discovery needs a read, so it ends after one
        time.sleep(CAPTURE_WINDOW_S)

    # 2. From the capture, list every Bulk IN transfer with its submit and completion times.
    transfers = usb_capture.bulk_in_transfers()
    longest_gap_s = longest_time_without_pending_read(transfers)
    read_pending_at_the_end = any(item.completed_s is None for item in transfers)
    # Times are from the first event of the device in the capture, which is after the rebind
    # began, so a first submit later than the rebind took is a read submitted after discovery.
    first_submit_s = min((item.submitted_s for item in transfers), default=None)

    # Checks
    check.true("USB-032", bool(transfers), "the capture has Bulk IN transfers")
    check.true(
        "USB-032",
        read_pending_at_the_end,
        "a Bulk IN read is submitted and not completed at the end",
    )
    check.true(
        "USB-032",
        first_submit_s is not None and first_submit_s <= rebind_s,
        "the first Bulk IN read is submitted before discovery ends "
        f"(first submit {first_submit_s} s into the capture, rebind took {rebind_s:.2f} s)",
    )
    check.at_most(
        "USB-032", longest_gap_s, RESUBMIT_GAP_S, "longest time with no Bulk IN read submitted"
    )
