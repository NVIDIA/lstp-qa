# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``read_only_register_fields`` (``utils/obmf/discovery.py``): what TS-WIRE-DISC-016 writes over.

Errata 1 issue 7: CONFIG_STATUS is read-only. CONFIG_CONTROL holds the global commit trigger
and must not be touched, even as part of a write to a neighbouring register.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from simulator.bench import SimulatorBench
from utils.obmf.channel0 import CONFIG_CONTROL, CONFIG_STATUS, MANUF_CONFIG_LOCKED
from utils.obmf.configuration import select_channel0_for_commit, select_for_commit
from utils.obmf.discovery import read_channel_headers, read_config_status, read_only_register_fields
from utils.obmf.messages import send_request, short_write
from utils.usb.usb import WireInterface


@pytest.fixture
def link() -> Iterator[WireInterface]:
    with SimulatorBench().open() as wire_interface:
        yield wire_interface


def test_the_list_covers_status_but_not_control(link: WireInterface) -> None:
    fields = read_only_register_fields(read_channel_headers(link))

    written = {address + offset for address, size in fields.values() for offset in range(size)}

    assert fields["CONFIG_STATUS"] == (CONFIG_STATUS, 2)
    assert written.isdisjoint({CONFIG_CONTROL, CONFIG_CONTROL + 1})


def test_writing_over_the_list_does_not_commit_selected_channels(link: WireInterface) -> None:
    channels = read_channel_headers(link)
    select_for_commit(link, channels)
    select_channel0_for_commit(link)
    fields = read_only_register_fields(channels)
    before = read_config_status(link)

    for address, size in fields.values():
        send_request(link, short_write(address, b"\xff" * size))

    assert not before & MANUF_CONFIG_LOCKED
    assert read_config_status(link) == before


def test_every_channel_of_the_list_is_named(link: WireInterface) -> None:
    channels = read_channel_headers(link)

    fields = read_only_register_fields(channels)

    for channel in channels:
        assert f"CHANNEL_STATUS of channel {channel.number}" in fields
        assert f"CHANNEL_OFFSET {channel.entry}" in fields
