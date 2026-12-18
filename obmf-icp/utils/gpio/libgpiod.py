# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which libgpiod command line the host has, and how each version of it is spoken.

The GPIO driver tests run ``gpioinfo``, ``gpioget``, ``gpioset`` and ``gpiomon``.  libgpiod 1.x
(Debian bookworm) and 2.x (Debian trixie, current Raspberry Pi OS) are two different command
lines: the arguments differ, and so does what ``gpioinfo`` and ``gpiomon`` print.  This module is
the one place that knows the difference, as two classes with the same methods:

    ``Libgpiod1`` / ``Libgpiod2``   the command line of one version, and the parser of its output
    ``libgpiod()``                  the class that fits this host

``tools.py`` runs the tools through whichever class ``libgpiod()`` returns, and a test never
looks at the version.  The version is read from ``gpioget --version``.  To use the other command
line on a host that has both (for example 1.x built into ``/usr/local``), put that directory
first on ``PATH``; to pin the version when ``--version`` cannot be read, set ``OBMF_LIBGPIOD`` to
``1`` or ``2``.  Pinning does not change which tool runs, only how it is spoken to.

The output formats of 1.x are those of libgpiod 1.6.  Those of 2.x are written from the 2.1
sources and the man pages, and the parsers are deliberately tolerant (words they do not know are
ignored), but they are tested against sample text, not against output captured from a chip.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache

import pytest

VERSION_ENV = "OBMF_LIBGPIOD"
VERSION_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class LineInfo:
    """One line of the ``gpioinfo`` listing."""

    offset: int
    name: str
    direction: str  # "input" or "output"
    flags: tuple[str, ...]  # for example ("open-drain",) or ("bias-pull-up",); empty for none


@dataclass(frozen=True)
class Edge:
    """One event ``gpiomon`` printed."""

    kind: str  # "rising" or "falling"
    line: str  # the line name


# The words of a ``gpioinfo`` listing that say how a line is configured, in the spelling the
# tests use (the 2.x one).  Anything else in a listing (who holds the line, its edge detection,
# its polarity) is not part of what the driver configures and is dropped.
_FLAG_NAMES = {
    "pull-up": "bias-pull-up",
    "bias-pull-up": "bias-pull-up",
    "pull-down": "bias-pull-down",
    "bias-pull-down": "bias-pull-down",
    "disabled": "bias-disabled",
    "bias-disabled": "bias-disabled",
    "open-drain": "open-drain",
    "open-source": "open-source",
}


def _flags_of(words: Sequence[str]) -> tuple[str, ...]:
    return tuple(_FLAG_NAMES[word] for word in words if word in _FLAG_NAMES)


class Libgpiod(ABC):
    """The command line of one libgpiod version.

    The ``*_command`` methods give the whole command, ``tool`` name first.  Lines are always
    given as offsets: both versions accept them, and ``gpioinfo`` gives the offset of a name.
    """

    major: int
    supports_debounce: bool

    @abstractmethod
    def info_command(self, chip: str) -> list[str]: ...

    @abstractmethod
    def get_command(self, chip: str, offsets: Sequence[int], bias: str | None) -> list[str]:
        """``bias`` is ``pull-up``, ``pull-down`` or ``disabled``."""

    @abstractmethod
    def set_command(self, chip: str, levels: Mapping[int, int]) -> list[str]:
        """A ``gpioset`` that keeps the lines at ``{offset: level}`` until it is stopped."""

    @abstractmethod
    def monitor_command(
        self, chip: str, offset: int, edges: str, debounce_us: int | None
    ) -> list[str]:
        """``edges`` is ``rising``, ``falling`` or ``both``."""

    @abstractmethod
    def parse_info(self, output: str) -> list[LineInfo]:
        """The lines of a ``gpioinfo`` listing, in offset order."""

    @abstractmethod
    def parse_events(self, output: Sequence[str], names: Mapping[int, str]) -> list[Edge]:
        """The events in what ``gpiomon`` printed; ``names`` gives the line name of an offset."""


