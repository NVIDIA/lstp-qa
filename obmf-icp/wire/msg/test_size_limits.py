# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: the size limits of requests, responses and whole messages.

Test spec: TS-WIRE-MSG-006, 013, 014, 023.

Three different limits are involved, and the names say which:

* MAX_REQUEST_PAYLOAD_SIZE / MAX_RESPONSE_PAYLOAD_SIZE: per channel, from its header in Channel 0.
* wMaxWrTransferSize / wMaxRdTransferSize: per Device, from the USB functional descriptor. They
  count the whole message, header included.

The cases that need equipment are in ``manual/msg/test_size_limits.py``: TS-WIRE-MSG-013 is
TS-WIRE-MSG-023 at every USB speed the Device claims, which needs a port that limits the speed.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import largest_requests, read_channel_list
from utils.obmf.messages import Status, send_request
from utils.obmf.registers import read_channel_limits
from utils.obmf.transfer_sizes import exercise_advertised_sizes
from utils.usb.usb import WireInterface


# TS-WIRE-MSG-014  Responses stay within the response size limit  [Mandatory]
# Covers: MSG-019
# Needs: usb-host
@pytest.mark.usefixtures("default_configuration")
def test_responses_stay_within_the_response_size_limit(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).

    # Steps
    # 1. Read MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE of each channel.
    limits = {
        channel.number: read_channel_limits(link, channel) for channel in read_channel_list(link)
    }

    # 2. On each enabled channel type send the request that produces the largest response.
    #    (The suite builds the largest request for GPIO only, so only GPIO responses are
    #    compared with the limit; see `largest_requests`.  Without a GPIO input pin there is
    #    nothing to send, and the test is skipped and not passed.)
    requests = largest_requests(link)
    if not requests:
        pytest.skip("no GPIO channel with an input pin: no largest request can be built")
    for request in requests:
        response = send_request(link, request)
        channel = request[0]

        # Checks
        check.at_most(
            "MSG-019", response.size, limits[channel].max_response, f"channel {channel}: Size"
        )


# TS-WIRE-MSG-023  Messages up to the advertised size at the current speed  [Mandatory]
# Covers: MSG-015
# Needs: usb-host
def test_messages_up_to_the_advertised_size_at_the_current_speed(
    link: WireInterface, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   A writable region that takes the largest advertised write exists.

    # Steps
    # 1. Send a Short Write whose whole message is wMaxWrTransferSize bytes long, then one that
    #    is wMaxWrTransferSize - 1 bytes long.
    # 2. Send Short Reads whose response is wMaxRdTransferSize bytes long, then
    #    wMaxRdTransferSize - 1 bytes long. Read the written region back.
    #    (`exercise_advertised_sizes` does both steps.)
    writes, reads = exercise_advertised_sizes(link)

    # Checks
    for write in writes:
        check.equal("MSG-015", write.response.status, Status.SUCCESS, f"write of {write.size}")
        check.equal(
            "MSG-015", write.read_back, write.written, f"region after write of {write.size}"
        )
    for read in reads:
        check.equal("MSG-015", read.response.status, Status.SUCCESS, f"read of {read.size}")
        check.equal("MSG-015", len(read.response.raw), read.size, f"length of read {read.size}")
        check.equal(
            "MSG-015",
            read.response.data[: len(read.expected)],
            read.expected,
            f"data of read {read.size}",
        )
