# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``utils/gpio/libgpiod.py``: which command line the host has, and the libgpiod 2.x dialect.

The 2.x samples are written from the libgpiod 2.1 sources and man pages, not captured from a
chip.  The tests show the arguments and the reading of that text, not what a real 2.x tool prints.
"""

from __future__ import annotations

import stat
import time
from pathlib import Path

import pytest
from utils.gpio import libgpiod as libgpiod_module
from utils.gpio import tools
from utils.gpio.libgpiod import VERSION_ENV, Edge, Libgpiod1, Libgpiod2, LineInfo, libgpiod
from utils.gpio.tools import gpioget, gpioinfo, gpiomon_running, gpioset_running

V1 = Libgpiod1()
V2 = Libgpiod2()

GPIOINFO_V2 = """\
gpiochip3 - 5 lines:
\tline   0: "GPIO_A"       output
\tline   1: unnamed        input
\tline   2: "GPIO_C"       input   used consumer="gpio mon" pull-up edges=both debounce-period=1ms
\tline   3: "Pin\u00e9"       output  open-drain active-low
\tline   4: "GPIO_E"       input   bias-disabled
"""


def install_tool(directory: Path, name: str, script: str) -> None:
    path = directory / name
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def install_version(directory: Path, text: str) -> None:
    """A ``gpioget`` that prints a version; with ``--version`` only."""
    install_tool(directory, "gpioget", f'[ "$1" = --version ] && echo "{text}"')


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A PATH with only stand-in tools, and no pinned version."""
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    monkeypatch.delenv(VERSION_ENV, raising=False)
    monkeypatch.setattr(tools, "STARTUP_S", 0.1)
    return tmp_path


def arguments_given_to(directory: Path, tool: str) -> list[str]:
    path = directory / f"{tool}.args"
    deadline = time.monotonic() + 3
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    return path.read_text().split()


# ---- which version the host has -------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "major"),
    [
        ("gpioget (libgpiod) v1.6.4", 1),
        ("gpioget (libgpiod) v2.1.3", 2),
        ("gpioget (libgpiod) 2.0", 2),
    ],
)
def test_the_version_comes_from_gpioget(host: Path, printed: str, major: int) -> None:
    install_version(host, printed)
    assert libgpiod().major == major


