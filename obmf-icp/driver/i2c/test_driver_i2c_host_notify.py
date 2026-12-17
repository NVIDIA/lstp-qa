# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, I2C Controller channel: the Host's answer to a Host Notify.

Test spec: TS-DRV-I2CC-015 (requirement I2CC-068).

This is the one I2C driver case that looks at the Host's messages instead of what a user sees:
no Linux interface shows a Host Notify answer.
"""

from __future__ import annotations

import time

import pytest
from utils.checks import Checks
from utils.driver import traffic
from utils.obmf.i2c import I2C_HOST_NOTIFY
from utils.obmf.messages import Status, frame
from utils.params import RESPONSE_BOUND_S
from utils.usb.usb import DeviceSimulator, UsbCapture

HOST_NOTIFY_ADDRESS = 0x2C
HOST_NOTIFY_STATUS = 0xBEEF


class UnsupportedHostNotify(AssertionError):
    """The driver's generic Busy reply for an unhandled request (KI-7)."""


# TS-DRV-I2CC-015  Host answers Host Notify  [Mandatory when present]
# Covers: I2CC-068
# Needs: linux-driver, usb-capture, device-simulator
@pytest.mark.requires("host_notify")
@pytest.mark.known_issue(
    "KI-7", reason="the driver answers Host Notify with Busy", raises=UnsupportedHostNotify
)
def test_host_answers_host_notify(
    i2c_channel: int, usb_capture: UsbCapture, device_simulator: DeviceSimulator, check: Checks
) -> None:
    # Setup
    #   The simulator advertises Host Notify. The driver has enabled the I2C controller.
    # Steps
    # 1. The i2c_channel fixture enables the controller before looking up its channel number.
    notify = frame(
        i2c_channel,
        bytes([I2C_HOST_NOTIFY, HOST_NOTIFY_ADDRESS, 0, 0])
        + HOST_NOTIFY_STATUS.to_bytes(2, "little"),
    )

    with usb_capture as capture:
        # 2. Make the simulator send a Host Notify request (command 4, address 0x2C, status
        #    0xBEEF) to the Host.
        device_simulator.send_request_to_host(notify)
        time.sleep(RESPONSE_BOUND_S)

    # 3. From the capture, list the Host's Bulk OUT messages after step 2.
    seen = traffic(capture)
    requests = [item for item in seen if not item.to_device and item.message.raw == notify]
    check.equal("I2CC-068", len(requests), 1, "Host Notify requests captured on Bulk IN")
    if len(requests) != 1:
        return
    answers = [
        item.message for item in seen if item.to_device and item.time_s >= requests[0].time_s
    ]

    # Checks
    check.equal("I2CC-068", len(answers), 1, "Bulk OUT messages after the request")
    if len(answers) != 1:
        return
    answer = answers[0]
    check.equal("I2CC-068", answer.channel, i2c_channel, "channel of the response")
    check.equal("I2CC-068", answer.rq_resp, 1, "RqResp of the response")
    check.equal("I2CC-068", answer.payload[:1], bytes([I2C_HOST_NOTIFY]), "response command")
    if (
        answer.status == Status.NOT_READY
        and answer.size == 1
        and answer.payload == bytes([I2C_HOST_NOTIFY])
        and not check.failures()
    ):
        raise UnsupportedHostNotify("I2CC-068: Busy with only the command echo, expected Success")
    check.equal("I2CC-068", answer.status, Status.SUCCESS, "Status of the response")
    check.equal("I2CC-068", answer.payload[1:3], b"\x00\x00", "Read Length of the response")
