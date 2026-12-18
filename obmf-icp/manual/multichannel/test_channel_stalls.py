# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, multichannel: a blocked or full channel does not stall the others.

Test spec: TS-WIRE-MLTI-006, 007.

PROTOTYPE.  The bodies are the readable pseudo-code of the final tests; the helpers are named and
documented and not yet written.  Each test is skipped with ``reason="not implemented"``.

It is a manual test because it needs an instrument on the Device's pins or buses (see
``unit/test_no_instruments_outside_manual.py``).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.i2c_registers import CONTROL_SDA_OVERRIDE_ENABLE, write_i2c_control
from utils.obmf.messages import Status
from utils.obmf.multichannel import (
    DataChannel,
    DataChannels,
    answer_problems,
    fill_serial_buffer,
    send_valid_requests,
)
from utils.obmf.serial import is_ack
from utils.params import ROUND_COUNT
from utils.stimulus import I2cFixture
from utils.usb.usb import WireInterface

FLOOD_LIMIT = 1000  # Serial requests before the case gives up filling the buffer
EDGES_IN_THE_RUN = 10
BUS_HELD = CONTROL_SDA_OVERRIDE_ENABLE  # SDA_STATE=0, auto recovery off: I2C control byte 0x20
BUS_STALLED_STATUSES = (0x42, 0x40)  # Bus Busy, or timeout (Table 60)


# TS-WIRE-MLTI-006  Blocked channel isolation  [Mandatory when present]
# Covers: MLTI-003
# Needs: usb-host, i2c-fixture
# Run: manual
# Gate: the Device lists an I2C Controller channel with a bus override.
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires("i2c_controller_channel", "bus_override")
def test_blocked_channel_isolation(
    link: WireInterface, channels: DataChannels, i2c_fixture: I2cFixture, check: Checks
):
    # Setup
    #   I2C Controller, GPIO and Serial are enabled. Automatic bus recovery is off, so the Device
    #   cannot clear the stall by itself.
    other_problems: list[str] = []
    answers = send_valid_requests

    # Steps
    # 1. Hold SDA low (I2C_CONTROLLER_CONTROL = 0x20). Send an I2C write-then-read.
    write_i2c_control(link, channels.i2c, BUS_HELD)
    stalled = answers(link, channels, only=DataChannel.I2C)[DataChannel.I2C]

    # 2. While SDA stays held, for ROUND_COUNT rounds send valid requests on Serial, GPIO and
    #    Channel 0, alone and together in one pipeline.
    for _ in range(ROUND_COUNT):
        for together in (False, True):
            responses = answers(link, channels, skipping=DataChannel.I2C, together=together)
            other_problems += [
                f"{which}: status {response.status:#04x}"
                for which, response in responses.items()
                if response.status != Status.SUCCESS
            ]

    # 3. Release SDA (I2C_CONTROLLER_CONTROL = 0x00) and send the I2C request again.
    write_i2c_control(link, channels.i2c, 0x00)
    after_release = answers(link, channels, only=DataChannel.I2C)[DataChannel.I2C]

    # Checks
    check.one_of("MLTI-003", stalled.status, BUS_STALLED_STATUSES, "I2C status while SDA is held")
    check.equal("MLTI-003", other_problems, [], "requests on other channels that failed")
    check.equal(
        "MLTI-003",
        answer_problems(channels, DataChannel.I2C, after_release, b""),
        [],
        "the I2C request after the release",
    )


# TS-WIRE-MLTI-007  Serial full buffer isolation  [Mandatory when present]
# Covers: MLTI-007
# Needs: usb-host, uart-peer
# Run: manual
# Gate: the Device lists a Serial channel and the peer can hold its transmitter.
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires("serial_channel", "flow_control")
def test_serial_full_buffer_isolation(
    link: WireInterface, channels: DataChannels, uart_peer, check: Checks
):
    # Setup
    #   Serial, GPIO and I2C Controller are enabled. The UART peer holds the transmitter so the
    #   buffer can fill.
    uart_peer.hold_transmitter()
    other_problems: list[str] = []

    # Steps
    # 1. Send maximum-size Serial transmits until one is answered with NACK and count 0.
    if not fill_serial_buffer(link, channels, FLOOD_LIMIT):
        pytest.skip("the Serial buffer never filled: the case does not apply to this Device")

    # 2. While the NACK condition persists, for ROUND_COUNT rounds send valid requests on GPIO,
    #    I2C Controller and Channel 0, alone and together in one pipeline.
    for _ in range(ROUND_COUNT):
        for together in (False, True):
            responses = send_valid_requests(
                link, channels, skipping=DataChannel.SERIAL, together=together
            )
            other_problems += [
                f"{which}: status {response.status:#04x}"
                for which, response in responses.items()
                if response.status != Status.SUCCESS
            ]

    # 3. Send one Serial transmit.
    serial = send_valid_requests(link, channels, only=DataChannel.SERIAL)[DataChannel.SERIAL]

    # Checks
    check.equal("MLTI-007", other_problems, [], "requests on other channels that failed")
    check.equal("MLTI-007", serial.status, Status.SUCCESS, "Serial status while the buffer is full")
    check.equal(
        "MLTI-007", is_ack(serial), False, "Serial packet ACK/NACK while the buffer is full"
    )
