# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, security: one channel's abuse, or a refused access, must not reach another channel.

Test spec: TS-WIRE-SEC-002, 003, 008.

OBMF-ICP 1.0.0 gives no isolation requirement of its own.  The rows these cases cover are Program
requirements, derived from the hub design: a hub has several users on one USB interface, so one
user must not be able to disturb another (requirement inventory, category SEC).
"""

from __future__ import annotations

import time
from statistics import median

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.channel0 import OBMF_VER, OBMF_VER_BYTES
from utils.obmf.errors import ObmfError
from utils.obmf.gpio_commands import send_get_values, send_set_values
from utils.obmf.isolation import claimed_pads, unowned_pad
from utils.obmf.messages import RESPONSE_WAIT_S, Status, frame, parse_message, short_read
from utils.obmf.multichannel import DataChannel, DataChannels, read_state, send_valid_requests
from utils.obmf.traffic import BURST_DRAIN_WINDOW_S, RESERVED_COMMAND, send_malformed_burst
from utils.params import ROUND_COUNT, SAMPLE_COUNT, SILENCE_WINDOW_S
from utils.usb.usb import WireInterface

FRAMES_PER_BURST = 10
SLOWDOWN_LIMIT = 5  # times the idle median (SEC-008)
PAD_CLAIMED = 0x40  # GPIO status: the index is not usable by this channel
ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")


# TS-WIRE-SEC-002  Channel isolation under a malformed flood  [Mandatory]
# Covers: SEC-001
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_channel_isolation_under_a_malformed_flood(
    link: WireInterface, channels: DataChannels, check: Checks
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.
    # Steps
    # 1. Read the configuration of every channel and the EEPROM.
    before = read_state(link, channels)
    wrong_answers: list[str] = []

    # 2. For each of GPIO, I2C Controller and Serial in turn, send ROUND_COUNT bursts of 10
    #    frames, each with a reserved command value or a Size above MAX_REQUEST_PAYLOAD_SIZE.
    for target in DataChannel:
        for burst in range(ROUND_COUNT):
            send_malformed_burst(link, channels, target, FRAMES_PER_BURST)

            # 3. After every burst send a Channel 0 Short Read of the identity registers and one
            #    valid request on each other channel.
            answers = send_valid_requests(link, channels, skipping=target)
            wrong_answers += [
                f"{target.value} burst {burst}: {which} status {answer.status:#04x}"
                for which, answer in answers.items()
                if answer.status != 0x00
            ]

    leftover = link.bulk_in_messages(SILENCE_WINDOW_S)

    # 4. Read the configuration of every channel and the EEPROM again.
    after = read_state(link, channels)

    # Checks
    check.equal("SEC-001", wrong_answers, [], "valid requests that did not return status 0x00")
    check.equal(
        "SEC-001", after.differences_from(before), [], "configurations that changed in the flood"
    )
    check.equal(
        "SEC-001",
        channels.read_memory(link, 0, len(channels.memory_shadow())),
        channels.memory_shadow(),
        "the EEPROM against the shadow of every write",
    )
    check.equal("SEC-001", len(leftover), 0, "messages on Bulk IN after the last burst")


def version_read_times(link: WireInterface, target: int | None, samples: int) -> list[float]:
    """Measure Channel 0 within each burst, before draining the other channel's replies."""
    read = short_read(OBMF_VER, len(OBMF_VER_BYTES))
    expected = b"\x00\x00" + OBMF_VER_BYTES  # Short Read header and version (Table 5)
    malformed = frame(target, bytes([RESERVED_COMMAND, 0, 0, 0])) if target is not None else None
    times = []
    for _ in range(samples):
        if malformed:
            link.send_message(malformed)
        started = time.monotonic()
        link.send_message(read)
        if malformed:
            link.send_message(malformed)

        # Replies from different channels may be interleaved. Only a valid OBMF_VER
        # response ends this sample; other traffic must not restart the deadline.
        deadline = started + RESPONSE_WAIT_S
        while (remaining := deadline - time.monotonic()) > 0:
            bulk = link.read_message(remaining)
            reply = parse_message(bulk.data)
            if not reply.rq_resp:
                link.passed_over.append(bulk)
                continue
            if reply.channel == target:
                continue
            if (
                reply.channel != 0
                or reply.status != Status.SUCCESS
                or reply.size != len(expected)
                or reply.payload != expected
            ):
                raise ObmfError(f"SEC-008: expected OBMF_VER, received {reply.raw.hex(' ')}")
            times.append(bulk.packets[0].timestamp_s - started)
            break
        else:
            raise ObmfError("SEC-008: no OBMF_VER response before the deadline")

    if malformed:
        for bulk in link.bulk_in_messages(BURST_DRAIN_WINDOW_S):
            reply = parse_message(bulk.data)
            if not reply.rq_resp:
                link.passed_over.append(bulk)
            elif reply.channel != target:
                raise ObmfError(f"SEC-008: unexpected trailing response {reply.raw.hex(' ')}")
    return times


