# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The libgpiod wrappers of ``utils/gpio/tools.py`` with libgpiod 1.x, run against stand-in tools.

No gpiochip is needed: the parsers read sample output of libgpiod 1.6 (written from its sources,
not captured); the running tools are shell scripts on a temporary PATH that print what the real
tool prints.  This shows that the wrappers pass the right arguments and read the right fields;
it does not show what the real tools print on a real chip.  The 2.x command line is in
``test_libgpiod.py``.
"""

from __future__ import annotations

import stat
import time
from pathlib import Path

import pytest
from utils.gpio import tools
from utils.gpio.libgpiod import VERSION_ENV, Edge, Libgpiod1, LineInfo
from utils.gpio.tools import gpioget, gpioinfo, gpiomon_running, gpioset_running, parse_gpioget

parse_gpioinfo = Libgpiod1().parse_info
parse_gpiomon = Libgpiod1().parse_events

GPIOINFO_OUTPUT = """\
gpiochip3 - 4 lines:
\tline   0:      "GPIO_A"       unused  output  active-high
\tline   1:      unnamed        unused   input  active-high
\tline   2:      "GPIO_C"    "gpiomon"   input  active-high [used pull-up]
\tline   3:      "Pin\u00e9"       unused  output  active-high [open-drain]
"""


def install_tool(directory: Path, name: str, script: str) -> None:
    """A stand-in for a libgpiod tool: a shell script that prints and exits."""
    path = directory / name
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def fake_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.setenv(VERSION_ENV, "1")
    monkeypatch.setattr(tools, "STARTUP_S", 0.1)
    return tmp_path


def test_gpioinfo_output_gives_offset_name_direction_and_flags() -> None:
    assert parse_gpioinfo(GPIOINFO_OUTPUT) == [
        LineInfo(0, "GPIO_A", "output", ()),
        LineInfo(1, "", "input", ()),
        LineInfo(2, "GPIO_C", "input", ("bias-pull-up",)),
        LineInfo(3, "Pin\u00e9", "output", ("open-drain",)),
    ]


# From a bench Device: the driver leaves lines 7 and 8 out of its valid mask, and
# gpiolib lists them as held by the kernel.
BENCH_OUTPUT = """\
gpiochip14 - 10 lines:
\tline   0:      "GPIO0"       unused  output  active-high\x20
\tline   6:      "GPIO6"       unused   input  active-high\x20
\tline   7:      unnamed       kernel   input  active-high [used]
\tline   8:      unnamed       kernel   input  active-high [used]
\tline   9:      "GPIO9"       unused   input  active-high\x20
"""


def test_lines_held_by_the_kernel_are_listed_without_a_name() -> None:
    assert [(line.offset, line.name) for line in parse_gpioinfo(BENCH_OUTPUT)] == [
        (0, "GPIO0"),
        (6, "GPIO6"),
        (7, ""),
        (8, ""),
        (9, "GPIO9"),
    ]


def test_a_line_that_is_used_but_not_configured_has_no_flags() -> None:
    output = 'line   5:      "GPIO_F"    "gpioset"  output  active-high [used]\n'
    assert parse_gpioinfo(output) == [LineInfo(5, "GPIO_F", "output", ())]


def test_gpioget_output_is_read_numeric_or_named() -> None:
    assert parse_gpioget("1 0\n") == [1, 0]
    assert parse_gpioget('"GPIO_C"=active "GPIO_D"=inactive\n') == [1, 0]


def test_gpiomon_events_give_the_edge_and_the_line_name() -> None:
    output = [
        "event:  RISING EDGE offset: 2 timestamp: [1700000000.123456789]",
        "event: FALLING EDGE offset: 2 timestamp: [1700000000.223456789]",
        "not an event",
    ]
    assert parse_gpiomon(output, {2: "GPIO_C"}) == [
        Edge("rising", "GPIO_C"),
        Edge("falling", "GPIO_C"),
    ]


def test_gpioinfo_runs_the_tool_on_the_chip(fake_tools: Path) -> None:
    install_tool(
        fake_tools, "gpioinfo", f"[ \"$1\" = gpiochip3 ] && cat <<'EOF'\n{GPIOINFO_OUTPUT}EOF"
    )
    assert [line.name for line in gpioinfo("gpiochip3")][:3] == ["GPIO_A", "", "GPIO_C"]


def arguments_given_to(directory: Path, tool: str) -> list[str]:
    """What a stand-in tool was run with; waits for it, since a shell takes a moment to start."""
    path = directory / f"{tool}.args"
    deadline = time.monotonic() + 3
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return path.read_text().split()


def install_gpioinfo(directory: Path) -> None:
    install_tool(directory, "gpioinfo", f"cat <<'EOF'\n{GPIOINFO_OUTPUT}EOF")


def test_gpioget_passes_the_offsets_in_order_and_reports_the_exit_status(fake_tools: Path) -> None:
    install_gpioinfo(fake_tools)
    install_tool(fake_tools, "gpioget", 'echo "$@" > "$0.args"; echo "1 0"')
    result = gpioget("gpiochip3", ["GPIO_C", "GPIO_A"])
    assert (result.values, result.exit_status) == ([1, 0], 0)
    # GPIO_C is offset 2 and GPIO_A offset 0: the tool gets them in the order they were asked for.
    assert arguments_given_to(fake_tools, "gpioget") == ["gpiochip3", "2", "0"]
    install_tool(fake_tools, "gpioget", "exit 1")
    assert gpioget("gpiochip3", ["GPIO_A"]).exit_status == 1


def test_gpioget_gives_the_tool_the_chip_the_offsets_and_the_bias(fake_tools: Path) -> None:
    install_gpioinfo(fake_tools)
    install_tool(fake_tools, "gpioget", 'echo "$@" > "$0.args"; echo 1')
    gpioget("gpiochip3", ["GPIO_C"], bias="disabled")
    assert arguments_given_to(fake_tools, "gpioget") == ["--bias", "disable", "gpiochip3", "2"]


def test_a_line_that_gpioinfo_does_not_list_fails_the_test(fake_tools: Path) -> None:
    install_gpioinfo(fake_tools)
    with pytest.raises(pytest.fail.Exception, match="no line named NOPE"):
        gpioget("gpiochip3", ["NOPE"])


def test_gpioset_keeps_running_until_the_block_ends_and_shows_an_early_exit(
    fake_tools: Path,
) -> None:
    install_gpioinfo(fake_tools)
    install_tool(fake_tools, "gpioset", 'echo "$@" > "$0.args"; exec sleep 30')
    with gpioset_running("gpiochip3", {"GPIO_A": 1}) as run:
        assert run.exit_status is None
        assert arguments_given_to(fake_tools, "gpioset") == ["--mode=signal", "gpiochip3", "0=1"]
    assert run.exit_status is not None  # stopped when the block ended

    install_tool(fake_tools, "gpioset", "exit 1")
    with gpioset_running("gpiochip3", {"GPIO_C": 1}) as refused:
        assert refused.exit_status == 1


def test_gpiomon_lists_the_events_printed_while_it_runs(fake_tools: Path) -> None:
    install_gpioinfo(fake_tools)
    install_tool(
        fake_tools,
        "gpiomon",
        'echo "$@" > "$0.args"; '
        'echo "event:  RISING EDGE offset: 2 timestamp: [1.5]"; exec sleep 30',
    )
    with gpiomon_running("gpiochip3", "GPIO_C", edges="rising") as run:
        deadline = time.monotonic() + 3  # starting a shell takes a moment
        while not run.edges() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert run.edges() == [Edge("rising", "GPIO_C")]
        assert arguments_given_to(fake_tools, "gpiomon") == ["--rising-edge", "gpiochip3", "2"]


def test_both_edges_is_what_gpiomon_does_without_an_option(fake_tools: Path) -> None:
    install_gpioinfo(fake_tools)
    install_tool(fake_tools, "gpiomon", 'echo "$@" > "$0.args"; exec sleep 30')
    with gpiomon_running("gpiochip3", "GPIO_C", edges="both"):
        assert arguments_given_to(fake_tools, "gpiomon") == ["gpiochip3", "2"]


def test_a_debounce_period_skips_the_test_because_1_x_has_no_such_option(fake_tools: Path) -> None:
    install_gpioinfo(fake_tools)
    with pytest.raises(pytest.skip.Exception, match="debounce"):
        with gpiomon_running("gpiochip3", "GPIO_C", edges="rising", debounce_us=100):
            pass


def test_a_missing_tool_skips_the_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Only an empty directory on PATH: a host with libgpiod installed has the real gpioinfo
    # in /usr/bin, which is not what this test is about.
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv(VERSION_ENV, "1")
    with pytest.raises(pytest.skip.Exception):
        gpioinfo("gpiochip3")