def test_a_pinned_version_wins_over_the_installed_one(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_version(host, "gpioget (libgpiod) v1.6.4")
    monkeypatch.setenv(VERSION_ENV, "2")
    assert libgpiod().major == 2


def test_no_gpioget_skips_the_test(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv(VERSION_ENV, raising=False)
    with pytest.raises(pytest.skip.Exception, match="gpioget is not installed"):
        libgpiod()


def test_an_unreadable_version_fails_the_test(host: Path) -> None:
    install_version(host, "no version here")
    with pytest.raises(pytest.fail.Exception, match="did not print a libgpiod version"):
        libgpiod()


def test_a_version_check_that_hangs_fails_the_test_and_names_the_tool(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_tool(host, "gpioget", "exec sleep 30")
    monkeypatch.setattr(libgpiod_module, "VERSION_TIMEOUT_S", 0.2)
    with pytest.raises(pytest.fail.Exception, match=r"gpioget --version failed: .*timed out"):
        libgpiod()


def test_a_version_check_that_cannot_run_fails_the_test(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_version(host, "gpioget (libgpiod) v2.1.3")

    def refuse(*arguments: object, **keywords: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(libgpiod_module.subprocess, "run", refuse)
    with pytest.raises(pytest.fail.Exception, match=r"--version failed: .*Permission denied"):
        libgpiod()


@pytest.mark.parametrize("printed", ["gpioget (libgpiod) v3.0", "gpioget (libgpiod) v0.3"])
def test_a_version_that_is_neither_1_nor_2_fails_the_test(host: Path, printed: str) -> None:
    install_version(host, printed)
    with pytest.raises(pytest.fail.Exception, match="only 1.x and 2.x"):
        libgpiod()


def test_a_pinned_version_that_is_not_a_number_fails_the_test(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(VERSION_ENV, "two")
    with pytest.raises(pytest.fail.Exception, match="OBMF_LIBGPIOD=two"):
        libgpiod()


# ---- the 2.x command line -------------------------------------------------------------------


def test_2_x_names_the_chip_with_an_option() -> None:
    assert V2.info_command("gpiochip3") == ["gpioinfo", "-c", "gpiochip3"]
    assert V2.get_command("gpiochip3", [2, 0], None) == ["gpioget", "-c", "gpiochip3", "2", "0"]


def test_2_x_spells_the_bias_in_its_own_words() -> None:
    command = V2.get_command("gpiochip3", [2], "disabled")
    assert command == ["gpioget", "-c", "gpiochip3", "--bias=disabled", "2"]
    assert V1.get_command("gpiochip3", [2], "disabled") == [
        "gpioget",
        "--bias",
        "disable",
        "gpiochip3",
        "2",
    ]


def test_2_x_gpioset_needs_no_option_to_hold_the_lines() -> None:
    assert V2.set_command("gpiochip3", {0: 1, 4: 0}) == ["gpioset", "-c", "gpiochip3", "0=1", "4=0"]


def test_2_x_gpiomon_names_the_edges_and_the_debounce_period() -> None:
    assert V2.monitor_command("gpiochip3", 2, "both", None) == [
        "gpiomon",
        "-c",
        "gpiochip3",
        "--edges=both",
        "2",
    ]
    assert V2.monitor_command("gpiochip3", 2, "rising", 100) == [
        "gpiomon",
        "-c",
        "gpiochip3",
        "--edges=rising",
        "--debounce-period=100us",
        "2",
    ]


# ---- reading what 2.x prints ----------------------------------------------------------------


def test_a_2_x_listing_gives_offset_name_direction_and_flags() -> None:
    assert V2.parse_info(GPIOINFO_V2) == [
        LineInfo(0, "GPIO_A", "output", ()),
        LineInfo(1, "", "input", ()),
        LineInfo(2, "GPIO_C", "input", ("bias-pull-up",)),  # the consumer holds a space
        LineInfo(3, "Pin\u00e9", "output", ("open-drain",)),
        LineInfo(4, "GPIO_E", "input", ("bias-disabled",)),
    ]


def test_text_that_is_not_a_listing_gives_no_lines() -> None:
    # ``tools.gpioinfo`` turns this into "reads as a libgpiod 2.x listing" for the test run.
    assert V2.parse_info("gpiochip3 - 4 lines:\n") == []
    assert V2.parse_info("gpioinfo: cannot find line 'gpiochip3'\n") == []


def test_2_x_events_give_the_edge_and_the_line_name() -> None:
    output = [
        '1700000000.123456789\trising\t"GPIO_C"',
        '1700000000.223456789\tfalling\t"GPIO_C"',
        "not an event",
    ]
    assert V2.parse_events(output, {2: "GPIO_C"}) == [
        Edge("rising", "GPIO_C"),
        Edge("falling", "GPIO_C"),
    ]


def test_a_2_x_event_of_a_line_with_no_name_is_read_by_its_offset() -> None:
    output = ["1700000000.123456789\trising\tgpiochip3 2"]
    assert V2.parse_events(output, {2: "GPIO_C"}) == [Edge("rising", "GPIO_C")]


# ---- the wrappers on a 2.x host -------------------------------------------------------------


@pytest.fixture
def host_2(host: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(VERSION_ENV, "2")
    install_tool(host, "gpioinfo", f"cat <<'EOF'\n{GPIOINFO_V2}EOF")
    return host


def test_gpioinfo_runs_the_2_x_tool_on_the_chip(host_2: Path) -> None:
    install_tool(host_2, "gpioinfo", f"[ \"$2\" = gpiochip3 ] && cat <<'EOF'\n{GPIOINFO_V2}EOF")
    assert [line.name for line in gpioinfo("gpiochip3")][:3] == ["GPIO_A", "", "GPIO_C"]


def test_gpioinfo_that_is_not_the_pinned_version_says_so(host_2: Path) -> None:
    install_tool(host_2, "gpioinfo", "echo 'cannot find line gpiochip3'")
    with pytest.raises(pytest.fail.Exception, match=r"reads as a libgpiod 2\.x listing"):
        gpioinfo("gpiochip3")


def test_gpioget_reads_the_names_2_x_prints(host_2: Path) -> None:
    install_tool(
        host_2, "gpioget", 'echo "$@" > "$0.args"; echo \'"GPIO_C"=active "GPIO_A"=inactive\''
    )
    assert gpioget("gpiochip3", ["GPIO_C", "GPIO_A"]).values == [1, 0]
    assert arguments_given_to(host_2, "gpioget") == ["-c", "gpiochip3", "2", "0"]


def test_gpioset_runs_the_2_x_tool_without_a_mode(host_2: Path) -> None:
    install_tool(host_2, "gpioset", 'echo "$@" > "$0.args"; exec sleep 30')
    with gpioset_running("gpiochip3", {"GPIO_A": 1}) as run:
        assert run.exit_status is None
        assert arguments_given_to(host_2, "gpioset") == ["-c", "gpiochip3", "0=1"]


def test_gpiomon_runs_with_a_debounce_period_on_2_x(host_2: Path) -> None:
    install_tool(
        host_2, "gpiomon", 'echo "$@" > "$0.args"; echo \'1.5\trising\t"GPIO_C"\'; exec sleep 30'
    )
    with gpiomon_running("gpiochip3", "GPIO_C", edges="rising", debounce_us=100) as run:
        deadline = time.monotonic() + 3
        while not run.edges() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert run.edges() == [Edge("rising", "GPIO_C")]
        assert arguments_given_to(host_2, "gpiomon") == [
            "-c",
            "gpiochip3",
            "--edges=rising",
            "--debounce-period=100us",
            "2",
        ]
