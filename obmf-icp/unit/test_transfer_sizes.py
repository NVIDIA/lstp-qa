# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The stimulus that the wire and manual cases share (``utils/obmf/transfer_sizes.py``).

The wire case runs it at the current speed, the manual case at each claimed speed; both need it to
send the messages the cases describe and to hand back what came of them.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from simulator.bench import SimulatorBench
from utils.obmf.messages import Status
from utils.obmf.transfer_sizes import (
    exercise_advertised_sizes,
    observe_response_endings,
    response_sizes,
)
from utils.usb.usb import Speed, WireInterface


@pytest.fixture(params=[Speed.HIGH, Speed.FULL])
def link(request: pytest.FixtureRequest) -> Iterator[WireInterface]:
    with SimulatorBench().open(request.param) as wire_interface:
        yield wire_interface


def test_the_response_sizes_straddle_one_and_two_packets() -> None:
    assert response_sizes(64) == [63, 64, 65, 127, 128, 129]


def test_every_response_size_that_fits_is_observed(link: WireInterface) -> None:
    largest = link.functional().w_max_rd_transfer_size
    expected = [size for size in response_sizes(link.max_packet_size) if size <= largest]

    endings = observe_response_endings(link)

    assert [ending.response_size for ending in endings] == expected


def test_a_response_of_whole_packets_ends_with_one_zero_length_packet(link: WireInterface) -> None:
    for ending in observe_response_endings(link):
        if ending.is_exact_multiple:
            assert (len(ending.message.data), ending.message.ended_by_zlp, ending.zlps) == (
                ending.response_size,
                True,
                1,
            )
        else:
            assert ending.zlps == 0
        assert ending.after == []


def test_nothing_is_observed_when_no_length_fits_below_the_advertised_size(
    link: WireInterface, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = replace(link.functional(), w_max_rd_transfer_size=link.max_packet_size - 2)
    monkeypatch.setattr(link, "functional", lambda: small)

    assert observe_response_endings(link) == []


def test_messages_of_the_advertised_size_are_written_and_read(link: WireInterface) -> None:
    functional = link.functional()

    writes, reads = exercise_advertised_sizes(link)

    assert [write.size for write in writes] == [
        functional.w_max_wr_transfer_size,
        functional.w_max_wr_transfer_size - 1,
    ]
    assert [read.size for read in reads] == [
        functional.w_max_rd_transfer_size,
        functional.w_max_rd_transfer_size - 1,
    ]
    assert all(write.response.status == Status.SUCCESS for write in writes)
    assert all(write.read_back == write.written for write in writes)
    assert all(read.response.status == Status.SUCCESS for read in reads)
    assert all(len(read.response.raw) == read.size for read in reads)
    assert all(read.response.data.startswith(read.expected) for read in reads)
