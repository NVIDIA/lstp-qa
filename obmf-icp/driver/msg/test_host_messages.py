# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: the message rules that bind the Host driver.

Test spec: TS-DRV-MSG-001, 002, 003 (requirements MSG-031, 032, 033).

The simulator stands in for the Device and can misbehave on request; the capture shows what the
driver put on the wire.
"""

from __future__ import annotations

import re

from utils.capture_waits import wait_until_bus_is_quiet
from utils.checks import Checks
from utils.driver import (
    channel_control_writes,
    enable_client_channels,
    exercise_every_channel,
    exposed_channels,
    host_answers,
    host_requests,
    rebind_driver,
    reserved_bits_set_by_host,
)
from utils.gpio.lines import DriverPins
from utils.obmf.channel0 import OBMF_VER
from utils.obmf.messages import Status, short_read
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

UNSUPPORTED_VERSION = 0x0200  # major 2, minor 0
CHANNEL_0 = 0


# TS-DRV-MSG-001  Host rejects an unsupported OBMF-ICP version  [Mandatory]
# Covers: MSG-031
# Needs: linux-driver, usb-capture, device-simulator
def test_host_rejects_an_unsupported_obmf_icp_version(
    bound_location: UsbLocation,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface (fixture `bound_location`).
    #   The simulator reports OBMF_VER 0x0200, a major version the driver does not support.
    device_simulator.report_obmf_version(UNSUPPORTED_VERSION)

    # Steps
    # 1. Bind the driver to the Device. Let it run discovery.
    with usb_capture as capture:
        rebind = rebind_driver(bound_location, allow_bind_refusal=True)

    # 2. From the capture, list every Channel 0 write that enables a channel.
    enabling_writes = channel_control_writes(capture)

    # 3. List the channel interfaces the driver exposes, and read its log.
    channels = exposed_channels(bound_location)
    # The driver writes the version as major.minor ("unsupported OBMF-ICP version 2.0").
    names_the_version = [line for line in rebind.log if re.search(r"\b(2\.0|0x0200)\b", line)]

    print("driver log of the rebind:", *rebind.log, sep="\n")  # shown when a check fails

    # Checks
    check.equal("MSG-031", enabling_writes, [], "writes to CHANNEL_CONTROL")
    check.equal("MSG-031", channels, [], "channels the driver exposes")
    check.equal("MSG-031", len(names_the_version), 1, "driver log entries that name the version")


# TS-DRV-MSG-002  Host does not expose Channel 0  [Mandatory]
# Covers: MSG-032
# Needs: linux-driver, usb-capture, device-simulator
def test_host_does_not_expose_channel_0(
    bound_location: UsbLocation,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface (fixture `bound_location`).

    # Steps
    # 1. Let the driver discover and enable the Device.
    rebind_driver(bound_location)

    # 2. Make the simulator send a Short Read request on Channel 0 to the Host.
    with usb_capture as capture:
        device_simulator.send_request_to_host(short_read(OBMF_VER, 2))
        # The driver answers after the request reaches it: stop the capture only once the bus
        # is quiet, so that a late answer is in it too.
        bus_quiet = wait_until_bus_is_quiet(capture)

    # 3. From the capture, list the Host's Bulk OUT messages after step 2. List the device
    #    nodes and channel interfaces the driver exposes.
    answers_to_channel_0 = [
        message for message in host_answers(capture) if message.channel == CHANNEL_0
    ]
    channels = exposed_channels(bound_location)

    # Checks
    successes = [message for message in answers_to_channel_0 if message.status == Status.SUCCESS]
    check.true("MSG-032", bus_quiet, "the bus went quiet, so the capture holds the whole answer")
    check.equal("MSG-032", successes, [], "responses with Status 0x00 to the Device's request")
    check.true(
        "MSG-032", CHANNEL_0 not in channels, "the driver exposes no interface for Channel 0"
    )


# TS-DRV-MSG-003  Host writes reserved bits as zero  [Mandatory]
# Covers: MSG-033
# Needs: linux-driver, usb-capture, device-simulator
def test_host_writes_reserved_bits_as_zero(
    bound_location: UsbLocation,
    pins: DriverPins,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface (fixture `bound_location`).
    #   The simulator offers every channel type the driver supports.
    device_simulator.offer_every_channel_type()
    enable_client_channels(bound_location)

    with usb_capture as capture:
        # Steps
        # 1. Let the driver discover, configure and enable the Device.
        rebind_driver(bound_location)

        # 2. Use every channel type through the driver: one request of each kind it supports.
        exercise_every_channel(bound_location, pins)

    # 3. From the capture, list every Host-to-Device message and every Channel 0 write.
    byte_1_of_each_request = {message.raw[1] for message in host_requests(capture)}

    # Checks
    check.equal("MSG-033", byte_1_of_each_request, {0x00}, "byte 1 of every request")
    check.equal("MSG-033", reserved_bits_set_by_host(capture), [], "reserved bits the Host set")
