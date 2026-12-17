# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Samples from a logic analyser, and the edges in them.

A ``Waveform`` holds one byte for each sample; bit n of the byte is the n-th channel of
``channels``.  That is what ``sigrok-cli -O binary`` writes for up to eight channels.  Every
other module works on edges, not samples: a capture of a second at 1 MS/s is a million samples
and a few hundred edges.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple

_RUN = re.compile(rb"\x00+|\x01+")


class Edge(NamedTuple):
    """The channel changed to ``level`` at sample number ``sample``."""

    sample: int
    level: int


@dataclass(frozen=True)
class Waveform:
    samplerate_hz: int
    samples: bytes
    channels: tuple[str, ...]  # bit 0 first

    def __post_init__(self) -> None:
        if not 1 <= len(self.channels) <= 8:
            raise ValueError("a waveform holds 1 to 8 channels, one byte for each sample")

    def seconds(self, samples: int) -> float:
        """How long ``samples`` samples take."""
        return samples / self.samplerate_hz

    @property
    def duration_s(self) -> float:
        return self.seconds(len(self.samples))

    def _levels(self, channel: str) -> bytes:
        """The channel's level (0 or 1) for every sample."""
        bit = self.channels.index(channel)
        table = bytes((value >> bit) & 1 for value in range(256))
        return self.samples.translate(table)

    def initial_level(self, channel: str) -> int:
        return (self.samples[0] >> self.channels.index(channel)) & 1 if self.samples else 0

    def final_level(self, channel: str) -> int:
        return (self.samples[-1] >> self.channels.index(channel)) & 1 if self.samples else 0

    def edges(self, channel: str) -> list[Edge]:
        """Every change of level, in order.  The first sample is not an edge."""
        runs = _RUN.finditer(self._levels(channel))
        return [Edge(run.start(), run[0][0]) for run in runs][1:]

    def run_lengths(self, channel: str) -> list[int]:
        """Length in samples of every complete run: the first and the last are left out because
        the capture cut them short."""
        runs = [run.end() - run.start() for run in _RUN.finditer(self._levels(channel))]
        return runs[1:-1]

    def levels_seen(self, channel: str) -> list[int]:
        """The levels the channel showed, in order, a level that repeats counted once."""
        return [self.initial_level(channel), *(edge.level for edge in self.edges(channel))]


def channel_bit_order(names: list[str]) -> tuple[str, ...]:
    """The order in which sigrok puts the selected channels into a sample: by channel index,
    which for names such as ``D0`` to ``D15`` is the number in the name.

    Raises ``ValueError`` for a name with no number: its position would be a guess.
    """

    def key(name: str) -> tuple[str, int]:
        match = re.fullmatch(r"([A-Za-z_]*)(\d+)", name)
        if match is None:
            raise ValueError(f"analyser channel {name!r} has no number, so its bit is unknown")
        return match[1], int(match[2])

    return tuple(sorted(dict.fromkeys(names), key=key))
