# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The exit status of a libgpiod tool that runs until the test stops it (``gpioset``, ``gpiomon``).

Run with a Python process in place of the tool, so no gpiochip is needed.  The tools have no
"ready" message, so every start waits ``STARTUP_S``; the tests shorten it.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator

import pytest
from utils.gpio import tools
from utils.gpio.tools import _Running

# ``-S`` skips the ``site`` import, so the stand-in starts (and exits) quickly.
SLEEP_FOR_A_MINUTE = [sys.executable, "-S", "-c", "import time; time.sleep(60)"]
EXIT_WITH_3 = [sys.executable, "-S", "-c", "raise SystemExit(3)"]
REFUSE_WITH_A_REASON = [
    sys.executable,
    "-S",
    "-c",
    "import sys; sys.stderr.write('line busy\\n'); raise SystemExit(1)",
]
EXIT_WAIT_S = 5.0  # a bound for a loaded host, not a delay every run pays


@pytest.fixture(autouse=True)
def quick_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "STARTUP_S", 0.2)


@pytest.fixture
def start() -> Iterator:
    """Starts a stand-in tool; every one that was started is stopped, whatever the test did."""
    started: list[_Running] = []

    def start_tool(arguments: list[str]) -> _Running:
        run = _Running(arguments)
        started.append(run)
        return run

    yield start_tool
    for run in started:
        run.stop()


def wait_for_exit(run: _Running) -> None:
    deadline = time.monotonic() + EXIT_WAIT_S
    while run.exit_status is None and time.monotonic() < deadline:
        time.sleep(0.02)


def test_a_tool_that_ends_on_the_stop_signal_succeeded(start) -> None:
    run = start(SLEEP_FOR_A_MINUTE)
    assert run.exit_status is None
    assert run.stop() == 0


def test_stopping_twice_gives_the_same_status(start) -> None:
    run = start(SLEEP_FOR_A_MINUTE)
    assert run.stop() == 0
    assert run.stop() == 0


def test_a_tool_that_exited_by_itself_keeps_its_status(start) -> None:
    run = start(EXIT_WITH_3)
    wait_for_exit(run)
    assert run.exit_status == 3
    assert run.stop() == 3


def test_the_reason_a_tool_gave_for_exiting_is_kept(start) -> None:
    run = start(REFUSE_WITH_A_REASON)
    wait_for_exit(run)
    assert run.error_output() == ["line busy"]


def test_stopping_closes_the_pipes_of_the_tool(start) -> None:
    run = start(SLEEP_FOR_A_MINUTE)
    run.stop()
    assert (run._process.stdout.closed, run._process.stderr.closed) == (True, True)
