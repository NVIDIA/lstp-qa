# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: how the driver reacts to USB errors.

Test spec: TS-DRV-USB-002, 005 (Host driver, requirement USB-033, 034).

A STALL, and a Device that leaves the bus, are made by the simulator.  What the driver does about
a STALL is read from the control requests in the usbmon capture; that it reset the device is read
from the kernel log, where the USB core says so (``usb 1-2: reset high-speed USB device``).
"""

from __future__ import annotations

import threading

import pytest
from utils.checks import Checks
from utils.driver import ensure_driver_bound, read_through_the_driver, skip_without_i2c_adapter
from utils.i2c.adapter import find_i2c_adapter
from utils.i2c.tools import TIMED_OUT, ToolResult, i2cget
from utils.linux.kernel_log import KernelLog, driver_lines, usb_resets
from utils.params import HARNESS_WAIT_S
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

CLEAR_ENDPOINT_HALT = bytes([0x02, 0x01, 0x00, 0x00])  # bmRequestType, bRequest, wValue
DIRECTION_IN = 0x80  # bit 7 of the endpoint address in wIndex


def device_of(location: UsbLocation) -> str:
    """``1-2`` for the interface ``1-2:1.0``: the name the USB core logs a reset under."""
    return location.sysfs_name.split(":", 1)[0]


def starts_with_clear_halt_of_an_in_endpoint(requests: list[bytes]) -> bool:
    """The first control request is CLEAR_FEATURE(ENDPOINT_HALT) for a Bulk IN endpoint."""
    return (
        bool(requests)
        and requests[0][:4] == CLEAR_ENDPOINT_HALT
        and bool(requests[0][4] & DIRECTION_IN)
    )


# TS-DRV-USB-002  Host escalates USB error recovery  [Mandatory]
# Covers: USB-033
# Needs: linux-driver, usb-capture, device-simulator
# The kernel log has no time, so the case cannot order the reset after the second STALL; it
# checks that the clear came first (control requests are in capture order) and that a reset
# happened in run 2 and not in run 1.
@pytest.mark.known_issue(
    "KI-11", reason="the driver clears the halt and does not reset the device after a second STALL"
)
def test_host_escalates_usb_error_recovery(
    bound_location: UsbLocation,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has an I2C adapter (fixture `bound_location`).
    #   A device-simulator replaces the Device; the kernel log is marked before each run.
    skip_without_i2c_adapter(bound_location)
    log = KernelLog()
    device = device_of(bound_location)

    # Steps
    # 1. Set the simulator to STALL Bulk IN on the next request, and to answer normally after
    #    CLEAR_FEATURE(ENDPOINT_HALT). Through the driver, read.
    device_simulator.stall_bulk_in()
    mark = log.mark()
    with usb_capture as capture:
        read_through_the_driver(bound_location)
    requests_1 = capture.control_requests()
    resets_1 = usb_resets(log.since(mark), device)

    # 2. Set the simulator to STALL Bulk IN on every request, also after the clear. Read through
    #    the driver again.
    device_simulator.stall_bulk_in(again=1)
    mark = log.mark()
    with usb_capture as capture:
        read_through_the_driver(bound_location)
    requests_2 = capture.control_requests()
    resets_2 = usb_resets(log.since(mark), device)
    ensure_driver_bound(bound_location)  # a reset enumerates the Device again

    # 3. The control requests and the resets after each STALL are the lists above.

    # Checks
    check.true(
        "USB-033",
        starts_with_clear_halt_of_an_in_endpoint(requests_1),
        "run 1: the first control request is CLEAR_FEATURE(ENDPOINT_HALT) for Bulk IN",
    )
    check.equal("USB-033", len(resets_1), 0, "run 1: resets of the device")
    check.true(
        "USB-033",
        starts_with_clear_halt_of_an_in_endpoint(requests_2),
        "run 2: the first control request is CLEAR_FEATURE(ENDPOINT_HALT) for Bulk IN",
    )
    check.true(
        "USB-033",
        len(resets_2) >= 1,
        "run 2: the device is reset after the second STALL",
        known_issue=starts_with_clear_halt_of_an_in_endpoint(requests_2) and not resets_2,
    )


# TS-DRV-USB-005  Host reports a fatal transport error  [Recommended]
# Covers: USB-034
# Needs: linux-driver, usb-capture, device-simulator
# The simulator cannot hold an answer back, so the Device leaves the bus at the request's own
# USB operation: the request is outstanding when the Device goes.
def test_host_reports_a_fatal_transport_error(
    bound_location: UsbLocation,
    device_simulator: DeviceSimulator,
    pytestconfig: pytest.Config,
    check: Checks,
) -> None:
    # Setup
    #   Over USB/IP the simulator's disconnect is a clean unplug: the host controller unlinks the
    #   request and removes the device, and the driver is never given a failed transfer, so it
    #   has no transport error to log.  A real Device that drops off the bus mid-transfer can.
    if pytestconfig.getoption("--simulator-control"):
        pytest.skip("USB/IP unplugs the Device cleanly: the driver sees no transfer error")
    #   The OBMF-ICP driver is bound and has an I2C adapter (fixture `bound_location`).
    #   The Device can be disconnected (device-simulator).
    skip_without_i2c_adapter(bound_location)
    adapter = find_i2c_adapter(bound_location)  # looked up now: the disconnect removes it
    log = KernelLog()
    mark = log.mark()
    outcome: list[ToolResult] = []

    # Steps
    # 1. Through the driver, issue a read, in a thread so that the test keeps control.
    # 2. While that request is outstanding, disconnect the Device.
    #    `disconnect` arms the simulator: the Device leaves the bus at the next USB operation,
    #    which is the one the read below causes, so the request is in flight when it goes.
    device_simulator.disconnect()
    # A daemon thread: a request that never returns must not keep the test run alive.
    reader = threading.Thread(
        target=lambda: outcome.append(i2cget(adapter, 0x50)), name="i2cget", daemon=True
    )
    reader.start()

    # 3. Wait up to HARNESS_WAIT. Read the result of the request and the driver log.
    reader.join(HARNESS_WAIT_S + 1)
    if reader.is_alive():
        pytest.fail(f"the request did not return within {HARNESS_WAIT_S} s of the disconnect")
    if not outcome:
        pytest.fail("the i2cget thread ended without a result")
    result = outcome[0]
    entries = driver_lines(log.since(mark), bound_location.sysfs_name)
    transport_errors = [line for line in entries if "transport failed" in line]

    # Checks
    check.true(
        "USB-034",
        result.exit_status not in (0, TIMED_OUT),
        f"the request returns an error, not success (exit {result.exit_status})",
    )
    check.at_most("USB-034", result.seconds, HARNESS_WAIT_S, "seconds until the request returns")
    check.equal("USB-034", len(transport_errors), 1, "driver log entries for the lost transport")
