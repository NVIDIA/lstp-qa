# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Samples from any logic analyser that sigrok-cli supports.

sigrok-cli is the standard tool: one command line works for any analyser it has a driver for
(``sigrok-cli --scan`` lists them).  This module runs it and reads the raw samples it writes:

    sigrok-cli -d <driver> --config samplerate=<Hz> --channels D0,D2 -O binary -o <file> ...

``-O binary`` writes one byte per sample for up to eight channels, bit 0 being the lowest
numbered selected channel (``channel_bit_order``).

A one-shot capture (``snapshot``) takes a fixed number of samples.  A recording (``recording``)
runs ``--continuous`` and is stopped with SIGINT, the way Ctrl-C stops it; sigrok-cli then
finishes the file.  There is no message when a capture has started, so a recording waits
``startup_s`` from the device config before it hands control back.

Not verified against an analyser: the parts that do not need one (command line, byte layout,
decoding) are unit tested; how long a particular analyser needs to start is for ``startup_s``.
"""

from __future__ import annotations

import signal
import subprocess
import tempfile
import time
from pathlib import Path

from utils.analyser.waveform import Waveform, channel_bit_order
from utils.device_config import AnalyserSettings

STOP_TIMEOUT_S = 10.0
SNAPSHOT_TIMEOUT_S = 30.0
EXIT_AFTER_SIGINT = (0, 130, -signal.SIGINT)  # what sigrok-cli returns when it was stopped


class SigrokError(RuntimeError):
    """sigrok-cli failed or produced nothing."""


class Sigrok:
    """One analyser, as configured in the device config's ``analyser:`` section."""

    def __init__(self, settings: AnalyserSettings, executable: str = "sigrok-cli") -> None:
        self.settings = settings
        self.executable = executable

    def command(self, channels: list[str], output: Path, *, samples: int | None) -> list[str]:
        """The sigrok-cli command line; ``samples`` is ``None`` for a continuous recording."""
        driver = self.settings.driver
        if self.settings.connection:
            driver += f":conn={self.settings.connection}"
        command = [
            self.executable,
            "-d", driver,
            "--config", f"samplerate={self.settings.samplerate_hz}",
            "--channels", ",".join(channel_bit_order(channels)),
            "-O", "binary",
            "-o", str(output),
        ]  # fmt: skip
        return command + (["--continuous"] if samples is None else ["--samples", str(samples)])

    def snapshot(self, channels: list[str], samples: int) -> Waveform:
        """Take ``samples`` samples now and return them."""
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "samples.bin"
            command = self.command(channels, output, samples=samples)
            try:
                done = subprocess.run(
                    command, capture_output=True, text=True, timeout=SNAPSHOT_TIMEOUT_S
                )
            except FileNotFoundError as error:
                raise SigrokError(f"{self.executable} is not installed") from error
            if done.returncode:
                raise SigrokError(f"{' '.join(command)} failed: {done.stderr.strip()}")
            return self._waveform(output, channels)

    def recording(self, channels: list[str]) -> Recording:
        """A capture that runs for the length of a ``with`` block."""
        return Recording(self, channels)

    def _waveform(self, output: Path, channels: list[str]) -> Waveform:
        samples = output.read_bytes() if output.exists() else b""
        if not samples:
            raise SigrokError("sigrok-cli wrote no samples: is the analyser connected?")
        return Waveform(self.settings.samplerate_hz, samples, channel_bit_order(channels))


class Recording:
    """``with analyser.recording(channels) as recording:``; ``recording.waveform`` is set when
    the block ends or ``stop`` is called."""

    def __init__(self, analyser: Sigrok, channels: list[str]) -> None:
        self._analyser = analyser
        self._channels = channels
        self._directory: tempfile.TemporaryDirectory[str] | None = None
        self._process: subprocess.Popen[str] | None = None
        self.waveform: Waveform | None = None

    def __enter__(self) -> Recording:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    @property
    def running(self) -> bool:
        return self._process is not None

    def start(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._output = Path(self._directory.name) / "samples.bin"
        command = self._analyser.command(self._channels, self._output, samples=None)
        try:
            self._process = subprocess.Popen(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
            )
        except FileNotFoundError as error:
            self._directory.cleanup()
            raise SigrokError(f"{self._analyser.executable} is not installed") from error
        time.sleep(self._analyser.settings.startup_s)
        if self._process.poll() is not None:
            error_text = self._process.stderr.read().strip() if self._process.stderr else ""
            self._process = None
            self._discard()
            raise SigrokError(f"{' '.join(command)} stopped at once: {error_text}")

    def stop(self) -> Waveform | None:
        """Stop the capture and read what it caught; does nothing if it is not running."""
        process, self._process = self._process, None
        if process is None:
            return self.waveform
        try:
            process.send_signal(signal.SIGINT)
            try:
                _, error_text = process.communicate(timeout=STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                process.kill()
                _, error_text = process.communicate()
                raise SigrokError("sigrok-cli did not stop after SIGINT") from None
            if process.returncode not in EXIT_AFTER_SIGINT:
                raise SigrokError(f"sigrok-cli failed: {error_text.strip()}")
            self.waveform = self._analyser._waveform(self._output, self._channels)
        finally:
            self._discard()
        return self.waveform

    def _discard(self) -> None:
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None
