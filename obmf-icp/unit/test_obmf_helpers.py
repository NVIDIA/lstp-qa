# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How the helpers of ``utils/obmf`` behave when the Device answers wrongly or the bench is odd.

Each test names one defect that a helper used to hide (a hang, a silent pass, an error with a
traceback instead of a failure naming the request) and checks the helper now says so.
No Device is involved: the link is a small scripted stand-in.
"""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest
from utils.device_config import UartSettings
from utils.obmf import (
    gpio_config,
    i2c_memory,
    i2c_registers,
    mmio,
    multichannel,
    reserved,
    serial_line,
    serial_settings,
    traffic,
)
from utils.obmf.errors import ObmfError, ObmfUnavailable
from utils.obmf.messages import RESPONSE_BIT, Message, Status, frame, parse_message
from utils.obmf.spdm import session_precedes_first_message
from utils.usb.usb import BulkMessage, Packet

SERIAL = SimpleNamespace(number=5)


def response(channel: int, payload: bytes, status: int = Status.SUCCESS) -> Message:
    raw = struct.pack("<BBH", channel, RESPONSE_BIT | status, len(payload)) + payload
    return parse_message(raw)


# ----------------------------------------------------------------------------- reserved.py


def test_a_response_too_short_for_its_fields_is_a_problem_of_that_request() -> None:
    responses = {
        "MMIO Short Read": response(0, b"\x00"),
        "GPIO Get Values": response(1, b"\x00\x01\x00\x00"),  # command byte and 3 data bytes
        "Serial transmit": response(5, b""),
    }
    problems = reserved.reserved_response_bits_set(responses)
    assert len(problems) == 3
    assert all(name in problem for name, problem in zip(responses, problems, strict=True))


def test_a_request_the_check_does_not_know_fails_instead_of_being_skipped() -> None:
    with pytest.raises(ObmfError, match="no reserved-bit check is defined"):
        reserved.reserved_response_bits_set({"I2C read": response(2, b"\x00")})


def test_a_set_values_response_is_exempt() -> None:
    assert reserved.reserved_response_bits_set({"GPIO Set Values": response(1, b"\x00")}) == []


# ------------------------------------------------------------------------- i2c_registers.py


def test_setting_a_control_bit_does_not_write_back_a_recovery_that_is_still_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = []
    running = i2c_registers.CONTROL_TRIGGER_BUS_RECOVERY | i2c_registers.CONTROL_SCL_STATE
    monkeypatch.setattr(i2c_registers, "read_i2c_control", lambda link, i2c: running)
    monkeypatch.setattr(i2c_registers, "write_i2c_control", lambda link, i2c, v: written.append(v))

    i2c_registers.clear_i2c_status(None, None)
    i2c_registers.clear_control_bits(None, None, i2c_registers.CONTROL_SCL_STATE)

    assert written == [i2c_registers.CONTROL_SCL_STATE | i2c_registers.CONTROL_CLEAR_STATUS, 0]


# ------------------------------------------------------------------------------- mmio.py


def an_mmio_channel(**changes) -> mmio.MmioChannel:
    fields = dict(
        number=1,
        base=0x100,
        max_request=64,
        max_response=64,
        window_base=0x1000,
        window_size=0x100,
        max_read_size=32,
        max_write_size=32,
    )
    return mmio.MmioChannel(**(fields | changes))


def test_a_read_that_returns_no_data_fails_instead_of_looping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mmio, "read_with", lambda *args: response(1, b"\x00\x00"))
    with pytest.raises(ObmfError, match="cannot make progress"):
        mmio.read_span(None, an_mmio_channel(), 0x1000, 8)


def test_a_channel_with_no_room_for_data_fails_a_read_and_a_write() -> None:
    cramped = an_mmio_channel(max_read_size=0, max_write_size=0)
    with pytest.raises(ObmfError, match="no room for a byte"):
        mmio.read_span(None, cramped, 0x1000, 8)
    with pytest.raises(ObmfError, match="no room for a byte"):
        mmio.write_span(None, cramped, 0x1000, b"\x01")


# --------------------------------------------------------------------------- i2c_memory.py


def test_an_eeprom_read_that_returns_no_data_fails_instead_of_looping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = SimpleNamespace(address=0x50, address_size=1)
    monkeypatch.setattr(i2c_memory, "max_read_length", lambda link, i2c: 16)
    monkeypatch.setattr(i2c_memory, "pointer", lambda memory, offset: b"\x00")
    monkeypatch.setattr(
        i2c_memory, "i2c_write_read", lambda *args: SimpleNamespace(status=0, data=b"")
    )
    with pytest.raises(ObmfError, match="cannot make progress"):
        i2c_memory.read_memory(None, None, memory, 0, 4)


def test_an_eeprom_read_with_no_allowed_length_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(i2c_memory, "max_read_length", lambda link, i2c: 0)
    with pytest.raises(ObmfError, match="largest Read Length"):
        i2c_memory.read_memory(None, None, SimpleNamespace(), 0, 4)


# ------------------------------------------------------------------------------ traffic.py


def a_transmit_request(characters: int) -> bytes:
    return frame(SERIAL.number, struct.pack("<BH", 0, characters) + b"A" * characters)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"\x00" + (8).to_bytes(2, "little"), ""),  # ACK, all accepted
        (b"\x01" + (3).to_bytes(2, "little"), ""),  # NACK with back pressure
        (b"\x00" + (3).to_bytes(2, "little"), "ACK, but 3 of the 8"),
        (b"\x01" + (9).to_bytes(2, "little"), "9 characters accepted, only 8 sent"),
        (b"", "no ACK byte"),
    ],
)
def test_a_serial_transmit_response_is_compared_with_its_request(
    payload: bytes, expected: str
) -> None:
    problem = traffic._serial_response_problem(a_transmit_request(8), response(5, payload))
    assert expected in problem
    assert bool(problem) == bool(expected)


def test_the_background_load_reports_a_failed_test_not_a_silent_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_reply(link, *requests):
        raise ObmfError("no response from the Device")

    monkeypatch.setattr(traffic, "send_back_to_back", no_reply)
    monkeypatch.setattr(traffic, "largest_request", lambda channels, which: b"")
    with pytest.raises(ObmfError, match="the background load stopped.*no response"):
        with traffic.saturate_gpio_and_i2c(None, None):
            pass


# -------------------------------------------------------------------------- multichannel.py


def test_data_channels_skip_when_the_gpio_channel_has_no_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_inputs = SimpleNamespace(input_pins=[])
    monkeypatch.setattr(multichannel, "find_gpio_channel", lambda link: no_inputs)
    monkeypatch.setattr(multichannel, "find_i2c_controller_channel", lambda link: object())
    monkeypatch.setattr(multichannel, "find_serial_channel", lambda link: object())
    with pytest.raises(ObmfUnavailable, match="no input"):
        multichannel.find_data_channels(None, SimpleNamespace(channels=[]))


@pytest.mark.parametrize("size", [0, 2, 6, 8])
def test_an_uncommitted_change_rejects_an_invalid_i2c_table_before_writing(
    monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    monkeypatch.setattr(i2c_registers, "read_configuration", lambda link, i2c: bytes(size))
    channels = SimpleNamespace(i2c=None)
    with pytest.raises(ValueError, match=f"I2C configuration must be 7 bytes, got {size}"):
        multichannel.apply_uncommitted_change(None, channels, multichannel.DataChannel.I2C)


# -------------------------------------------------------------------------- serial_settings.py


def test_the_base_configuration_uses_values_the_uart_lists() -> None:
    uart = UartSettings(parity=("even",), stop_bits=(2,), flow_control=("xon_xoff",))
    base = serial_settings.base_setting(uart)
    shipped_default = serial_settings.serial_configuration(
        serial_settings.DEFAULT_BAUD,
        stop_bits=1,
        line_control=serial_settings.line_control("none", "none"),
    )
    assert base.data != shipped_default
    assert base.data == serial_settings.serial_configuration(
        serial_settings.DEFAULT_BAUD,
        stop_bits=2,
        line_control=serial_settings.line_control("even", "xon_xoff"),
    )


def test_a_uart_that_lists_no_parity_cannot_have_a_base_configuration() -> None:
    with pytest.raises(ObmfError, match="lists no parity"):
        serial_settings.base_setting(UartSettings(parity=()))


# ------------------------------------------------------------------------------ serial_line.py


class ScriptedLink:
    """Bulk IN gives the queued messages in order; Bulk OUT is recorded."""

    def __init__(self, *incoming: bytes) -> None:
        self.incoming = list(incoming)
        self.sent: list[bytes] = []
        self.passed_over: list[BulkMessage] = []

    def send_message(self, data: bytes, **kwargs) -> None:
        self.sent.append(data)

    def read_message(self, timeout_s: float) -> BulkMessage:
        if not self.incoming:
            raise serial_line.UsbTimeout("nothing more")
        return BulkMessage((Packet(self.incoming.pop(0), 0.0),), ended_by_zlp=False)


def notify_on(channel: int) -> bytes:
    return frame(channel, struct.pack("<BH", 0, 1) + b"x")


def test_a_request_of_another_channel_is_not_answered_on_the_serial_channel() -> None:
    gpio_notify = frame(1, bytes([4, 7, 0]))
    answer = struct.pack("<BBH", SERIAL.number, RESPONSE_BIT, 3) + b"\x00\x01\x00"
    link = ScriptedLink(gpio_notify, notify_on(SERIAL.number), answer)
    line = serial_line.UartLine(link, SERIAL, "loopback", None)

    message = line.exchange(a_transmit_request(1))

    assert message.channel == SERIAL.number
    assert [m.channel for m in map(parse_message, (b.data for b in link.passed_over))] == [1]
    assert len(line.received.requests) == 1  # only the Serial request was taken
    assert len(link.sent) == 2  # the transmit request and the ACK of the Serial request


def test_collect_leaves_other_channels_messages_to_their_owner() -> None:
    link = ScriptedLink(frame(1, bytes([4, 7, 0])))
    line = serial_line.UartLine(link, SERIAL, "loopback", None)

    line.collect(0.01)

    assert len(link.passed_over) == 1
    assert link.sent == []


# -------------------------------------------------------------------------------- spdm.py


def test_a_session_is_found_on_a_link_with_a_64_byte_packet_and_a_long_message() -> None:
    def spdm(code: int) -> bytes:
        return bytes([0x12, code, 0, 0])

    def grouped_by(max_packet_size: int):
        # KEY_EXCHANGE is 100 bytes: a full 64-byte packet and a 36-byte one.
        key_exchange = spdm(0xE4) + bytes(96)
        packets = [key_exchange[:64], key_exchange[64:]]

        def messages(size: int) -> list[BulkMessage]:
            def message(*parts: bytes) -> BulkMessage:
                return BulkMessage(tuple(Packet(part, 0.0) for part in parts), ended_by_zlp=False)

            first = [message(spdm(0x84)), message(spdm(0xE1))]
            joined = (
                [message(*packets)] if size == 64 else [message(packets[0]), message(packets[1])]
            )
            return [*first, *joined, message(spdm(0xE5)), message(bytes(4))]

        return SimpleNamespace(bulk_out_messages=messages)

    capture = grouped_by(64)
    assert session_precedes_first_message(capture, max_packet_size=64)
    assert not session_precedes_first_message(capture)  # grouped by 512, the tail breaks it


# ------------------------------------------------------------------------------ gpio_config.py


def test_a_field_wider_than_its_size_is_refused_and_the_cached_entry_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = bytes(50)
    configuration = object.__new__(gpio_config.GpioConfiguration)
    configuration.link, configuration.gpio = None, None
    configuration._edited = {}
    monkeypatch.setattr(configuration, "entry", lambda position: entry, raising=False)
    written = []
    monkeypatch.setattr(
        gpio_config, "write_gpio_entry", lambda link, gpio, position, data: written.append(data)
    )

    with pytest.raises(ValueError, match="GPIO_NAME is 32 bytes"):
        configuration.set_at(0, gpio_config.GPIO_NAME, b"n" * 33)

    assert written == []
    assert configuration._edited == {}
