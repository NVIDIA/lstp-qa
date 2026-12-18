# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: does the driver respect message boundaries?

Test spec: TS-DRV-USB-001, 003 (Host driver, requirement USB-030, 031).

The driver is made to send and to receive messages of a chosen length through the I2C channel,
because an I2C write is the one request whose length a user controls: an `i2ctransfer` write of
N bytes is a Bulk OUT message of 8 + N bytes (4-byte header, 4-byte I2C request header).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.driver import (
    channel_number,
    host_requests,
    read_through_the_driver,
    skip_without_i2c_adapter,
)
from utils.i2c.adapter import I2cLimits, find_i2c_adapter
from utils.i2c.tools import TIMED_OUT, i2ctransfer, write_message
from utils.linux.clients import scratch_eeprom
from utils.linux.kernel_log import KernelLog, driver_lines
from utils.linux.sysfs import Sysfs
from utils.obmf.channel0 import ChannelType
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

REQUEST_OVERHEAD = 8  # OBMF header and I2C request header, in front of the write field


# TS-DRV-USB-001  Host ends a Bulk OUT message with a zero-length packet  [Mandatory]
# Covers: USB-030
# Needs: linux-driver, usb-capture
# usbmon shows one URB for a message.  Its binary interface (/dev/usbmon<bus>) carries the URB's
# URB_ZERO_PACKET flag, so the case sees whether the driver *asked* for a zero-length packet; the
# controller sending it is not observed.  The text interface has no flag: there the case skips.
# A capture that shows packets (an analyser, or the wire capture) sees the packet itself.
def test_host_ends_a_bulk_out_message_with_a_zero_length_packet(
    bound_location: UsbLocation,
    device: DeviceConfig,
    usb_capture: UsbCapture,
    i2c_limits: I2cLimits,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has an I2C adapter (fixture `bound_location`).
    #   Messages of 1 and 2 packets, each one byte short of, exactly, and one byte over a
    #   multiple of wMaxPacketSize.  A size the channel cannot carry is left out.
    if not usb_capture.shows_zero_length_packets:
        pytest.skip(
            "this capture shows one URB for a message and not the URB_ZERO_PACKET flag, so it "
            "cannot show whether a zero-length packet follows (load usbmon: `modprobe usbmon` "
            "gives /dev/usbmon<bus>, the binary interface that carries the flag)"
        )
    packet_size = Sysfs().bulk_packet_size(bound_location, "out")
    sizes = [
        length
        for multiple in (1, 2)
        for length in (
            multiple * packet_size - 1,
            multiple * packet_size,
            multiple * packet_size + 1,
        )
        if length - REQUEST_OVERHEAD <= i2c_limits.max_write_length
    ]
    if len(sizes) < 3:
        pytest.skip(
            f"the I2C channel takes writes of {i2c_limits.max_write_length} bytes at most: no "
            f"message reaches wMaxPacketSize {packet_size}"
        )
    memory = scratch_eeprom(device)
    adapter = find_i2c_adapter(bound_location)

    with usb_capture as capture:
        # Steps
        # 1. Through the driver, write to the target so that the whole message is
        #    wMaxPacketSize - 1 bytes long, then wMaxPacketSize, then wMaxPacketSize + 1.
        # 2. Repeat with messages of 2 x wMaxPacketSize - 1, 2 x wMaxPacketSize and
        #    2 x wMaxPacketSize + 1 bytes.
        for length in sizes:
            write = bytes(length - REQUEST_OVERHEAD)
            i2ctransfer(adapter, write_message(memory.address, write))

    # 3. From the capture, list the Bulk OUT packet lengths of each message.
    messages = capture.bulk_out_messages(packet_size)
    by_length = {len(message.data): message for message in messages}

    # Checks
    for length in sizes:
        message = by_length.get(length)
        if message is None:
            check.true("USB-030", False, f"the capture has a {length}-byte Bulk OUT message")
            continue
        exact_multiple = length % packet_size == 0
        check.equal(
            "USB-030",
            message.ended_by_zlp,
            exact_multiple,
            f"zero-length packet after the {length}-byte message",
        )


# TS-DRV-USB-003  Host checks a Bulk IN length against Size  [Recommended]
# Covers: USB-031
# Needs: linux-driver, usb-capture, device-simulator
# The specification does not say what the Host does on a mismatch; the case expects that the
# message is not delivered and that the driver logs it.
@pytest.mark.known_issue(
    "KI-1",
    reason="the discarded message was the answer: the driver holds the channel for it and no "
    "timer ends the hold (BRINGUP.md, 'reply owed'), so the next read fails with EBUSY",
)
def test_host_checks_a_bulk_in_length_against_size(
    bound_location: UsbLocation,
    device_simulator: DeviceSimulator,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound and has an I2C adapter (fixture `bound_location`).
    #   A device-simulator replaces the Device.
    skip_without_i2c_adapter(bound_location)
    channel = channel_number(bound_location, ChannelType.I2C_CONTROLLER)
    log = KernelLog()
    mark = log.mark()

    # Steps
    # 1. Set the simulator to answer with a header Size 2 bytes larger than the payload it
    #    sends. Through the driver, issue one read.
    with usb_capture as capture:
        device_simulator.answer_with_wrong_size(2)
        mismatched = read_through_the_driver(bound_location)

        # 2. Set the simulator to answer normally. Issue another read.
        normal = read_through_the_driver(bound_location)
    requests = [request for request in host_requests(capture) if request.channel == channel]

    # 3. Read the result of each request at the driver's upper interface, and the driver log.
    entries = driver_lines(log.since(mark), bound_location.sysfs_name)
    malformed = [line for line in entries if "malformed message" in line]

    # Checks
    check.true(
        "USB-031",
        mismatched.exit_status not in (0, TIMED_OUT) and mismatched.data == b"",
        f"the step 1 read fails and returns no data (exit {mismatched.exit_status})",
    )
    check.equal("USB-031", len(malformed), 1, "driver log entries for the mismatched message")
    # A held channel shows only the first request. An empty capture is not evidence.
    held = normal.exit_status == 2 and not normal.output and len(requests) == 1
    check.equal(
        "USB-031", normal.exit_status, 0, "exit status of the step 2 read", known_issue=held
    )
    check.equal(
        "USB-031", len(normal.data), 1, "data bytes the step 2 read prints", known_issue=held
    )