class Libgpiod1(Libgpiod):
    """libgpiod 1.x: ``gpioget [opts] <chip> <offset>...``, lines by offset only."""

    major = 1
    supports_debounce = False

    # 1.x spells the values of ``--bias`` differently from 2.x
    _BIAS = {"pull-up": "pull-up", "pull-down": "pull-down", "disabled": "disable"}

    # ``line   3:   "name"   "consumer"   output  active-high [used open-drain pull-up]``; the
    # name is ``unnamed`` and the consumer ``unused`` when there is none, ``kernel`` for a line
    # that gpiolib holds itself (an invalid line of the chip); the bracket is missing without
    # flags.
    _LINE = re.compile(
        r'line\s+(\d+):\s+("(?:[^"\\]|\\.)*"|unnamed)\s+("(?:[^"\\]|\\.)*"|unused|kernel)\s+'
        r"(input|output)\s+(?:active-high|active-low)(?:\s+\[([^\]]*)\])?"
    )
    # ``event:  RISING EDGE offset: 2 timestamp: [1700000000.123456789]``
    _EVENT = re.compile(r"\b(RISING|FALLING) EDGE offset:\s*(\d+)")

    def info_command(self, chip: str) -> list[str]:
        return ["gpioinfo", chip]

    def get_command(self, chip: str, offsets: Sequence[int], bias: str | None) -> list[str]:
        options = [] if bias is None else ["--bias", self._BIAS[bias]]
        return ["gpioget", *options, chip, *map(str, offsets)]

    def set_command(self, chip: str, levels: Mapping[int, int]) -> list[str]:
        # 1.x sets the lines and exits unless told to wait: ``--mode=signal`` waits for SIGTERM.
        pairs = [f"{offset}={level}" for offset, level in levels.items()]
        return ["gpioset", "--mode=signal", chip, *pairs]

    def monitor_command(
        self, chip: str, offset: int, edges: str, debounce_us: int | None
    ) -> list[str]:
        assert debounce_us is None, "libgpiod 1.x gpiomon has no debounce option"
        options = {"rising": ["--rising-edge"], "falling": ["--falling-edge"]}.get(edges, [])
        return ["gpiomon", *options, chip, str(offset)]  # both edges is the default

    def parse_info(self, output: str) -> list[LineInfo]:
        lines = []
        for text in output.splitlines():
            match = self._LINE.search(text)
            if match is None:
                continue
            offset, name, _consumer, direction, bracket = match.groups()
            lines.append(
                LineInfo(
                    offset=int(offset),
                    name="" if name == "unnamed" else name[1:-1],
                    direction=direction,
                    flags=_flags_of((bracket or "").split()),
                )
            )
        return sorted(lines, key=lambda line: line.offset)

    def parse_events(self, output: Sequence[str], names: Mapping[int, str]) -> list[Edge]:
        edges = []
        for text in output:
            match = self._EVENT.search(text)
            if match:
                offset = int(match.group(2))
                edges.append(Edge(match.group(1).lower(), names.get(offset, str(offset))))
        return edges


