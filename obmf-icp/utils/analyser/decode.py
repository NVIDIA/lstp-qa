# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What is on an I2C bus or a UART line, from the edges in a ``Waveform``.

Pure functions: no hardware, no sigrok.  The unit tests draw waveforms and decode them.

I2C rules used (the I2C-bus specification, UM10204):

* START is SDA falling while SCL is high; STOP is SDA rising while SCL is high.  A START inside a
  transfer is a repeated START.
* A bit is the level of SDA at the rising edge of SCL.  A byte is eight bits, most significant
  first, and a ninth bit that is the acknowledge: low is ACK, high is NACK.
* The clock pulse that comes before a STOP or a repeated START, while the controller moves SDA,
  carries no data.  It is not counted as part of a byte.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from utils.analyser.waveform import Waveform
from utils.stimulus import BusTransfer, ClockPulses

BITS_PER_BYTE_ON_BUS = 9  # eight data bits and the acknowledge

OUTCOME_OK = "ok"
OUTCOME_ADDRESS_NACK = "nack"
OUTCOME_DATA_NACK = "data nack"


@dataclass
class _Phase:
    """The bits between a START (or repeated START) and the next START or STOP."""

    bits: list[int] = field(default_factory=list)
    rises: list[int] = field(default_factory=list)  # sample number of every SCL rising edge

    def groups(self) -> list[tuple[int, int]]:
        """(byte, acknowledge bit) for each complete group of nine bits."""
        found = []
        for start in range(0, len(self.bits) - BITS_PER_BYTE_ON_BUS + 1, BITS_PER_BYTE_ON_BUS):
            value = 0
            for bit in self.bits[start : start + 8]:
                value = value << 1 | bit
            found.append((value, self.bits[start + 8]))
        return found


@dataclass
class DecodedTransfer:
    """One transfer: what ``BusTransfer`` says, plus the clock the analyser measured."""

    transfer: BusTransfer
    scl_pulses: int


@dataclass
class I2cDecoding:
    transfers: list[DecodedTransfer]
    stray_rises: list[int]  # SCL rising edges outside any transfer (a bus recovery)
    samplerate_hz: int
    sda_high_at_end: bool
    scl_high_at_end: bool

    def clock_pulses(self) -> ClockPulses:
        """The pulses outside a transfer, and their frequency."""
        khz = _khz(self.stray_rises, self.samplerate_hz)
        return ClockPulses(count=len(self.stray_rises), khz=khz)


def _khz(rises: list[int], samplerate_hz: int) -> int:
    """The clock frequency in kHz from the spacing of rising edges, 0 for fewer than two.

    The median is used so that a controller that stretches the clock, or waits between two bytes,
    does not move the answer.  The accuracy is one sample in the period: sample at ten times the
    SCL frequency or more.
    """
    if len(rises) < 2:
        return 0
    periods = [later - earlier for earlier, later in zip(rises, rises[1:])]
    return round(samplerate_hz / statistics.median(periods) / 1000)


def _transfer_of(phases: list[_Phase], samplerate_hz: int) -> DecodedTransfer | None:
    """The transfer that a START to STOP stretch holds; ``None`` if not even the address came."""
    first = phases[0].groups()
    if not first:
        return None
    address_byte, address_ack = first[0]
    address, reads = address_byte >> 1, bool(address_byte & 1)
    data = [(byte, ack) for byte, ack in first[1:]]
    write = b"" if reads else bytes(byte for byte, _ in data)
    read = bytes(byte for byte, _ in data) if reads else b""
    outcome = OUTCOME_OK
    if address_ack:
        outcome = OUTCOME_ADDRESS_NACK
    elif not reads and any(ack for _, ack in data):
        outcome = OUTCOME_DATA_NACK
    no_stop = len(phases) > 1
    if no_stop:
        # A write phase and a read phase joined by a repeated START: one request on the Device.
        second = phases[1].groups()
        if second:
            reads = True
            read = bytes(byte for byte, _ in second[1:])
            if second[0][1] and outcome == OUTCOME_OK:
                outcome = OUTCOME_ADDRESS_NACK
    rises = [rise for phase in phases for rise in phase.rises]
    pulses = sum(len(phase.bits) for phase in phases)
    # Each phase but the last, and the last one, ends with one clock pulse that carries no data.
    pulses -= sum(1 for phase in phases if len(phase.bits) % BITS_PER_BYTE_ON_BUS == 1)
    transfer = BusTransfer(
        address=address,
        write=write,
        read=read,
        scl_khz=_khz(rises, samplerate_hz),
        outcome=outcome,
        reads=reads,
        no_stop=no_stop,
    )
    return DecodedTransfer(transfer, pulses)


def decode_i2c(waveform: Waveform, scl: str, sda: str) -> I2cDecoding:
    """Every transfer on the bus, the clock pulses outside a transfer, and the idle levels."""
    events = sorted(
        [(edge.sample, "scl", edge.level) for edge in waveform.edges(scl)]
        + [(edge.sample, "sda", edge.level) for edge in waveform.edges(sda)]
    )
    scl_level = waveform.initial_level(scl)
    sda_level = waveform.initial_level(sda)
    phases: list[_Phase] = []
    transfers: list[DecodedTransfer] = []
    stray: list[int] = []

    def finish() -> None:
        if phases and (done := _transfer_of(phases, waveform.samplerate_hz)):
            transfers.append(done)
        phases.clear()

    for sample, line, level in events:
        if line == "scl":
            scl_level = level
            if level and phases:
                phases[-1].bits.append(sda_level)
                phases[-1].rises.append(sample)
            elif level:
                stray.append(sample)
            continue
        sda_level = level
        if not scl_level:
            continue
        if level == 0:  # START, or a repeated START when a transfer is already open
            phases.append(_Phase())
        elif phases:  # STOP
            finish()
    finish()  # a capture that ends inside a transfer still shows it
    return I2cDecoding(
        transfers=transfers,
        stray_rises=stray,
        samplerate_hz=waveform.samplerate_hz,
        sda_high_at_end=bool(waveform.final_level(sda)),
        scl_high_at_end=bool(waveform.final_level(scl)),
    )


def uart_bit_time_s(waveform: Waveform, tx: str) -> float:
    """The bit time of a UART transmission in seconds, from the length of its runs.

    Every run is a whole number of bit times.  The shortest run is one bit, give or take a
    sample; dividing the other runs by it gives how many bits each holds, and the total time
    over the total bits is accurate to a sample in the whole capture.  Send a pattern with many
    transitions (0x55) so that most runs are one bit.

    Raises ``ValueError`` if the line did not move.
    """
    runs = waveform.run_lengths(tx)
    if not runs:
        raise ValueError(f"{tx} showed no complete bit: nothing was transmitted")
    shortest = min(runs)
    bits = sum(round(run / shortest) for run in runs)
    return waveform.seconds(sum(runs)) / bits
