# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, stress: long and repeated runs that find what a single request cannot.

Test spec: TS-WIRE-STRS-001, 002, 008, 009, 012.

All five are ``# Run: nightly``: they take minutes to an hour and the soak and the fuzz are driven
by a seed, which the test records (``record_property("seed", ...)``) so that a failure replays.
``SOAK_DURATION_S`` and ``FUZZ_COUNT`` are program placeholders (``utils/params.py``).
"""

from __future__ import annotations

import random

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import MANUF_CONFIG_VALID, read_channel_list, read_obmf_version
from utils.obmf.configuration import (
    SERIAL_19200,
    read_channel_state,
    read_configuration,
    read_runtime_config_applied,
    store_configuration,
)
from utils.obmf.discovery import read_config_status, read_device_id, read_vendor_id
from utils.obmf.faults import Reset, reset_device_by
from utils.obmf.lock import lock_every_channel
from utils.obmf.multichannel import (
    DataChannel,
    DataChannels,
    apply_uncommitted_change,
    read_state,
    send_valid_requests,
)
from utils.obmf.traffic import fuzz, reconnect, soak
from utils.params import CYCLE_COUNT, FUZZ_COUNT, SILENCE_WINDOW_S
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")
LOCK_GATES = ("manufacturing_mode", "manufacturing_lock_allowed", "unlocked_device")


def new_seed() -> int:
    """A seed that a failing run reports, so that the same run can be played again."""
    return random.SystemRandom().randrange(2**32)


def discovery_snapshot(link: WireInterface) -> tuple:
    """What a Device reports about itself and does not change: the USB descriptors, the version,
    the vendor and device ids and the channel table."""
    return (
        link.device_descriptor(),
        link.configuration_descriptors(),
        read_obmf_version(link),
        read_vendor_id(link),
        read_device_id(link),
        tuple(read_channel_list(link)),
    )


# TS-WIRE-STRS-001  Long-duration soak  [Mandatory]
# Covers: STRS-001
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_long_duration_soak(
    link: WireInterface,
    channels: DataChannels,
    soak_duration_s: float,
    check: Checks,
    record_property,
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.
    seed = new_seed()
    record_property("seed", seed)

    # Steps
    # 1. Read the EEPROM, the channel table and every configuration as the baseline.
    baseline = read_state(link, channels)

    # 2. For SOAK_DURATION, repeat in seeded random order: one request on every channel at once;
    #    a run of back-to-back requests on one channel; a maximum-size request on every channel;
    #    a Channel 0 read of the identity registers. Record the seed.
    result = soak(link, channels, seconds=soak_duration_s, seed=seed)
    leftover = link.bulk_in_messages(SILENCE_WINDOW_S)

    # 3. Read the same state again.
    final = read_state(link, channels)

    # Checks
    check.equal(
        "STRS-001", result.mismatches, [], f"responses that differ from the request (seed {seed})"
    )
    check.equal(
        "STRS-001", final.differences_from(baseline), [], "state that changed during the soak"
    )
    check.equal("STRS-001", final.unhealthy_channels(), [], "channels with HEALTH_STATUS not 1")
    check.equal("STRS-001", len(leftover), 0, "messages on Bulk IN after the last request")


# TS-WIRE-STRS-002  Hotplug cycling  [Mandatory]
# Covers: STRS-002
# Needs: usb-host, power-cycle
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_hotplug_cycling(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. The bench
    #   can switch the port power, or, on the simulator, issue a bus reset (``reconnect``).
    problems: list[str] = []
    silent_after_reconnect: list[int] = []

    # Steps
    # 1. Read the device and configuration descriptors and run a full Channel 0 discovery as the
    #    first pass.
    first_pass = discovery_snapshot(link)

    # 2. For CYCLE_COUNT cycles power the port off and on, or issue a USB bus reset. In some
    #    cycles leave a response unread on Bulk IN before it.
    for cycle in range(CYCLE_COUNT):
        reconnect(link, leave_response_unread=cycle % 2 == 1)

        # 3. After each reconnect read the descriptors, run a full discovery and read Bulk IN for
        #    the silence window.
        if discovery_snapshot(link) != first_pass:
            problems.append(
                f"cycle {cycle}: descriptors or discovery data differ from the first pass"
            )
        silent_after_reconnect.append(len(link.bulk_in_messages(SILENCE_WINDOW_S)))

    # Checks
    check.equal("STRS-002", problems, [], "cycles whose descriptors or discovery data differ")
    check.equal(
        "STRS-002",
        silent_after_reconnect,
        [0] * CYCLE_COUNT,
        "messages on Bulk IN after each reconnect",
    )


# TS-WIRE-STRS-008  Channel enable cycling  [Mandatory]
# Covers: STRS-010
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_channel_enable_cycling(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.
    wrong_statuses: list[str] = []

    # Steps
    # 1. Read every configuration and the EEPROM.
    before = read_state(link, channels)

    # 2. For CYCLE_COUNT cycles take each of GPIO, I2C Controller and Serial in turn: disable it,
    #    enable it, and send one valid request.
    for cycle in range(CYCLE_COUNT):
        for which in DataChannel:
            channels.disable(link, which)
            channels.enable(link, which)
            answer = send_valid_requests(link, channels, only=which)[which]
            if answer.status != 0x00:
                wrong_statuses.append(f"cycle {cycle} {which.value}: status {answer.status:#04x}")

    # 3. Read every configuration and the EEPROM again.
    after = read_state(link, channels)

    # Checks
    check.equal("STRS-010", wrong_statuses, [], "requests that did not return status 0x00")
    check.equal("STRS-010", after.differences_from(before), [], "state that changed in the cycles")
    check.equal(
        "STRS-010",
        channels.read_memory(link, 0, len(channels.memory_shadow())),
        channels.memory_shadow(),
        "the EEPROM against the shadow of every write",
    )


# TS-WIRE-STRS-009  Power cycling  [Mandatory when present]
# Covers: STRS-003
# Needs: usb-host, power-cycle
# Run: nightly
# Gate: Option: Manufacturing Mode, with a runtime configuration to leave uncommitted.
@pytest.mark.slow
@pytest.mark.requires(*LOCK_GATES, "runtime_config_supported")
def test_power_cycling(
    link: WireInterface, channels: DataChannels, power_switch: PowerSwitch, check: Checks
):
    # Setup
    #   The Device supports Manufacturing Mode and is not locked. Locking is permanent, so the
    #   Device is one that may be locked for good. The bench can power cycle it.
    serial = channels.serial

    # Steps
    # 1. Commit a non-default Serial configuration with the manufacturing lock. Apply an
    #    uncommitted runtime change to another channel.
    store_configuration(link, serial, SERIAL_19200)
    lock_every_channel(link)
    committed = read_configuration(link, serial)
    apply_uncommitted_change(link, channels, DataChannel.I2C)
    baseline = discovery_snapshot(link)
    problems: list[str] = []
    runtime_before = read_configuration(link, channels.i2c)

    # 2. For CYCLE_COUNT cycles power cycle the Device and run a full Channel 0 discovery.
    for cycle in range(CYCLE_COUNT):
        reset_device_by(Reset.POWER_CYCLE, link, power_switch)
        snapshot = discovery_snapshot(link)

        # 3. Read both configurations and CONFIG_STATUS, then apply a new uncommitted runtime
        #    change.
        config_status = read_config_status(link)
        if snapshot != baseline:
            problems.append(f"cycle {cycle}: discovery data differs from the baseline")
        if read_configuration(link, serial) != committed:
            problems.append(f"cycle {cycle}: the committed Serial configuration changed")
        if not read_channel_state(link, serial).configuration_locked:
            problems.append(f"cycle {cycle}: CONFIGURATION_LOCKED reads 0")
        if read_configuration(link, channels.i2c) == runtime_before:
            problems.append(f"cycle {cycle}: the uncommitted change survived")
        if config_status & MANUF_CONFIG_VALID == 0 or read_runtime_config_applied(link):
            problems.append(
                f"cycle {cycle}: MANUF_CONFIG_VALID is 0 or RUNTIME_CONFIG_APPLIED is 1"
            )
        apply_uncommitted_change(link, channels, DataChannel.I2C)
        runtime_before = read_configuration(link, channels.i2c)

    # Checks
    check.equal(
        "STRS-003", problems, [], "cycles where the Device kept more or less than it should"
    )


# TS-WIRE-STRS-012  Packet fuzz soak  [Optional]
# Covers: STRS-004
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_packet_fuzz_soak(
    link: WireInterface, channels: DataChannels, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.
    seed = new_seed()
    record_property("seed", seed)

    # Steps
    # 1. Read every configuration.
    before = read_state(link, channels)

    # 2. For FUZZ_COUNT iterations send 1 to 8 random frames: any channel number, random header
    #    bytes and Size, and Channel 0 transaction types except writes and Long Reads. Record the
    #    seed.
    # 3. After each iteration send a valid Channel 0 identity read and one valid request on a data
    #    channel.
    problems = fuzz(link, channels, iterations=FUZZ_COUNT, seed=seed)

    # 4. Read every configuration again.
    after = read_state(link, channels)

    # Checks
    check.equal(
        "STRS-004", problems, [], f"failed valid requests and malformed responses (seed {seed})"
    )
    check.equal("STRS-004", after.differences_from(before), [], "configurations that changed")
