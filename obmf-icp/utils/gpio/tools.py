# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The libgpiod command line tools, as a test calls them: ``gpioinfo``, ``gpioget``, ``gpioset``
and ``gpiomon``, in libgpiod 1.x (Debian bookworm) or 2.x (Debian trixie, current Raspberry Pi OS).

A GPIO driver test does what a user does: it runs a tool and reads what the tool prints and how it
exits.  These wrappers run the tool and parse its output, nothing more, so the test shows the
commands it stands for.  A line is named by its name, as the user would; the name comes from
GPIO_NAME of the Device (``lines.py``).  Both versions accept offsets, so each wrapper looks the
name up in the ``gpioinfo`` listing of the chip first.

The two versions differ in their arguments and in what they print.  ``libgpiod.py`` knows how:
it finds the version of the host and gives the command and the parser, and nothing in this module
or in a test looks at the version.

``gpioset`` and ``gpiomon`` run until they are stopped, and a test has to look at the pad or send
a stimulus while they run, so those two are context managers.  Leaving the block stops the tool
(SIGTERM) and keeps its exit status.

``gpiomon`` is also how a test makes the driver arm an interrupt: libgpiod asks the kernel for
edge detection, and the driver answers with Set Interrupt Config.  Only edge modes can be reached
(3 rising, 4 falling, 5 both): gpiolib has no level-triggered interrupt.

The tools need a Linux host with libgpiod installed (a test is skipped when one is missing).
libgpiod 1.x has no debounce option, so the debounce test skips there.
"""

from __future__ import annotations

import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

import pytest

from utils.gpio.libgpiod import Edge, LineInfo, Libgpiod, libgpiod

TOOL_TIMEOUT_S = 5.0  # a tool that returns by itself (gpioinfo, gpioget) must do so in this time
STARTUP_S = 0.3  # time a long-running tool gets to request its lines before the test goes on
STOP_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class GetResult:
    """What ``gpioget`` printed and how it exited."""

    values: list[int]  # one per requested line, in the order they were named
    exit_status: int


def run_tool(arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run a libgpiod tool to completion.  Skips the test when the tool is not installed."""
    if shutil.which(arguments[0]) is None:
        pytest.skip(f"{arguments[0]} is not installed (libgpiod tools)")
    return subprocess.run(
        arguments, capture_output=True, text=True, timeout=TOOL_TIMEOUT_S, check=False
    )


def parse_gpioget(output: str) -> list[int]:
    """The levels ``gpioget`` printed, in the order of the lines it was given: ``1 0``.

    The 2.x form ``"name"=active`` is read as well.
    """
    levels = []
    for token in output.split():
        value = token.rsplit("=", 1)[-1]
        levels.append({"active": 1, "inactive": 0}.get(value, value))
    return [int(level) for level in levels]


def gpioinfo(chip: str) -> list[LineInfo]:
    """Run ``gpioinfo`` on the chip and list its lines in offset order."""
    gpiod = libgpiod()
    result = run_tool(gpiod.info_command(chip))
    if result.returncode != 0:
        pytest.fail(f"gpioinfo {chip} exited {result.returncode}: {result.stderr.strip()}")
    lines = gpiod.parse_info(result.stdout)
    if not lines:
        pytest.fail(
            f"gpioinfo {chip} printed nothing that reads as a libgpiod {gpiod.major}.x listing "
            f"(set OBMF_LIBGPIOD if the version was guessed wrong): {result.stdout!r}"
        )
    return lines


def offsets_of(chip: str, names: Sequence[str]) -> list[int]:
    """The offsets of the named lines, as ``gpioinfo`` lists them."""
    offset_of = {line.name: line.offset for line in gpioinfo(chip) if line.name}
    unknown = [name for name in names if name not in offset_of]
    if unknown:
        pytest.fail(f"{chip} has no line named {', '.join(unknown)} in its gpioinfo listing")
    return [offset_of[name] for name in names]


def gpioget(chip: str, lines: Sequence[str], *, bias: str | None = None) -> GetResult:
    """Run ``gpioget`` for the named lines; ``bias``: ``pull-up``, ``pull-down``, ``disabled``."""
    offsets = offsets_of(chip, lines)
    result = run_tool(libgpiod().get_command(chip, offsets, bias))
    values = parse_gpioget(result.stdout) if result.returncode == 0 else []
    return GetResult(values=values, exit_status=result.returncode)


