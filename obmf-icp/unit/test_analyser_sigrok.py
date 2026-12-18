# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The sigrok-cli backend and the equipment built on it, against a stand-in ``sigrok-cli``.

The stand-in is a small Python script that takes the arguments the real one gets and writes the
samples a test gave it (already in the order of the channels asked for), so the command line, the
file handling, the stop with SIGINT and the equipment's reading of the samples are tested.  No
analyser was used: that sigrok-cli accepts these arguments on a given analyser is for the bench.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest
from unit.test_analyser_decode import uart_waveform, write_transfer
from utils.analyser import equipment
from utils.analyser.sigrok import Sigrok, SigrokError
from utils.device_config import AnalyserSettings
from utils.stimulus import PadLevel

STAND_IN = """#!{python}
import json, pathlib, signal, sys, time

arguments = sys.argv[1:]
log = pathlib.Path(__file__).with_suffix(".log")
log.write_text(json.dumps(arguments))
samples = pathlib.Path(__file__).with_suffix(".samples").read_bytes()
output = pathlib.Path(arguments[arguments.index("-o") + 1])
if "--samples" in arguments:
    count = int(arguments[arguments.index("--samples") + 1])
    output.write_bytes(samples[-count:] if len(samples) >= count else samples)
    sys.exit(int(pathlib.Path(__file__).with_suffix(".exit").read_text() or 0))
done = False
def stop(*_):
    global done
    done = True
signal.signal(signal.SIGINT, stop)
while not done:
    time.sleep(0.01)
output.write_bytes(samples)
"""


