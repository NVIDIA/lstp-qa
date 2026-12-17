# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Device requests that ``send_request`` passed over are found before the link is read again."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from utils.obmf import device_requests
from utils.obmf.messages import parse_message

REQUEST, RESPONSE = 0x00, 0x80


def frame(channel: int, rq_resp: int, payload: bytes = b"\x04") -> bytes:
    """A message: channel, RqResp and status, 2-byte Size, payload."""
    return bytes([channel, rq_resp]) + len(payload).to_bytes(2, "little") + payload


def link_with(*messages: bytes) -> SimpleNamespace:
    return SimpleNamespace(passed_over=[SimpleNamespace(data=raw) for raw in messages])


def test_requests_on_the_channel_are_taken_and_the_rest_is_kept() -> None:
    link = link_with(frame(1, REQUEST), frame(2, REQUEST), frame(1, RESPONSE))

    taken = device_requests.take_passed_over_requests(link, channel=1)

    assert [message.channel for message in taken] == [1]
    assert [parse_message(item.data).channel for item in link.passed_over] == [2, 1]
    assert all(parse_message(item.data).rq_resp == 1 for item in link.passed_over[1:])


def test_a_passed_over_request_is_returned_without_reading_the_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def must_not_read(link: object, window_s: float) -> list:
        raise AssertionError("the link was read although a request had been passed over")

    monkeypatch.setattr(device_requests, "device_requests_within", must_not_read)
    link = link_with(frame(1, REQUEST))

    found = device_requests.device_requests_on_channel(link, channel=1, window_s=5.0)

    assert [message.channel for message in found] == [1]
    assert link.passed_over == []


def test_the_link_is_read_when_nothing_was_passed_over_and_other_channels_are_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arrived = [parse_message(frame(1, REQUEST)), parse_message(frame(2, REQUEST))]
    monkeypatch.setattr(device_requests, "device_requests_within", lambda link, window: arrived)

    found = device_requests.device_requests_on_channel(link_with(), channel=2, window_s=0.1)

    assert [message.channel for message in found] == [2]
