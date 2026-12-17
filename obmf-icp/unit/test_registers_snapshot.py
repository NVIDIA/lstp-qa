# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``snapshot_registers`` (``utils/obmf/registers.py``) against the simulator.

A snapshot is compared with a later one to show that a request changed nothing.  The first read
of CHANNEL_STATUS clears CHANNEL_RESET_DONE, so a test acknowledges earlier resets first and a
reset that the request itself causes stays visible as a difference.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from simulator.bench import SimulatorBench
from utils.checks import Checks
from utils.obmf.channel0 import (
    ChannelInfo,
    CONTROL_ENABLE,
    STATUS_RESET_DONE,
    ERRATA1_HEADER,
    enable_channel,
    read_channel_list,
    read_register,
    write_register,
)
from utils.obmf.discovery import read_channel_headers
from utils.obmf.registers import acknowledge_channel_resets, snapshot_registers
from utils.usb.usb import WireInterface
from wire.disc.test_channel_state import test_read_only_registers_ignore_writes

CONTROL_RESET = 1 << 1  # CHANNEL_CONTROL bit 1: reset the channel


@pytest.fixture
def link() -> Iterator[WireInterface]:
    with SimulatorBench().open() as wire_interface:
        yield wire_interface


def reset_channel(link: WireInterface, channel: ChannelInfo) -> None:
    control = channel.base + ERRATA1_HEADER.control
    write_register(link, control, bytes([CONTROL_ENABLE | CONTROL_RESET]))


def test_two_snapshots_after_an_acknowledged_channel_reset_are_equal(link: WireInterface) -> None:
    channel = read_channel_list(link)[0]
    reset_channel(link, channel)

    acknowledge_channel_resets(link, [channel])
    first = snapshot_registers(link, [channel])
    second = snapshot_registers(link, [channel])

    assert first == second


def test_a_reset_that_the_request_causes_shows_as_a_difference(link: WireInterface) -> None:
    channel = read_channel_list(link)[0]
    acknowledge_channel_resets(link, [channel])
    before = snapshot_registers(link, [channel])

    reset_channel(link, channel)
    after = snapshot_registers(link, [channel])

    assert after != before


def test_the_reset_is_pending_until_the_first_read_of_the_status(link: WireInterface) -> None:
    # Without this the tests above would pass for a Device that never sets CHANNEL_RESET_DONE.
    channel = read_channel_list(link)[0]
    reset_channel(link, channel)

    status_before_the_snapshots = read_register(link, channel.base + ERRATA1_HEADER.status, 1)[0]

    assert status_before_the_snapshots & STATUS_RESET_DONE


def test_a_snapshot_still_shows_a_change_of_the_channel(link: WireInterface) -> None:
    channel = read_channel_list(link)[0]  # the simulated hub boots with its channels disabled
    before = snapshot_registers(link, [channel])

    enable_channel(link, channel)
    after = snapshot_registers(link, [channel])

    assert after != before


def test_a_channel_header_converts_to_the_entry_of_the_channel_list(link: WireInterface) -> None:
    listed = read_channel_list(link)

    from_headers = [header.info() for header in read_channel_headers(link)]

    assert from_headers == listed


def test_read_only_registers_test_reports_no_change_after_a_channel_reset(
    link: WireInterface,
) -> None:
    for channel in read_channel_list(link):
        reset_channel(link, channel)
    check = Checks()

    test_read_only_registers_ignore_writes(link, check)

    assert not [result for result in check.results if not result.ok]
