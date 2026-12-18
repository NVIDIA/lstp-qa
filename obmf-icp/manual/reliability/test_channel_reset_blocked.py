# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, reliability: a channel reset while the channel is blocked mid-transaction.

Test spec: TS-WIRE-RAS-024.

PROTOTYPE.  The body is the readable pseudo-code of the final test; the helpers are named and
documented and not yet written.  The test is skipped with ``reason="not implemented"``.

It is a manual test because it needs an instrument on the Device's pins or buses (see
``unit/test_no_instruments_outside_manual.py``).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import ERRATA1_HEADER
from utils.obmf.configuration import wait_for_reset_done
from utils.obmf.i2c import I2C_WRITE_READ, i2c_request
from utils.obmf.messages import parse_message, send_request, short_write
from utils.obmf.multichannel import DataChannel, DataChannels, send_valid_requests
from utils.obmf.serial import transmit_request_of_size
from utils.params import SILENCE_WINDOW_S
from utils.stimulus import I2cFixture
from utils.usb.usb import WireInterface

CHANNEL_RESET = 0x03  # CHANNEL_ENABLE | CHANNEL_RESET
EEPROM_START = bytes([0])  # offset of the I2C write-then-read that cannot finish


# TS-WIRE-RAS-024  Channel reset mid-transaction  [Recommended]
# Covers: RAS-010
# Needs: usb-host, i2c-fixture, uart-peer
# Run: manual
# Gate: the Device lists I2C Controller with a bus override and Serial with flow control; a
# bench without the I2C fixture or the UART peer skips with a message.
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires("i2c_controller_channel", "serial_channel", "bus_override", "flow_control")
def test_channel_reset_mid_transaction(
    link: WireInterface, channels: DataChannels, i2c_fixture: I2cFixture, uart_peer, check: Checks
):
    # Setup
    #   I2C Controller and Serial are enabled. An I2C target stretches SCL (``i2c_fixture``) and
    #   the UART peer can hold flow control (``uart_peer``), so a request can be made to wait.
    stuck_requests = {
        DataChannel.I2C: (
            i2c_fixture.hold_scl_low,
            i2c_fixture.release_scl,
            i2c_request(channels.i2c, I2C_WRITE_READ, channels.memory.address, EEPROM_START, 4),
        ),
        DataChannel.SERIAL: (
            uart_peer.hold_transmitter,
            uart_peer.release_transmitter,
            transmit_request_of_size(channels.serial, channels.serial.max_request),
        ),
    }
    outcomes = {}

    for which, (hold, release, request) in stuck_requests.items():
        channel = channels.channel(which)

        # Steps
        # 1. Send a request the channel cannot finish. Read no response.
        hold()
        try:
            link.send_message(request)

            # 2. Write CHANNEL_CONTROL = 0x03 for that channel. Release the hold. Read Bulk IN
            #    until CHANNEL_RESET_DONE has read 1 and the silence window has passed.
            control_address = channel.base + ERRATA1_HEADER.control
            reset = short_write(control_address, bytes([CHANNEL_RESET]))
            write_response = send_request(link, reset)
        finally:
            release()  # also when the body fails, so the next test does not meet a held bus
        wait_for_reset_done(link, channel)
        arrived = [parse_message(m.data) for m in link.bulk_in_messages(SILENCE_WINDOW_S)]
        late = [message for message in arrived if message.channel == channel.number]

        # 3. Send a valid request on the channel.
        answer = send_valid_requests(link, channels, only=which)[which]
        outcomes[which.value] = (
            write_response.channel,
            write_response.status,
            len(late),
            answer.status,
        )

    # Checks
    expected = {which.value: (0, 0x00, 0, 0x00) for which in stuck_requests}
    check.equal(
        "RAS-010",
        outcomes,
        expected,
        "(channel and status of the reset write, responses from the reset channel, "
        "status of the next request)",
    )
