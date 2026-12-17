# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulator's trace: what it prints for requests, responses, resets and its own decisions."""

from __future__ import annotations

import io
import struct
from collections.abc import Iterator
from pathlib import Path

import pytest
from simulator import registers as reg
from simulator import trace
from simulator.config import load_hub_settings
from simulator.device import Device
from simulator.messages import Message

GPIO = 1  # channel number in simulator_usb_hub.yaml


@pytest.fixture
def hub() -> Device:
    return Device(load_hub_settings())


@pytest.fixture(autouse=True)
def quiet_trace() -> Iterator[None]:
    """Every test starts with the trace off and on stderr, and leaves the session's trace alone."""
    with trace.isolated():
        yield


@pytest.fixture
def traced() -> Iterator[io.StringIO]:
    """The trace of the test, as text; traffic and decisions both."""
    with trace.captured() as text:
        yield text


def send(hub: Device, channel: int, payload: bytes) -> None:
    hub.handle(Message(channel, 0, False, payload))


def short_read(hub: Device, address: int, length: int) -> None:
    send(hub, 0, bytes([reg.SHORT_READ, 0]) + struct.pack("<IH", address, length))


def short_write(hub: Device, address: int, data: bytes) -> None:
    send(hub, 0, bytes([reg.SHORT_WRITE, 0]) + struct.pack("<I", address) + data)


def printed(traced: io.StringIO) -> str:
    """What the trace has written since the last call."""
    text = traced.getvalue()
    traced.seek(0)
    traced.truncate()
    return text


def test_the_trace_names_the_vendor_and_channel_offsets(hub: Device, traced: io.StringIO) -> None:
    # Errata 1 issue 7, Table 64.
    short_read(hub, 0x2C, 4)
    short_read(hub, 0x30, 4)
    text = printed(traced)

    assert "VENDOR_CONFIGURATION_OFFSET (0x002c" in text
    assert "CHANNEL_OFFSET[0] (0x0030" in text


def test_nothing_is_printed_by_default(hub: Device, capsys: pytest.CaptureFixture[str]) -> None:
    short_read(hub, reg.OBMF_VER, 2)
    assert capsys.readouterr().err == ""


def test_a_read_shows_the_register_name_and_the_bit_names_of_its_value(
    hub: Device, traced: io.StringIO
) -> None:
    short_read(hub, reg.CONFIG_STATUS, 2)
    text = printed(traced)
    assert ">> ch0 Short Read CONFIG_STATUS (0x0028, 2 byte(s))" in text
    assert "<< ch0 SUCCESS CONFIG_STATUS = 25 00 [" in text
    for bit in ("LOCK_SUPPORTED", "RUNTIME_SUPPORTED", "CONFIG_VALID"):
        assert bit in text


def test_a_write_to_config_control_names_the_errata_1_bits(
    hub: Device, traced: io.StringIO
) -> None:
    short_write(
        hub,
        reg.CONFIG_CONTROL,
        struct.pack("<H", reg.RUNTIME_CONFIG_DISABLE | reg.APPLY_CONFIGURATION),
    )
    text = printed(traced)
    assert ">> ch0 Short Write CONFIG_CONTROL" in text
    assert "RUNTIME_CONFIG_DISABLE" in text
    assert "APPLY_CONFIGURATION" in text


def test_a_write_to_a_channel_control_shows_what_the_device_decided(
    hub: Device, traced: io.StringIO
) -> None:
    control = reg.channel_slot(0) + reg.ERRATA1_HEADER.control
    short_write(hub, control, bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY]))
    text = printed(traced)
    assert "= 05 [ENABLE|APPLY]" in text
    assert "ch1 HUB_GPIO: enabled" in text
    assert "ch1 HUB_GPIO: applying the buffered configuration now" in text
    assert "ch1 HUB_GPIO: accepted, the configuration is in effect" in text


def test_a_rejected_apply_says_why(hub: Device, traced: io.StringIO) -> None:
    slot = reg.channel_slot(0)
    short_write(
        hub, slot + reg.ERRATA1_HEADER.configuration_data + 2, struct.pack("<H", 0x1002)
    )  # bits 15:12 set
    short_write(
        hub, slot + reg.ERRATA1_HEADER.control, bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY])
    )
    assert "REJECTED (entry 0: GPIO_INDEX 4098)" in printed(traced)


def test_a_channel_reset_says_what_it_reloads(hub: Device, traced: io.StringIO) -> None:
    control = reg.channel_slot(0) + reg.ERRATA1_HEADER.control
    short_write(hub, control, bytes([reg.CONTROL_RESET]))
    text = printed(traced)
    assert "ch1 HUB_GPIO: channel reset now" in text
    assert "reloading the default configuration" in text


