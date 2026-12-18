# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, reliability: a channel reset, what it takes and what it must leave alone.

Test spec: TS-WIRE-RAS-017, 018, 019, 024.

A channel reset is CHANNEL_CONTROL = 0x03 (CHANNEL_ENABLE and CHANNEL_RESET, Table 31).  The
channel loads its persistent configuration again and sets CHANNEL_RESET_DONE.  Reading
CHANNEL_STATUS clears CHANNEL_RESET_DONE (Errata 1 issue 8), so a test reads it once per look and
keeps the value (see ``utils/obmf/configuration.py``).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.configuration import (
    CONTROL_RESET,
    read_channel_control,
    read_channel_state,
    reset_channel_and_time,
    write_channel_control,
)
from utils.obmf.multichannel import DataChannel, DataChannels, read_state, send_valid_requests
from utils.obmf.serial import transmit_request_of_size
from utils.params import CHANNEL_RESET_DEADLINE_S, CYCLE_COUNT
from utils.usb.usb import WireInterface

CHANNEL_RESET = 0x03  # CHANNEL_ENABLE | CHANNEL_RESET
EEPROM_START = bytes([0])  # offset of the I2C write-then-read that cannot finish


# TS-WIRE-RAS-017  Channel reset leaves other channels unchanged  [Mandatory]
# Covers: RAS-024
# Needs: usb-host
def test_channel_reset_leaves_other_channels_unchanged(
    link: WireInterface, channels: DataChannels, check: Checks
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    #   Serial is the channel that is reset; GPIO, I2C Controller and Channel 0 must not notice.
    target = channels.serial
    before = read_state(link, channels)

    # Steps
    # 1. Read CHANNEL_STATUS and CONFIGURATION_DATA of every channel but one.
    #    (``read_state`` above holds them all; the target is left out of the comparison.)

    # 2. Leave one request of the channel unanswered. Write CHANNEL_CONTROL = 0x03 on that channel.
    link.send_message(transmit_request_of_size(target, 1))
    link.bulk_in_messages()  # a Device that answers at once has nothing left unanswered to reset
    write_channel_control(link, target, CHANNEL_RESET)

    # 3. Read the same registers again and send one valid request on each other channel.
    after = read_state(link, channels)
    answers = send_valid_requests(link, channels, skipping=DataChannel.SERIAL)

    # Checks
    unchanged = after.differences_from(before, ignoring=target.number)
    statuses = {which: answer.status for which, answer in answers.items()}
    check.equal("RAS-024", unchanged, [], "registers of the other channels that changed")
    check.equal(
        "RAS-024",
        statuses,
        {DataChannel.GPIO: 0x00, DataChannel.I2C: 0x00, None: 0x00},
        "status of one valid request on each other channel",
    )
    check.equal(
        "RAS-024",
        channels.read_memory(link, 0, len(channels.memory_shadow())),
        channels.memory_shadow(),
        "the EEPROM against the shadow of every write",
    )


# TS-WIRE-RAS-018  Channel reset completion and self-clear  [Mandatory]
# Covers: RAS-025
# Needs: usb-host
def test_channel_reset_completion_and_self_clear(
    link: WireInterface, channels: DataChannels, check: Checks
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    serial = channels.serial

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x03 on an enabled channel.
    # 2. Poll CHANNEL_STATUS until CHANNEL_RESET_DONE reads 1.
    seconds_to_done = reset_channel_and_time(link, serial)

    # 3. Read CHANNEL_STATUS again.
    done_again = read_channel_state(link, serial).reset_done
    reset_bit = read_channel_control(link, serial) & CONTROL_RESET

    # Checks
    check.at_most(
        "RAS-025",
        seconds_to_done,
        CHANNEL_RESET_DEADLINE_S,
        "seconds from the write to CHANNEL_RESET_DONE reading 1",
    )
    check.equal("RAS-025", done_again, False, "CHANNEL_RESET_DONE on the second read")
    check.equal("RAS-025", reset_bit, 0, "CHANNEL_RESET after the write")


# TS-WIRE-RAS-019  Repeated channel reset  [Mandatory]
# Covers: RAS-027
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
def test_repeated_channel_reset(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    before = read_state(link, channels)
    problems: list[str] = []

    # Steps
    # 1. For CYCLE_COUNT cycles take each of GPIO, I2C Controller and Serial in turn. Write
    #    CHANNEL_CONTROL = 0x03 and wait for CHANNEL_RESET_DONE.
    for cycle in range(CYCLE_COUNT):
        for which in DataChannel:
            channel = channels.channel(which)
            seconds = reset_channel_and_time(link, channel)

            # 2. Send one valid request on the channel.
            enabled = read_channel_state(link, channel).enabled
            answer = send_valid_requests(link, channels, only=which)[which]
            if seconds > CHANNEL_RESET_DEADLINE_S:
                problems.append(f"cycle {cycle} {which.value}: done after {seconds:.3f} s")
            if enabled is not True or answer.status != 0x00:
                problems.append(
                    f"cycle {cycle} {which.value}: enabled={enabled}, status={answer.status:#04x}"
                )

    # 3. After the last cycle read every configuration.
    differences = read_state(link, channels).differences_from(before)

    # Checks
    check.equal("RAS-027", problems, [], "cycles with a slow reset, a disabled channel or an error")
    check.equal("RAS-027", differences, [], "configurations that differ from the persistent image")
