# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The i2c-tools wrappers of ``utils/i2c/tools.py``, run against stand-in tools.

No adapter is needed: the parsers read sample output of i2c-tools 4.x, and the tools are shell
scripts on a temporary PATH that print what the real tool prints.  This shows that the wrappers
pass the right arguments and read the right fields; it does not show what the real tools print
on a real bus.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from utils.i2c import tools
from utils.i2c.adapter import nvmem_read, nvmem_write
from utils.i2c.tools import (
    TIMED_OUT,
    i2cdetect,
    i2cget,
    i2cset,
    i2ctransfer,
    parse_hex_bytes,
    parse_i2cdetect,
    read_message,
    wait_for_write_cycle,
    write_message,
)

I2CDETECT_OUTPUT = """\
     0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f
00:                         -- -- -- -- -- -- -- --
10: -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
30: -- -- -- 33 -- -- -- -- -- -- -- -- -- -- -- --
50: UU -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
"""


def install_tool(directory: Path, name: str, script: str) -> None:
    """A stand-in for an i2c-tools program: a shell script that prints and exits."""
    path = directory / name
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    return tmp_path


def test_hex_bytes_are_read_in_the_order_printed() -> None:
    assert parse_hex_bytes("0x03 0xa1 0xb2 0xC3\n0x5") == bytes([0x03, 0xA1, 0xB2, 0xC3, 0x05])


def test_hex_bytes_ignore_other_text() -> None:
    assert parse_hex_bytes("Error: Read failed\n") == b""


def test_a_word_wider_than_a_byte_is_refused_and_not_left_out() -> None:
    with pytest.raises(ValueError, match="0x1234"):
        parse_hex_bytes("0x1234\n")


def test_i2cget_refuses_word_mode_before_running_the_tool(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2cget", 'echo "$@" > "$0.args"; echo 0x1234')

    with pytest.raises(ValueError, match="word reads are not supported"):
        i2cget(3, 0x50, 0x20, "w")
    with pytest.raises(ValueError, match="word reads are not supported"):
        i2cget(3, 0x50, 0x20, "wp")

    assert not (fake_tools / "i2cget.args").exists()


def test_detect_table_marks_answering_addresses_present() -> None:
    present = parse_i2cdetect(I2CDETECT_OUTPUT)
    assert present[0x33] is True
    assert present[0x10] is False


def test_detect_table_counts_a_driver_owned_address_as_present() -> None:
    assert parse_i2cdetect(I2CDETECT_OUTPUT)[0x50] is True  # UU


def test_detect_table_leaves_out_addresses_it_did_not_scan() -> None:
    present = parse_i2cdetect(I2CDETECT_OUTPUT)
    assert all(address not in present for address in range(0x08))
    assert present[0x08] is False


def test_write_message_names_the_length_and_address() -> None:
    assert write_message(0x50, bytes([0x10, 0xDE])) == ["w2@0x50", "0x10", "0xde"]


def test_read_message_names_the_length_and_address() -> None:
    assert read_message(0x50, 4) == ["r4@0x50"]


def test_i2cget_passes_register_and_mode(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2cget", 'echo "$@" > "$0.args"; echo 0xa5')
    result = i2cget(3, 0x50, 0x20, "b")
    assert (fake_tools / "i2cget.args").read_text().split() == ["-y", "3", "0x50", "0x20", "b"]
    assert result.data == b"\xa5"
    assert result.succeeded


def test_i2cget_without_a_register_is_a_receive_byte(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2cget", 'echo "$@" > "$0.args"; echo 0x00')
    i2cget(3, 0x50)
    assert (fake_tools / "i2cget.args").read_text().split() == ["-y", "3", "0x50"]


def test_i2cset_passes_the_values_and_the_mode(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2cset", 'echo "$@" > "$0.args"')
    i2cset(3, 0x50, 0x50, 0xCA, 0xFE, mode="sp")
    arguments = (fake_tools / "i2cset.args").read_text().split()
    assert arguments == ["-y", "3", "0x50", "0x50", "0xca", "0xfe", "sp"]


def test_i2ctransfer_joins_the_messages(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2ctransfer", 'echo "$@" > "$0.args"; echo 0x20 0x21 0x22')
    result = i2ctransfer(3, write_message(0x50, b"\x20"), read_message(0x50, 3))
    arguments = (fake_tools / "i2ctransfer.args").read_text().split()
    assert arguments == ["-y", "3", "w1@0x50", "0x20", "r3@0x50"]
    assert result.data == bytes([0x20, 0x21, 0x22])


def test_a_failing_tool_reports_its_exit_status(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2cget", "echo 'Error: Read failed' >&2; exit 1")
    result = i2cget(3, 0x33)
    assert result.exit_status == 1
    assert not result.succeeded
    assert result.data == b""


def test_a_tool_that_hangs_is_stopped(fake_tools: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "HARNESS_WAIT_S", 0.3)
    install_tool(fake_tools, "i2cdetect", "sleep 5")
    result = i2cdetect(3)
    assert result.exit_status == TIMED_OUT
    assert result.seconds < 2


def test_a_missing_tool_skips_the_test(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(pytest.skip.Exception):
        i2cget(3, 0x50)


def test_nvmem_round_trip(tmp_path: Path) -> None:
    nvmem = tmp_path / "nvmem"
    nvmem.write_bytes(bytes(32))
    assert nvmem_write(nvmem, 4, b"\x01\x02\x03") == 3
    assert nvmem_read(nvmem, 3, 5) == bytes([0, 1, 2, 3, 0])


def test_wait_for_write_cycle_returns_when_the_target_answers(fake_tools: Path) -> None:
    install_tool(fake_tools, "i2ctransfer", 'echo "$@" >> "$0.args"; echo 0x00')
    wait_for_write_cycle(3, 0x50)
    assert (fake_tools / "i2ctransfer.args").read_text().splitlines() == ["-y 3 r1@0x50"]


def test_wait_for_write_cycle_fails_when_the_target_never_answers(
    fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tools, "WRITE_CYCLE_DEADLINE_S", 0.05)
    install_tool(fake_tools, "i2ctransfer", "exit 1")
    with pytest.raises(pytest.fail.Exception):
        wait_for_write_cycle(3, 0x50)