@pytest.fixture
def analyser(tmp_path: Path) -> AnalyserSettings:
    script = tmp_path / "sigrok-cli"
    script.write_text(STAND_IN.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    script.with_suffix(".exit").write_text("0")
    return AnalyserSettings(
        driver="fx2lafw",
        pads={0: "D0", 1: "D1"},
        scl="D2",
        sda="D3",
        tx="D4",
        connection="1.12",
        samplerate_hz=4_000_000,
        startup_s=0.4,  # the stand-in is a Python script and installs its SIGINT handler late
    )


@pytest.fixture
def sigrok(analyser: AnalyserSettings, tmp_path: Path) -> Sigrok:
    return Sigrok(analyser, executable=str(tmp_path / "sigrok-cli"))


def give_samples(tmp_path: Path, samples: bytes) -> None:
    (tmp_path / "sigrok-cli.samples").write_bytes(samples)


def arguments_given(tmp_path: Path) -> list[str]:
    return json.loads((tmp_path / "sigrok-cli.log").read_text())


def test_the_command_line_names_the_driver_the_rate_and_the_channels_in_bit_order(
    sigrok: Sigrok, tmp_path: Path
) -> None:
    command = sigrok.command(["D3", "D2"], tmp_path / "out.bin", samples=100)

    assert command[1:] == [
        "-d", "fx2lafw:conn=1.12",
        "--config", "samplerate=4000000",
        "--channels", "D2,D3",
        "-O", "binary",
        "-o", str(tmp_path / "out.bin"),
        "--samples", "100",
    ]  # fmt: skip


def test_a_recording_asks_for_a_continuous_capture(sigrok: Sigrok, tmp_path: Path) -> None:
    assert sigrok.command(["D0"], tmp_path / "out.bin", samples=None)[-1] == "--continuous"


def test_a_snapshot_is_the_samples_the_analyser_wrote(sigrok: Sigrok, tmp_path: Path) -> None:
    give_samples(tmp_path, bytes([0b01, 0b01, 0b10, 0b11]))

    waveform = sigrok.snapshot(["D1", "D0"], samples=4)

    assert waveform.channels == ("D0", "D1")
    assert [waveform.final_level("D0"), waveform.final_level("D1")] == [1, 1]
    assert waveform.initial_level("D1") == 0
    assert arguments_given(tmp_path)[-2:] == ["--samples", "4"]


def test_a_snapshot_that_wrote_nothing_is_an_error(sigrok: Sigrok, tmp_path: Path) -> None:
    give_samples(tmp_path, b"")

    with pytest.raises(SigrokError, match="no samples"):
        sigrok.snapshot(["D0"], samples=10)


def test_a_failing_sigrok_cli_is_an_error(sigrok: Sigrok, tmp_path: Path) -> None:
    give_samples(tmp_path, b"\x01")
    (tmp_path / "sigrok-cli.exit").write_text("3")

    with pytest.raises(SigrokError, match="failed"):
        sigrok.snapshot(["D0"], samples=1)


def test_a_missing_sigrok_cli_is_said_so(analyser: AnalyserSettings, tmp_path: Path) -> None:
    missing = Sigrok(analyser, executable=str(tmp_path / "no-such-tool"))

    with pytest.raises(SigrokError, match="not installed"):
        missing.snapshot(["D0"], samples=1)


def test_a_recording_is_stopped_with_sigint_and_gives_what_was_sampled(
    sigrok: Sigrok, tmp_path: Path
) -> None:
    give_samples(tmp_path, bytes([1, 1, 0, 0]))

    with sigrok.recording(["D0"]) as recording:
        assert recording.running
    assert recording.waveform is not None
    assert recording.waveform.edges("D0")[0].sample == 2
    assert not recording.running


def test_the_pad_monitor_reads_the_level_at_the_end_of_a_short_capture(
    analyser: AnalyserSettings, tmp_path: Path
) -> None:
    monitor = equipment.AnalyserPadMonitor(
        Sigrok(analyser, executable=str(tmp_path / "sigrok-cli")), analyser.pads
    )

    give_samples(tmp_path, bytes([0, 1, 1]))
    assert monitor.level(0) is PadLevel.HIGH
    give_samples(tmp_path, bytes([1, 0, 0]))
    assert monitor.level(1) is PadLevel.LOW


def test_a_pad_the_config_does_not_wire_skips_the_test(
    analyser: AnalyserSettings, tmp_path: Path
) -> None:
    monitor = equipment.AnalyserPadMonitor(
        Sigrok(analyser, executable=str(tmp_path / "sigrok-cli")), analyser.pads
    )

    with pytest.raises(pytest.skip.Exception, match="GPIO_INDEX 9"):
        monitor.level(9)


def test_a_pad_record_gives_its_levels_after_the_block_and_not_inside_it(
    analyser: AnalyserSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(equipment, "SETTLE_S", 0)
    give_samples(tmp_path, bytes([1, 1, 0, 0, 1]))
    monitor = equipment.AnalyserPadMonitor(
        Sigrok(analyser, executable=str(tmp_path / "sigrok-cli")), analyser.pads
    )

    with monitor.record(0) as record:
        with pytest.raises(RuntimeError, match="after the 'with' block"):
            record.levels  # noqa: B018 - the read is the point
    assert record.levels == [PadLevel.HIGH, PadLevel.LOW, PadLevel.HIGH]


def test_the_i2c_analyser_decodes_what_the_recording_caught(
    analyser: AnalyserSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(equipment, "SETTLE_S", 0)
    # The drawing has SCL on bit 0 and SDA on bit 1; the stand-in's two channels are D2 and D3.
    drawing = write_transfer(0x50, b"\x00\x42").waveform()
    give_samples(tmp_path, drawing.samples)
    i2c = equipment.AnalyserI2cAnalyser(
        Sigrok(analyser, executable=str(tmp_path / "sigrok-cli")), "D2", "D3"
    )

    i2c.clear()
    transfers = i2c.transfers()
    i2c.close()

    assert [(t.address, t.write, t.outcome) for t in transfers] == [(0x50, b"\x00\x42", "ok")]
    assert i2c.scl_khz() == 100
    assert i2c.scl_pulses_in_last_transfer() == 27
    assert i2c.sda_is_high() and i2c.scl_is_high()


def test_the_i2c_analyser_says_so_when_asked_before_clear(analyser: AnalyserSettings) -> None:
    i2c = equipment.AnalyserI2cAnalyser(Sigrok(analyser), "D2", "D3")

    with pytest.raises(RuntimeError, match=r"clear\(\)"):
        i2c.transfers()


def test_the_line_analyser_measures_the_bit_time_while_the_callback_runs(
    analyser: AnalyserSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(equipment, "SETTLE_S", 0)
    give_samples(tmp_path, uart_waveform(4_000_000 / 115200).samples)
    called = []
    line = equipment.AnalyserLineAnalyser(
        Sigrok(analyser, executable=str(tmp_path / "sigrok-cli")), "D4"
    )

    measured = line.bit_time_s(lambda: called.append(True))

    assert called == [True]
    assert measured == pytest.approx(1 / 115200, rel=0.01)


def test_the_equipment_is_built_only_for_what_the_config_wires() -> None:
    bare = AnalyserSettings(driver="fx2lafw")

    assert equipment.build_pad_monitor(bare) is None
    assert equipment.build_i2c_analyser(bare) is None
    assert equipment.build_line_analyser(bare) is None