# TS-WIRE-SEC-003  Channel abuse does not slow other channels  [Mandatory]
# Covers: SEC-008
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_channel_abuse_does_not_slow_other_channels(
    link: WireInterface, channels: DataChannels, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration.

    # Steps
    # 1. With the link idle, send SAMPLE_COUNT Channel 0 Short Reads of OBMF_VER, each after the
    #    previous response, and record the median round trip.
    idle_times = version_read_times(link, None, SAMPLE_COUNT)
    idle = median(idle_times)
    record_property("median_idle_s", idle)
    record_property("samples_idle_s", idle_times)

    # 2. For each of GPIO, I2C Controller and Serial in turn, send bursts of malformed requests
    #    to that channel and repeat step 1 during the bursts.
    during_abuse = {}
    for target in DataChannel:
        times = version_read_times(link, channels.number_of(target), SAMPLE_COUNT)
        during_abuse[target] = median(times)
        record_property(f"median_during_{target.value}_abuse_s", during_abuse[target])
        record_property(f"samples_during_{target.value}_abuse_s", times)

    # Checks
    for target, measured in during_abuse.items():
        check.at_most(
            "SEC-008",
            measured,
            SLOWDOWN_LIMIT * idle,
            f"median round trip during {target.value} abuse, seconds (idle median {idle:.6f})",
        )


# TS-WIRE-SEC-008  Refused access leaves the owning channel unchanged  [Mandatory when present]
# Covers: SEC-009
# Needs: usb-host
# Gate: Profile: hub node with shared pads. The device config lists the claimed pads
# (``claimed_pads``); a Device without the profile skips.
@pytest.mark.requires("gpio_channel")
def test_refused_access_leaves_the_owning_channel_unchanged(
    link: WireInterface, channels: DataChannels, device: DeviceConfig, check: Checks
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. Pads 10 to
    #   13 are claimed by other enabled channels (hub-node profile).
    claimed = claimed_pads(device)
    if not claimed:
        pytest.skip("the device config lists no pad claimed by another channel")
    refused: dict[int, tuple[int, int]] = {}

    # Steps
    # 1. Read CHANNEL_STATUS and CHANNEL_SPECIFIC_STATUS of the owning channels.
    before = read_state(link, channels)

    # 2. For each claimed pad, send GPIO Get Values and Set Values.
    for pad in claimed:
        get = send_get_values(link, channels.gpio, [pad.index])
        set_ = send_set_values(link, channels.gpio, [(pad.index, 1)])
        refused[pad.index] = (get.status, set_.status)

    # 3. Read the same registers again, send a data request on each owning channel and send a
    #    request for an unowned pad.
    after = read_state(link, channels)
    owners = {pad.owner for pad in claimed}
    data_requests = [
        send_valid_requests(link, channels, only=owner)[owner].status for owner in owners
    ]
    free_pad = send_get_values(link, channels.gpio, [unowned_pad(link, channels, device)])

    # Checks
    check.equal(
        "SEC-009",
        refused,
        {pad.index: (PAD_CLAIMED, PAD_CLAIMED) for pad in claimed},
        "(Get Values status, Set Values status) of each claimed pad",
    )
    check.equal(
        "SEC-009", after.differences_from(before), [], "status bytes of the owning channels"
    )
    check.equal("SEC-009", data_requests, [0x00] * len(owners), "status of a data request")
    check.equal("SEC-009", free_pad.status, 0x00, "status for the unowned pad")