class Libgpiod2(Libgpiod):
    """libgpiod 2.x: every tool takes the chip as ``-c <chip>``; a bare argument is a line."""

    major = 2
    supports_debounce = True

    _BIAS = {"pull-up": "pull-up", "pull-down": "pull-down", "disabled": "disabled"}

    # ``line   3: "name"  input  consumer="gpiomon" pull-up edges=both debounce-period=1ms``;
    # the name is ``unnamed`` when there is none.  What follows is a list of words in no fixed
    # order: ``used``, ``input`` or ``output``, ``consumer="..."`` (the quotes may hold spaces),
    # the polarity, drive and bias, and ``key=value`` settings.
    _LINE = re.compile(r'line\s+(\d+):\s+("(?:[^"\\]|\\.)*"|unnamed)(.*)')
    _CONSUMER = re.compile(r'consumer="(?:[^"\\]|\\.)*"')
    # ``1700000000.123456789  rising  "GPIO_C"``, or ``... rising  gpiochip3 2`` for a line
    # with no name; the time stamp comes first and is not read.
    _EVENT = re.compile(r"(?:^|\s)(rising|falling)\s+(.*)$")
    _QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')

    def info_command(self, chip: str) -> list[str]:
        return ["gpioinfo", "-c", chip]

    def get_command(self, chip: str, offsets: Sequence[int], bias: str | None) -> list[str]:
        options = [] if bias is None else [f"--bias={self._BIAS[bias]}"]
        return ["gpioget", "-c", chip, *options, *map(str, offsets)]

    def set_command(self, chip: str, levels: Mapping[int, int]) -> list[str]:
        # 2.x holds the lines until it is stopped; there is nothing to ask for.
        pairs = [f"{offset}={level}" for offset, level in levels.items()]
        return ["gpioset", "-c", chip, *pairs]

    def monitor_command(
        self, chip: str, offset: int, edges: str, debounce_us: int | None
    ) -> list[str]:
        options = [f"--edges={edges}"]
        if debounce_us is not None:
            options.append(f"--debounce-period={debounce_us}us")
        return ["gpiomon", "-c", chip, *options, str(offset)]

    def parse_info(self, output: str) -> list[LineInfo]:
        lines = []
        for text in output.splitlines():
            match = self._LINE.search(text)
            if match is None:
                continue
            offset, name, rest = match.groups()
            words = self._CONSUMER.sub("", rest).split()
            direction = next((word for word in words if word in ("input", "output")), None)
            if direction is None:
                continue  # not a line of the listing
            lines.append(
                LineInfo(
                    offset=int(offset),
                    name="" if name == "unnamed" else name[1:-1],
                    direction=direction,
                    flags=_flags_of(words),
                )
            )
        return sorted(lines, key=lambda line: line.offset)

    def parse_events(self, output: Sequence[str], names: Mapping[int, str]) -> list[Edge]:
        edges = []
        for text in output:
            match = self._EVENT.search(text)
            if match is None:
                continue
            kind, line = match.groups()
            quoted = self._QUOTED.search(line)
            if quoted:
                name = quoted.group(1)
            else:  # a line with no name is printed as its chip and offset
                numbers = re.findall(r"\d+", line)
                name = names.get(int(numbers[-1]), numbers[-1]) if numbers else line.strip()
            edges.append(Edge(kind, name))
        return edges


_DIALECTS = {dialect.major: dialect for dialect in (Libgpiod1(), Libgpiod2())}


@cache
def _major_version_of(gpioget: str) -> int:
    """The major version that ``gpioget --version`` reports; the path is the cache key."""
    try:
        result = subprocess.run(
            [gpioget, "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        pytest.fail(
            f"{gpioget} --version failed: {error} "
            f"(fix the tool, or pin the version with {VERSION_ENV}=<major>)"
        )
    shown = (result.stdout + result.stderr).strip()
    match = re.search(r"\bv?(\d+)\.\d+", shown)
    if match is None:
        pytest.fail(f"{gpioget} --version did not print a libgpiod version: {shown!r}")
    return int(match.group(1))


def libgpiod() -> Libgpiod:
    """The command line of the libgpiod on this host.  Skips the test when there is none."""
    pinned = os.environ.get(VERSION_ENV)
    if pinned:
        major = int(pinned) if pinned.isdigit() else 0
    else:
        gpioget = shutil.which("gpioget")
        if gpioget is None:
            pytest.skip("gpioget is not installed (libgpiod tools)")
        major = _major_version_of(gpioget)
    if major not in _DIALECTS:
        source = f"{VERSION_ENV}={pinned}" if pinned else "gpioget --version"
        pytest.fail(f"{source} gives libgpiod {major or pinned}: only 1.x and 2.x are supported")
    return _DIALECTS[major]
