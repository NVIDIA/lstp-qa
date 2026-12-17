# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The bench equipment of ``utils/stimulus.py`` that a logic analyser provides.

* ``AnalyserPadMonitor``  the level of a pad, and what a pad did during a ``with`` block.
* ``AnalyserLineAnalyser`` the bit time of the UART TX line.
* ``AnalyserI2cAnalyser``  the transfers on the bus, measured, not modelled.

What an analyser cannot do: tell a pad that nothing drives from one driven to the level it
shows.  A pad reads Low or High, never ``UNDRIVEN``; a test that needs the third state reads the
pad twice with a bias and uses ``pad_state``, or the bench is a simulator.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from utils.analyser.decode import DecodedTransfer, I2cDecoding, decode_i2c, uart_bit_time_s
from utils.analyser.sigrok import Recording, Sigrok
from utils.device_config import AnalyserSettings
from utils.stimulus import BusTransfer, ClockPulses, LineSettings, PadLevel

if TYPE_CHECKING:
    from utils.obmf.gpio_config import GpioConfiguration

LEVEL_WINDOW_S = 0.01  # how long a pad is watched to read its level
SETTLE_S = 0.1  # how long the analyser keeps recording after the last request returned


class _PadRecord:
    """What ``AnalyserPadMonitor.record`` yields; the levels exist once the block has ended."""

    def __init__(self) -> None:
        self._levels: list[PadLevel] | None = None

    @property
    def levels(self) -> list[PadLevel]:
        if self._levels is None:
            raise RuntimeError("read the pad's levels after the 'with' block, not inside it")
        return self._levels


def _pad_level(level: int) -> PadLevel:
    return PadLevel.HIGH if level else PadLevel.LOW


class AnalyserPadMonitor:
    """A ``PadMonitor`` on the analyser channels that ``analyser.pads`` maps to GPIO_INDEX."""

    def __init__(self, analyser: Sigrok, pads: dict[int, str]) -> None:
        self._analyser = analyser
        self._pads = pads

    def _channel(self, pin: int) -> str:
        try:
            return self._pads[pin]
        except KeyError:
            raise pytest.skip.Exception(
                f"analyser.pads of the device config has no channel for GPIO_INDEX {pin}"
            ) from None

    def level(self, pin: int) -> PadLevel:
        channel = self._channel(pin)
        samples = max(100, int(self._analyser.settings.samplerate_hz * LEVEL_WINDOW_S))
        return _pad_level(self._analyser.snapshot([channel], samples).final_level(channel))

    def prepare_to_sense(
        self, configuration: GpioConfiguration, pins: Sequence[int], bias: int
    ) -> None:
        """Nothing to prepare: the analyser sees the pad itself."""

    @contextmanager
    def record(self, pin: int) -> Iterator[_PadRecord]:
        channel = self._channel(pin)
        record = _PadRecord()
        with self._analyser.recording([channel]) as recording:
            yield record
            time.sleep(SETTLE_S)
        waveform = recording.waveform
        assert waveform is not None
        record._levels = [_pad_level(level) for level in waveform.levels_seen(channel)]


class AnalyserLineAnalyser:
    """A ``LineAnalyser`` on the UART TX channel."""

    def __init__(self, analyser: Sigrok, tx: str) -> None:
        self._analyser = analyser
        self._tx = tx

    def bit_time_s(self, transmit: Callable[[], None]) -> float:
        with self._analyser.recording([self._tx]) as recording:
            transmit()
            time.sleep(SETTLE_S)
        assert recording.waveform is not None
        return uart_bit_time_s(recording.waveform, self._tx)

    def line_settings(self, transmit: Callable[[], None]) -> LineSettings:
        pytest.skip("the sigrok line analyser measures the bit time only, not the framing")


class AnalyserI2cAnalyser:
    """An ``I2cAnalyser`` on SCL and SDA.

    ``clear`` starts a recording; the first question after it stops the recording and decodes
    it.  Read what happened once, after the action: a request sent after the first question is
    not in the answers until the next ``clear``.  ``sda_is_high`` and ``scl_is_high`` give the
    level at the moment the recording stopped.
    """

    def __init__(self, analyser: Sigrok, scl: str, sda: str) -> None:
        self._analyser = analyser
        self._scl = scl
        self._sda = sda
        self._recording: Recording | None = None
        self._decoding: I2cDecoding | None = None

    def clear(self) -> None:
        self.close()
        self._decoding = None
        self._recording = self._analyser.recording([self._scl, self._sda])
        self._recording.start()

    def close(self) -> None:
        """Stop a recording that is still running; the fixture calls this at teardown."""
        if self._recording is not None and self._recording.running:
            self._recording.stop()

    def _decoded(self) -> I2cDecoding:
        if self._decoding is None:
            if self._recording is None:
                raise RuntimeError("call clear() before the action, then ask what the bus saw")
            time.sleep(SETTLE_S)
            waveform = self._recording.stop()
            assert waveform is not None
            self._decoding = decode_i2c(waveform, self._scl, self._sda)
        return self._decoding

    def transfers(self) -> list[BusTransfer]:
        return [decoded.transfer for decoded in self._decoded().transfers]

    def sda_is_high(self) -> bool:
        return self._decoded().sda_high_at_end

    def scl_is_high(self) -> bool:
        return self._decoded().scl_high_at_end

    def clock_pulses(self) -> ClockPulses:
        return self._decoded().clock_pulses()

    def scl_khz(self) -> float:
        return float(self._last().transfer.scl_khz)

    def scl_pulses_in_last_transfer(self) -> int:
        return self._last().scl_pulses

    def _last(self) -> DecodedTransfer:
        transfers = self._decoded().transfers
        if not transfers:
            pytest.fail("the analyser saw no transfer on the bus")
        return transfers[-1]


def build_pad_monitor(settings: AnalyserSettings) -> AnalyserPadMonitor | None:
    """The pad monitor the device config describes, or ``None`` if no pad is wired."""
    return AnalyserPadMonitor(Sigrok(settings), settings.pads) if settings.pads else None


def build_i2c_analyser(settings: AnalyserSettings) -> AnalyserI2cAnalyser | None:
    if settings.scl is None or settings.sda is None:
        return None
    return AnalyserI2cAnalyser(Sigrok(settings), settings.scl, settings.sda)


def build_line_analyser(settings: AnalyserSettings) -> AnalyserLineAnalyser | None:
    return AnalyserLineAnalyser(Sigrok(settings), settings.tx) if settings.tx else None
