# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: the requests that the Device starts itself.

Test spec: TS-WIRE-MSG-015, 020, 021.

Here the Device is the one asking: a *Device request* is a
message with RqResp 0 that arrives on Bulk IN or Interrupt IN without the test having sent
anything. `device_requests(capture, link)` lists them from a capture.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.battery import every_channel_battery
from utils.obmf.channel0 import read_channel_list, write_default_configuration
from utils.obmf.gpio import NOTIFY_COMMANDS, GpioChannel
from utils.obmf.messages import Message
from utils.obmf.notifications import (
    answer_request,
    device_requests,
    raise_every_notification,
    start_two_acknowledged_requests,
)
from utils.obmf.registers import reset_device
from utils.params import IDLE_WINDOW_S
from utils.stimulus import PinDriver
from utils.usb.usb import UsbCapture, WireInterface

CHANNEL_0 = 0


def on_channel(requests: list[Message], channel: int) -> list[Message]:
    """The requests that were sent on the channel."""
    return [request for request in requests if request.channel == channel]


# TS-WIRE-MSG-015  Device sends no request on Channel 0  [Mandatory]
# Covers: MSG-030
# Needs: usb-host, usb-capture
def test_device_sends_no_request_on_channel_0(
    link: WireInterface, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   A capture of Bulk IN and Interrupt IN is running (fixture `usb_capture`).
    #   The capture starts when the interface is claimed, so it does not see the enumeration.
    with usb_capture as capture:
        # Steps
        # 1. Reset the Device and let it enumerate.
        reset_device(link)

        # 2. Run discovery: read the channel list and every channel header.
        read_channel_list(link)

        # 3. Enable, configure and apply every channel. Reset the Device again.
        write_default_configuration(link)
        reset_device(link)

        # 4. Send the battery of requests of TS-WIRE-MSG-008.
        every_channel_battery(link)
    requests_from_device = device_requests(capture, link)

    # Checks
    channels_used = {request.channel for request in requests_from_device}
    check.true("MSG-030", CHANNEL_0 not in channels_used, "no Device request is on Channel 0")


# TS-WIRE-MSG-020  Device-initiated requests are well formed  [Mandatory when present]
# Covers: MSG-022, 028
# Needs: usb-host, usb-capture, pin-driver
# The pin driver triggers GPIO Interrupt Notify, not SMBus Host Notify.
# The gate asks for a GPIO channel only, not for an Interrupt IN endpoint, so a Device
# that sends no notification fails the first check instead of skipping the test.
@pytest.mark.requires("gpio_channel")
def test_device_initiated_requests_are_well_formed(
    link: WireInterface,
    usb_capture: UsbCapture,
    pin_driver: PinDriver,
    enabled_gpio: GpioChannel,
    check: Checks,
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   The test can change the level of the Device's input pins (fixture `pin_driver`).
    #   A capture of Bulk IN and Interrupt IN is running.
    gpio = enabled_gpio

    # Steps
    # 1. Make the Device start a GPIO Interrupt Notify: enable interrupts on every input that
    #    can raise one, then invert those inputs.
    with usb_capture as capture:
        raise_every_notification(link, gpio, pin_driver)

    # 2. List the captured requests.
    requests_from_device = device_requests(capture, link)
    gpio_requests = on_channel(requests_from_device, gpio.number)

    # Checks
    check.at_least("MSG-022", len(requests_from_device), 1, "requests the Device started")
    for request in requests_from_device:
        check.equal("MSG-022", request.raw[1], 0x00, f"channel {request.channel}: byte 1")
    for request in gpio_requests:
        check.one_of("MSG-028", request.command, NOTIFY_COMMANDS, "GPIO request: command")


# TS-WIRE-MSG-021  One Device request outstanding per channel  [Mandatory when present]
# Covers: MSG-029
# Needs: usb-host, usb-capture, pin-driver
# Skipped when the device config says the Device sends datagrams: nothing is left to answer.
@pytest.mark.requires("gpio_channel", "acknowledged_notify")
def test_one_device_request_outstanding_per_channel(
    link: WireInterface,
    usb_capture: UsbCapture,
    pin_driver: PinDriver,
    enabled_gpio: GpioChannel,
    check: Checks,
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   The test can change the level of the Device's input pins (fixture `pin_driver`).
    #   A GPIO channel is enabled with interrupt acknowledgement.
    gpio = enabled_gpio

    with usb_capture as capture:
        # Steps
        # 1. Make the Device start two requests on one channel that need a response, for
        #    example two GPIO Interrupt Notify messages with acknowledgement.
        start_two_acknowledged_requests(link, gpio, pin_driver)

        # 2. Answer neither for 100 ms. Count the captured requests on that channel.
        link.bulk_in_messages(IDLE_WINDOW_S)
        before_answer = on_channel(device_requests(capture, link), gpio.number)

        # 3. Answer the first request. Count the captured requests again.
        if before_answer:
            answer_request(link, before_answer[0])
        link.bulk_in_messages(IDLE_WINDOW_S)
        after_answer = on_channel(device_requests(capture, link), gpio.number)

    # Checks
    # This assumes that a Device request counts as outstanding until it is answered. That is
    # not stated by the specification.
    check.equal("MSG-029", len(before_answer), 1, "requests before the answer")
    check.equal("MSG-029", len(after_answer), 2, "requests after the answer")