def test_a_gpio_request_is_decoded(hub: Device, traced: io.StringIO) -> None:
    control = reg.channel_slot(0) + reg.ERRATA1_HEADER.control
    short_write(hub, control, bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY]))
    printed(traced)
    send(hub, GPIO, bytes([0]) + struct.pack("<HH", 1, 3))  # Get Values of GPIO 1 and 3
    text = printed(traced)
    assert ">> ch1 Get Values GPIO1, GPIO3" in text
    assert "<< ch1 SUCCESS Get Values GPIO1=0, GPIO3=0" in text


def test_a_write_to_a_read_only_register_says_it_was_ignored(
    hub: Device, traced: io.StringIO
) -> None:
    short_write(hub, reg.OBMF_VER, b"\x07\x07")
    assert "2 byte(s) of the write ignored: read-only or reserved" in printed(traced)


def test_a_request_to_a_disabled_channel_says_why_it_is_not_ready(
    hub: Device, traced: io.StringIO
) -> None:
    send(hub, GPIO, bytes([0]) + struct.pack("<H", 1))
    text = printed(traced)
    assert "ch1 HUB_GPIO is not ready: disabled" in text
    assert "<< ch1 NOT_READY (0x03)" in text


def test_a_device_reset_is_marked(hub: Device, traced: io.StringIO) -> None:
    hub.reset()
    assert "!! Device reset: name 'OBMF-ICP USB Hub App Node'" in printed(traced)


def test_traffic_only_leaves_out_the_decisions(
    hub: Device, capsys: pytest.CaptureFixture[str]
) -> None:
    trace.enable(logic_too=False)
    control = reg.channel_slot(0) + reg.ERRATA1_HEADER.control

    short_write(hub, control, bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY]))

    text = capsys.readouterr().err
    assert ">> ch0 Short Write" in text
    assert "applying the buffered configuration" not in text


def test_trace_file_gets_the_trace_and_stderr_stays_quiet(
    hub: Device, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "trace.log"
    trace.write_to_file(path)
    trace.enable()

    short_read(hub, reg.OBMF_VER, 2)
    trace.close_file()

    assert ">> ch0 Short Read" in path.read_text()
    assert capsys.readouterr().err == ""


def test_trace_goes_to_stderr_again_after_the_file_is_closed(
    hub: Device, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    trace.write_to_file(tmp_path / "trace.log")
    trace.close_file()
    trace.enable()

    short_read(hub, reg.OBMF_VER, 2)

    assert ">> ch0 Short Read" in capsys.readouterr().err


def test_a_span_that_starts_inside_a_register_is_not_decoded_as_its_flags(
    hub: Device, traced: io.StringIO
) -> None:
    # CONFIG_STATUS is 2 bytes: a read that starts on its second byte is not the register's flags
    short_read(hub, reg.CONFIG_STATUS, 2)
    status_text = printed(traced)
    short_read(hub, reg.CONFIG_STATUS + 1, 1)
    middle_text = printed(traced)

    assert "RUNTIME_SUPPORTED" in status_text
    assert "RUNTIME_SUPPORTED" not in middle_text


# ---------------------------------------------------------------- a trace that cannot be written
class BrokenStream(io.StringIO):
    """A trace file whose disk is full."""

    def write(self, text: str) -> int:
        raise OSError(28, "No space left on device")


def test_a_trace_file_that_cannot_be_written_falls_back_to_stderr(
    hub: Device, capsys: pytest.CaptureFixture[str]
) -> None:
    trace._file = BrokenStream()  # what ``write_to_file`` leaves, with a disk that is then full
    trace.enable()

    short_read(hub, reg.OBMF_VER, 2)  # must not raise: a trace failure is not a USB failure

    text = capsys.readouterr().err
    assert "the trace file cannot be written" in text
    assert ">> ch0 Short Read" in text  # the line that failed is not lost
    assert trace._file is None


def test_a_stderr_that_cannot_be_written_turns_the_trace_off(
    hub: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stderr", BrokenStream())
    trace.enable()

    short_read(hub, reg.OBMF_VER, 2)  # must not raise

    assert not trace.traffic.enabled and not trace.logic.enabled


def test_captured_gives_the_text_and_leaves_the_session_trace_as_it_was(
    hub: Device, tmp_path: Path
) -> None:
    session_file = tmp_path / "session.log"
    trace.write_to_file(session_file)
    trace.enable(logic_too=False)

    with trace.captured() as text:
        short_read(hub, reg.OBMF_VER, 2)
    short_read(hub, reg.OBMF_VER, 2)
    trace.close_file()

    assert ">> ch0 Short Read" in text.getvalue()
    assert "applying" not in text.getvalue()
    assert session_file.read_text().count(">> ch0 Short Read") == 1  # only the one after the block
    assert trace.traffic.enabled and not trace.logic.enabled
