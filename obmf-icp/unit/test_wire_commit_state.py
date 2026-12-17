# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``what_is_committed`` names what an earlier commit left on the Device."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from utils.obmf import commit_state
from utils.obmf.channel0 import CONFIGURATION_LOCKED, MANUF_CONFIG_VALID


def device_with(monkeypatch: pytest.MonkeyPatch, status: int, locked_channels: set[int]) -> None:
    channels = [SimpleNamespace(number=number) for number in (1, 2, 3)]
    monkeypatch.setattr(commit_state, "read_config_status", lambda link: status)
    monkeypatch.setattr(commit_state, "read_channel_list", lambda link: channels)
    monkeypatch.setattr(
        commit_state,
        "read_channel_state",
        lambda link, channel: SimpleNamespace(
            configuration_locked=channel.number in locked_channels
        ),
    )


def test_a_fresh_device_has_nothing_committed(monkeypatch: pytest.MonkeyPatch) -> None:
    device_with(monkeypatch, status=0, locked_channels=set())

    assert commit_state.what_is_committed(link=None) == []


def test_one_locked_channel_is_named_although_the_device_is_not_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_with(monkeypatch, status=0, locked_channels={2})

    assert commit_state.what_is_committed(link=None) == ["channel 2 is locked"]


def test_every_kind_of_commit_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    device_with(monkeypatch, status=MANUF_CONFIG_VALID | CONFIGURATION_LOCKED, locked_channels={1})

    assert commit_state.what_is_committed(link=None) == [
        "MANUF_CONFIG_VALID is 1",
        "Channel 0 is locked",
        "channel 1 is locked",
    ]