class _Running:
    """A tool that runs until it is stopped, with its output collected line by line."""

    def __init__(self, arguments: Sequence[str], *, line_buffered: bool = False) -> None:
        if shutil.which(arguments[0]) is None:
            pytest.skip(f"{arguments[0]} is not installed (libgpiod tools)")
        if line_buffered and shutil.which("stdbuf"):
            # A tool that prints to a pipe buffers its output; the test reads it while it runs.
            arguments = ["stdbuf", "-oL", *arguments]
        self._process = subprocess.Popen(
            arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1
        )
        self._sent_sigterm = False  # ``stop`` ended the tool with SIGTERM
        self._lines: list[str] = []
        self._errors: list[str] = []
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._collect_output, daemon=True)
        self._reader.start()
        # stderr is read too: the tool's reason for refusing a line ("line busy", "invalid
        # argument") would be lost otherwise, and a tool that writes a lot to a pipe nobody reads
        # blocks.
        self._error_reader = threading.Thread(target=self._collect_errors, daemon=True)
        self._error_reader.start()
        time.sleep(STARTUP_S)  # the tool has no "ready" message: give it time to ask for the lines

    def _collect_output(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            with self._lock:
                self._lines.append(line.rstrip("\n"))

    def _collect_errors(self) -> None:
        assert self._process.stderr is not None
        for line in self._process.stderr:
            with self._lock:
                self._errors.append(line.rstrip("\n"))

    def output(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def error_output(self) -> list[str]:
        """What the tool has written to stderr so far.  For a tool that has already exited this
        waits briefly for the last lines, which are the reason it gave."""
        if self._process.poll() is not None:
            self._error_reader.join(STOP_TIMEOUT_S)
        with self._lock:
            return list(self._errors)

    @property
    def exit_status(self) -> int | None:
        return self._process.poll()

    def stop(self) -> int:
        """Stop the tool if it still runs and return its exit status.

        These tools run until they are told to stop, so ending on our SIGTERM is how they
        succeed: libgpiod 2.x ``gpioset`` dies of the signal (status -15), which is reported
        as 0.  A tool that had already exited, or that had to be killed, keeps its own status.
        """
        if self._process.poll() is None:
            self._process.send_signal(signal.SIGTERM)
            self._sent_sigterm = True
            try:
                self._process.wait(STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
                self._sent_sigterm = False
        self._reader.join(STOP_TIMEOUT_S)
        self._error_reader.join(STOP_TIMEOUT_S)
        for pipe in (self._process.stdout, self._process.stderr):
            if pipe is not None:
                pipe.close()
        if self._sent_sigterm and self._process.returncode == -signal.SIGTERM:
            return 0
        return self._process.returncode


class SetRun(_Running):
    """A running ``gpioset``.

    ``exit_status`` is ``None`` while the tool runs, and its status once it has exited by itself
    (a line the driver refuses makes it exit at once) or after ``stop``.
    """


@contextmanager
def gpioset_running(chip: str, assignments: Mapping[str, int]) -> Iterator[SetRun]:
    """Run ``gpioset`` for ``{line name: level}`` and keep it running for the ``with`` block.

    A line the driver refuses (an input, for example) makes the tool exit with an error at once;
    ``SetRun.exit_status`` shows it.
    """
    offsets = offsets_of(chip, list(assignments))
    run = SetRun(libgpiod().set_command(chip, dict(zip(offsets, assignments.values()))))
    try:
        yield run
    finally:
        run.stop()


class MonitorRun(_Running):
    """A running ``gpiomon``."""

    def __init__(self, gpiod: Libgpiod, arguments: Sequence[str], names: Mapping[int, str]) -> None:
        super().__init__(arguments, line_buffered=True)
        self._gpiod = gpiod
        self._names = names

    def edges(self) -> list[Edge]:
        """The events printed so far, in the order they were printed."""
        return self._gpiod.parse_events(self.output(), self._names)


@contextmanager
def gpiomon_running(
    chip: str, line: str, *, edges: str, debounce_us: int | None = None
) -> Iterator[MonitorRun]:
    """Run ``gpiomon`` on one line for the ``with`` block.

    ``edges`` is ``rising``, ``falling`` or ``both``.  ``debounce_us`` needs libgpiod 2.x: on 1.x
    a test that asks for it skips.  The block starts once the tool is waiting for events.
    """
    gpiod = libgpiod()
    if debounce_us is not None and not gpiod.supports_debounce:
        pytest.skip("libgpiod 1.x gpiomon has no debounce option (2.x has --debounce-period)")
    (offset,) = offsets_of(chip, [line])
    command = gpiod.monitor_command(chip, offset, edges, debounce_us)
    run = MonitorRun(gpiod, command, {offset: line})
    try:
        yield run
    finally:
        run.stop()
