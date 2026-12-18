# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``utils/uart/tty.py``: echo timing and descriptor cleanup.

A regular file stands in for a tty that the driver removed or that was never one: ``tcgetattr``
on it raises ``termios.error`` (ENOTTY), which is not an ``OSError``.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from utils.params import RESPONSE_BOUND_S
from utils.uart import tty
from utils.uart.tty import TtyReader


@pytest.mark.parametrize(
    "expected, received, wait",
    [
        (None, b"abc", tty.SILENCE_S),
        (3, b"ab", tty.SILENCE_S),
        (3, b"abc", RESPONSE_BOUND_S),
        (3, b"abcd", RESPONSE_BOUND_S),
    ],
)
def test_only_complete_echoes_finish_early(monkeypatch, expected, received, wait):
    clock = Mock()
    clock.monotonic.return_value = 0.0

    def advance(seconds: float) -> None:
        clock.monotonic.return_value += seconds

    clock.sleep.side_effect = advance
    monkeypatch.setattr(tty, "time", clock)
    reader = TtyReader("loopback")
    reader._received.extend(received)
    assert reader.read_until_silent(expected_bytes=expected) == received
    assert clock.monotonic() == pytest.approx(wait)


def test_late_duplicate_is_returned_without_extending_the_guard(monkeypatch):
    clock = Mock()
    clock.monotonic.return_value = 0.0
    monkeypatch.setattr(tty, "time", clock)
    reader = TtyReader("loopback")
    reader._received.extend(b"abc")

    def advance(seconds: float) -> None:
        assert 0 < seconds <= tty.READ_POLL_S
        now = clock.monotonic()
        clock.monotonic.return_value += seconds
        if now < 0.2 <= clock.monotonic():
            reader._received.extend(b"abc")
            reader._last_data = clock.monotonic()

    clock.sleep.side_effect = advance
    assert reader.read_until_silent(expected_bytes=3) == b"abcabc"
    assert clock.monotonic() == pytest.approx(RESPONSE_BOUND_S)


@pytest.fixture
def opened_descriptors(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every descriptor ``os.open`` hands out while the test runs."""
    opened: list[int] = []
    real_open = os.open

    def recording_open(*arguments, **keywords) -> int:
        descriptor = real_open(*arguments, **keywords)
        opened.append(descriptor)
        return descriptor

    monkeypatch.setattr(os, "open", recording_open)
    return opened


def assert_closed(descriptor: int) -> None:
    with pytest.raises(OSError):  # EBADF
        os.fstat(descriptor)


@pytest.fixture
def not_a_tty(tmp_path: Path) -> str:
    path = tmp_path / "ttyOBMF0"
    path.write_text("")
    return str(path)


def test_opening_a_path_that_is_not_a_tty_raises_oserror_and_closes_it(
    not_a_tty: str, opened_descriptors: list[int]
) -> None:
    with pytest.raises(OSError, match="ttyOBMF0"):
        tty._open_raw(not_a_tty, os.O_RDONLY)

    [descriptor] = opened_descriptors
    assert_closed(descriptor)


def test_a_reader_on_a_path_that_is_not_a_tty_raises_oserror_and_closes_it(
    not_a_tty: str, opened_descriptors: list[int]
) -> None:
    with pytest.raises(OSError, match="ttyOBMF0"):
        with TtyReader(not_a_tty):
            pytest.fail("the block must not run when the reader could not start")

    [descriptor] = opened_descriptors
    assert_closed(descriptor)
