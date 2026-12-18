# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The i2c-tools command line programs, as a test calls them: ``i2cdetect``, ``i2cget``,
``i2cset`` and ``i2ctransfer`` (i2c-tools 4.x).

An I2C driver test does what a user does: it runs a tool and reads what the tool prints and how it
exits.  These wrappers run the tool and parse its output, nothing more, so the test shows the
commands it stands for.  Every call passes ``-y`` (no prompt).

A tool that hangs is stopped after ``HARNESS_WAIT_S``; the result then carries ``TIMED_OUT`` as
its exit status, so a test that expects an error within that time can tell a hang from a failure.
``ToolResult.seconds`` is the run time of the call, for the cases that measure it.

The output formats are those of i2c-tools 4.x; the parsers are tested against sample output in
``unit/test_i2c_tools.py``, and the tools themselves need a Linux host with i2c-tools installed
(a test is skipped when one is missing).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass

import pytest
from utils.params import HARNESS_WAIT_S

WRITE_CYCLE_DEADLINE_S = 0.5  # longer than any EEPROM write cycle
POLL_INTERVAL_S = 0.001
TIMED_OUT = -1  # exit status reported for a tool that was stopped after HARNESS_WAIT_S

_HEX_WORD = re.compile(r"\b0x([0-9a-fA-F]+)\b")
_DETECT_ROW = re.compile(r"^([0-9a-f]0):(.*)$")
CELL_WIDTH = 3  # a space and two characters


@dataclass(frozen=True)
class ToolResult:
    """What a tool printed and how it exited."""

    output: str
    exit_status: int
    seconds: float

    @property
    def succeeded(self) -> bool:
        return self.exit_status == 0

    @property
    def data(self) -> bytes:
        """The bytes the tool printed, as ``0x..`` words, in the order printed."""
        return parse_hex_bytes(self.output)


def run_tool(arguments: Sequence[str]) -> ToolResult:
    """Run an i2c-tools program.  Skips the test when it is not installed."""
    if shutil.which(arguments[0]) is None:
        pytest.skip(f"{arguments[0]} is not installed (i2c-tools 4.x)")
    started = time.monotonic()
    try:
        done = subprocess.run(
            arguments, capture_output=True, text=True, timeout=HARNESS_WAIT_S, check=False
        )
    except subprocess.TimeoutExpired as expired:
        output = expired.stdout.decode() if isinstance(expired.stdout, bytes) else ""
        return ToolResult(output or "", TIMED_OUT, time.monotonic() - started)
    return ToolResult(done.stdout, done.returncode, time.monotonic() - started)


def parse_hex_bytes(output: str) -> bytes:
    """Every ``0x..`` word of the output as one byte: ``0x03 0xa1`` gives ``03 A1``.

    A word of more than two hex digits (``0x1234``, what ``i2cget`` prints in word mode) is not a
    byte: it raises ``ValueError`` instead of leaving out data the caller believes it read.
    """
    words = _HEX_WORD.findall(output)
    too_wide = [word for word in words if len(word) > 2]
    if too_wide:
        raise ValueError(f"not bytes: 0x{too_wide[0]} has more than two hex digits")
    return bytes(int(word, 16) for word in words)


def parse_i2cdetect(output: str) -> dict[int, bool]:
    """Which addresses the ``i2cdetect`` table shows as present.

    A cell is an address (the target answered), ``UU`` (a driver owns it) or ``--`` (nobody
    answered).  The first two count as present.  An address the tool did not scan (a blank cell,
    like 0x00 to 0x07) is left out of the result.  The cells are three characters wide, so the
    row is cut by position: counting the words would shift every cell after a blank one.
    """
    present = {}
    for line in output.splitlines():
        row = _DETECT_ROW.match(line.rstrip())
        if row is None:
            continue
        base = int(row.group(1), 16)
        text = row.group(2)
        for column in range(16):
            cell = text[column * CELL_WIDTH : (column + 1) * CELL_WIDTH].strip()
            if cell:  # a blank cell is an address the tool did not scan
                present[base + column] = cell != "--"
    return present


def i2cdetect(adapter: int) -> ToolResult:
    """``i2cdetect -y N``.  Use ``parse_i2cdetect(result.output)`` for the table."""
    return run_tool(["i2cdetect", "-y", str(adapter)])


def i2cget(
    adapter: int, address: int, register: int | None = None, mode: str | None = None
) -> ToolResult:
    """``i2cget -y N ADDRESS [REGISTER [MODE]]``.

    ``mode`` is the tool's letter: ``b`` byte, ``s`` SMBus block, and a trailing ``p`` adds PEC
    (``sp``).  Without a register the tool does a Receive Byte.  Word mode (``w``, ``wp``) is
    refused with ``ValueError``: the tool prints one 16-bit value, which ``ToolResult.data``
    cannot give as bytes without choosing a byte order for the caller.
    """
    if mode is not None and mode.startswith("w"):
        raise ValueError(f"i2cget mode {mode!r}: word reads are not supported, use b, bp, s or sp")
    arguments = ["i2cget", "-y", str(adapter), f"{address:#04x}"]
    if register is not None:
        arguments.append(f"{register:#04x}")
        if mode is not None:
            arguments.append(mode)
    return run_tool(arguments)


def i2cset(
    adapter: int, address: int, register: int, *values: int, mode: str | None = None
) -> ToolResult:
    """``i2cset -y N ADDRESS REGISTER [VALUE...] [MODE]``.

    ``mode``: ``b`` byte, ``w`` word, ``s`` SMBus block, ``i`` I2C block, and a trailing ``p``
    adds PEC (``sp``).
    """
    arguments = ["i2cset", "-y", str(adapter), f"{address:#04x}", f"{register:#04x}"]
    arguments += [f"{value:#04x}" for value in values]
    if mode is not None:
        arguments.append(mode)
    return run_tool(arguments)


def write_message(address: int, data: bytes) -> list[str]:
    """One ``i2ctransfer`` write message: ``w5@0x50 0x10 0xde ...``."""
    return [f"w{len(data)}@{address:#04x}", *(f"{byte:#04x}" for byte in data)]


def read_message(address: int, length: int) -> list[str]:
    """One ``i2ctransfer`` read message: ``r4@0x50``."""
    return [f"r{length}@{address:#04x}"]


def i2ctransfer(adapter: int, *messages: Sequence[str]) -> ToolResult:
    """``i2ctransfer -y N MESSAGE...``: all the messages in one call, with a repeated START
    between them.  Build each message with ``write_message`` or ``read_message``."""
    arguments = ["i2ctransfer", "-y", str(adapter)]
    for message in messages:
        arguments += message
    return run_tool(arguments)


def wait_for_write_cycle(adapter: int, address: int) -> None:
    """Return when the EEPROM at ``address`` acknowledges again.  Fails the test if it never does.

    The probe is a one-byte read, so the EEPROM's pointer moves: a test sets it again afterwards.
    """
    deadline = time.monotonic() + WRITE_CYCLE_DEADLINE_S
    while not i2ctransfer(adapter, read_message(address, 1)).succeeded:
        if time.monotonic() > deadline:
            pytest.fail(f"the target at {address:#04x} did not answer after a write")
        time.sleep(POLL_INTERVAL_S)
