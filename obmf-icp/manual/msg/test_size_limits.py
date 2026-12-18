# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run: the size limits of requests, responses and whole messages.

Test spec: TS-WIRE-MSG-006, 013, 014.

Three different limits are involved, and the names say which:

* MAX_REQUEST_PAYLOAD_SIZE / MAX_RESPONSE_PAYLOAD_SIZE: per channel, from its header in Channel 0.
* wMaxWrTransferSize / wMaxRdTransferSize: per Device, from the USB functional descriptor. They
  count the whole message, header included.

Only the cases that need equipment are here.
The others are in ``wire/msg/test_size_limits.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.messages import Status, send_request
from utils.obmf.registers import read_channel_limits
from utils.obmf.serial import find_serial_channel, transmit_request_of_size
from utils.obmf.transfer_sizes import exercise_advertised_sizes
from utils.stimulus import UartPeer
from utils.usb.usb import Speed, SpeedControl, WireInterface


# TS-WIRE-MSG-006  Request size limit  [Mandatory]
# Covers: MSG-018, 008
# Run: manual
# Needs: usb-host, uart-peer
@pytest.mark.requires("serial_channel")
@pytest.mark.usefixtures("default_configuration")
def test_request_size_limit(link: WireInterface, uart_peer: UartPeer, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   A Serial channel is enabled. A UART peer listens on its TX line (fixture `uart_peer`).
    serial = find_serial_channel(link)

    # Steps
    # 1. Read MAX_REQUEST_PAYLOAD_SIZE of the Serial channel.
    limit = read_channel_limits(link, serial).max_request

    # 2. Send a Serial transmit request with Size equal to that limit. Save the response.
    at_limit = send_request(link, transmit_request_of_size(serial, limit))

    # 3. Send a Serial transmit request with Size equal to that limit plus 1. Save the response
    #    and the characters the UART peer received.
    uart_peer.clear()
    over_limit = send_request(link, transmit_request_of_size(serial, limit + 1))
    received = uart_peer.received()

    # Checks
    check.equal("MSG-018", at_limit.status, Status.SUCCESS, "request of exactly the limit")
    check.equal("MSG-008", over_limit.status, Status.REQUEST_SIZE_NOT_SUPPORTED, "one byte over")
    check.equal("MSG-008", over_limit.size, 0, "Size of the refusal")
    check.equal("MSG-008", received, b"", "characters sent on the UART after the refusal")


# TS-WIRE-MSG-013  Messages up to the advertised size  [Mandatory]
# Covers: MSG-015
# Run: manual
# Needs: usb-host, usb-speed
# The part at the speed the link has now is TS-WIRE-MSG-023 in ``wire/msg/test_size_limits.py``.
def test_messages_up_to_the_advertised_size(
    speed_control: SpeedControl, claimed_speeds: list[Speed], check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports, then at each other claimed
    #   speed (`speed_control`). A writable region that takes the largest advertised write exists.

    # Steps
    # 1. At each USB speed the Device claims, send a Short Write whose whole message is
    #    wMaxWrTransferSize bytes long, then one that is wMaxWrTransferSize - 1 bytes long.
    # 2. Send Short Reads whose response is wMaxRdTransferSize bytes long, then
    #    wMaxRdTransferSize - 1 bytes long. Read the written region back.
    #    (`exercise_advertised_sizes` does both steps at the speed of the link.)
    for speed in claimed_speeds:
        with speed_control.connect_at(speed) as link:
            writes, reads = exercise_advertised_sizes(link)

        # Checks
        where = f"{speed.value} speed"
        for write in writes:
            check.equal(
                "MSG-015", write.response.status, Status.SUCCESS, f"{where}: write of {write.size}"
            )
            check.equal(
                "MSG-015",
                write.read_back,
                write.written,
                f"{where}: region after write of {write.size}",
            )
        for read in reads:
            check.equal(
                "MSG-015", read.response.status, Status.SUCCESS, f"{where}: read of {read.size}"
            )
            check.equal("MSG-015", len(read.response.raw), read.size, f"{where}: response length")
            check.equal(
                "MSG-015", read.response.data[: len(read.expected)], read.expected, f"{where}: data"
            )
