# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, multi-channel: traffic on several channels at once, and interference between them.

Test spec: TS-WIRE-MLTI-001, 002, 003, 004, 005, 009.

The cases that stall one channel are in ``test_channel_stalls.py``.

One request per channel may be outstanding, so a pipeline holds at most one request of each
channel (Core Table 1 #15; answer 2026-11-20 for Q29).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.messages import byte_pattern, send_request, short_read
from utils.obmf.multichannel import (
    DataChannel,
    DataChannels,
    answer_problems,
    interleaving_problems,
    read_bulk_messages,
    read_state,
    saturated_round,
    send_loaded_round,
    send_one_on_each,
    send_valid_requests,
)
from utils.params import ROUND_COUNT, SILENCE_WINDOW_S
from utils.usb.usb import WireInterface

PATTERN = byte_pattern(16)
ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")
EXTRA_BYTES = 40  # past wMaxPacketSize, so the response spans two packets
OBMF_VER = 0x00


# TS-WIRE-MLTI-001  Concurrent mixed channels  [Mandatory]
# Covers: MLTI-001
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_concurrent_mixed_channels(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled (fixture `channels`).
    problems: list[str] = []

    # Steps
    # 1. Send one request on each channel before reading any response.
    # 2. Read the three responses. Repeat for ROUND_COUNT rounds.
    for _ in range(ROUND_COUNT):
        responses = send_one_on_each(link, channels, PATTERN)
        for which, response in responses.items():
            problems += answer_problems(channels, which, response, PATTERN)

    # 3. Read the whole EEPROM and the header of every channel.
    state = read_state(link, channels)

    # Checks
    check.equal("MLTI-001", problems, [], "responses that are not the answer to their own request")
    check.equal("MLTI-001", state.eeprom, channels.memory_shadow(), "EEPROM against its shadow")
    check.equal("MLTI-001", state.unhealthy_channels(), [], "channels with an error or HEALTH != 1")


# TS-WIRE-MLTI-002  Same-channel serialisation  [Mandatory]
# Covers: MLTI-002
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_same_channel_serialisation(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled.
    problems: list[str] = []
    values = [b"\x11" * 4, b"\x22" * 4, b"\x33" * 4]

    # Steps
    # 1. On each channel send a request, read its response, then send the next.
    #    Alternate a write with a read of the same target. ROUND_COUNT times.
    for _ in range(ROUND_COUNT):
        for which in DataChannel:
            response = send_valid_requests(link, channels, only=which)[which]
            problems += answer_problems(channels, which, response, PATTERN)

    # 2. Write three different values to one EEPROM cell, one request each. Read the cell.
    for value in values:
        channels.write_memory(link, offset=0, data=value)
    cell = channels.read_memory(link, offset=0, length=4)

    # 3. Read Bulk IN for the silence window.
    leftover = link.bulk_in_messages(SILENCE_WINDOW_S)

    # Checks
    check.equal("MLTI-002", problems, [], "responses that do not match their own request")
    check.equal("MLTI-002", cell, values[-1], "the cell after three writes")
    check.equal("MLTI-002", len(leftover), 0, "messages on Bulk IN after the last response")


# TS-WIRE-MLTI-003  Channel 0 under load  [Mandatory]
# Covers: MLTI-005
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_channel0_under_load(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   Every channel is enabled. The identity registers and a full discovery are the baseline.
    baseline = read_state(link, channels)
    not_successful: list[str] = []

    # Steps
    # 1. For ROUND_COUNT rounds send one maximum-size request on each other channel, a Channel 0
    #    Short Read behind them, and read every response.
    for _ in range(ROUND_COUNT):
        for response in send_loaded_round(link, channels):
            if response.status != 0x00:
                not_successful.append(f"channel {response.channel}: status {response.status:#04x}")

    # 2. Run the full discovery again.
    after = read_state(link, channels)

    # Checks
    check.equal("MLTI-005", not_successful, [], "responses with a status other than 0x00")
    check.equal("MLTI-005", after.differences_from(baseline), [], "discovery after against before")


# TS-WIRE-MLTI-004  Responses are not interleaved  [Mandatory]
# Covers: MLTI-010
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_responses_are_not_interleaved(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   Every channel is enabled. A reference read of the long Channel 0 response is taken first.
    long_read = short_read(OBMF_VER, length=link.max_packet_size + EXTRA_BYTES)
    reference = send_request(link, long_read).data
    asked_for = [0, *(channels.number_of(which) for which in DataChannel)]
    problems: list[str] = []
    long_responses_wrong = 0

    # Steps
    for _ in range(ROUND_COUNT):
        # 1. Send the long Channel 0 read, one request on each data channel, all before reading
        #    any response.
        link.send_message(long_read)
        send_valid_requests(link, channels, together=True, read_responses=False, channel0=False)

        # 2. Read Bulk IN transfer by transfer until four messages have ended.
        messages = read_bulk_messages(link, count=len(asked_for))
        problems += interleaving_problems(messages, asked_for, link.max_packet_size)
        long_responses_wrong += sum(
            1
            for message in messages
            if len(message.data) > link.max_packet_size and message.data[6:] != reference
        )

    # Checks
    check.equal("MLTI-010", problems, [], "messages that are not one whole response each")
    check.equal(
        "MLTI-010", long_responses_wrong, 0, "long Channel 0 responses unlike the reference"
    )


# TS-WIRE-MLTI-005  Disabled channel isolation  [Mandatory]
# Covers: MLTI-009
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_disabled_channel_isolation(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   Every channel is enabled. The state of every channel and the EEPROM is read first.
    before = read_state(link, channels)
    not_successful: list[str] = []

    # Steps
    for _ in range(ROUND_COUNT):
        for disabled in DataChannel:
            # 1. Disable the channel (CHANNEL_ENABLE=0 with an apply).
            channels.disable(link, disabled)

            # 2. While it is disabled send one valid request on each other channel, alone and
            #    together in one pipeline, and a Channel 0 Short Read of OBMF_VER.
            for together in (False, True):
                responses = send_valid_requests(
                    link, channels, skipping=disabled, together=together
                )
                not_successful += [
                    f"{which}: status {response.status:#04x}"
                    for which, response in responses.items()
                    if response.status != 0x00
                ]

            # 3. Enable the channel again and send one valid request on it.
            channels.enable(link, disabled)
            response = send_valid_requests(link, channels, only=disabled)[disabled]
            not_successful += answer_problems(channels, disabled, response, PATTERN)

    # 4. Compare every configuration and the EEPROM before round 1 and after the last round.
    after = read_state(link, channels)

    # Checks
    check.equal("MLTI-009", not_successful, [], "requests that did not return status 0x00")
    check.equal("MLTI-009", after.differences_from(before), [], "state before against after")
    check.equal("MLTI-009", after.eeprom, channels.memory_shadow(), "EEPROM against its shadow")


# TS-WIRE-MLTI-009  No channel starves under saturation  [Recommended]
# Covers: MLTI-008
# Needs: usb-host
@pytest.mark.requires("gpio_channel", "serial_channel")
def test_no_channel_starves_under_saturation(
    link: WireInterface, channels: DataChannels, check: Checks
):
    # Setup
    #   GPIO and Serial are enabled.
    answered = {DataChannel.GPIO: 0, DataChannel.SERIAL: 0}
    first_unanswered_round = None

    # Steps
    # 1. For ROUND_COUNT rounds send one maximum-size Serial request and one GPIO Get Values,
    #    each the only outstanding request of its channel.
    # 2. Read both responses before the next round and count the responses of each channel.
    for round_number in range(ROUND_COUNT):
        responses = saturated_round(link, channels, busy=DataChannel.SERIAL, other=DataChannel.GPIO)
        for which, response in responses.items():
            if response is not None and response.status == 0x00:
                answered[which] += 1
        if first_unanswered_round is None and answered[DataChannel.GPIO] <= round_number:
            first_unanswered_round = round_number

    # Checks
    check.equal(
        "MLTI-008", answered[DataChannel.GPIO], answered[DataChannel.SERIAL], "GPIO against Serial"
    )
    check.equal("MLTI-008", first_unanswered_round, None, "first round with a missing response")
