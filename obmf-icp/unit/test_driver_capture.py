# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What ``utils/driver.py`` reads out of a capture of the driver's traffic.

The captures are built here, message by message, the way the driver's discovery reads Channel 0
and then writes it.  They are authored from the register map of Core Table 65, not recorded from
a driver: they show that the readers follow the layout the capture itself contains, and that a
capture without discovery is reported as empty instead of guessed at.
"""

from __future__ import annotations

import struct
from unittest.mock import Mock

import pytest
from driver.i2c import test_driver_i2c_host_notify as notify
from utils.capture_waits import host_requests_on_channel
from utils.checks import Checks
from utils.driver import (
    I2cTransaction,
    _mmio_accesses,
    channel0_writes,
    channel_control_writes,
    channel_layout,
    configuration_data_writes,
    control_accesses,
    discovery_layout,
    exchanges,
    host_answers,
    host_requests,
    i2c_statuses_for,
    i2c_transactions,
    lock_or_commit_writes,
    persist_on_apply_writes,
    problem_lines,
    requests_after_reset,
    longest_time_without_pending_read,
    reserved_bits_set_by_host,
)
from utils.linux.usbmon import InTransfer
from utils.obmf.channel0 import (
    CH_TYPE,
    CHANNEL_OFFSET_TABLE,
    CONFIG_CONTROL,
    ERRATA1_HEADER,
    CONFIG_STATUS,
    NUM_OF_CHANNELS,
    OBMF_VER,
    ChannelType,
)
from utils.obmf.messages import HEADER, MMIO_SHORT_READ, Status, frame, short_read, short_write
from utils.usb.usb import Packet, UsbLocation

I2C_BASE, GPIO_BASE = 0x100, 0x200
I2C_CHANNEL = 1  # the channel `frame(1, ...)` addresses
CH_CONTROL = ERRATA1_HEADER.control
CH_SPECIFIC_CONTROL = ERRATA1_HEADER.specific_control
CH_CONFIGURATION_DATA = ERRATA1_HEADER.configuration_data


class FakeCapture:
    """A ``UsbCapture`` that holds the packets a test put in it, one message per packet."""

    shows_zero_length_packets = False

    def __init__(self) -> None:
        self.out: list[Packet] = []
        self.into: list[Packet] = []
        self.clock = 0.0

    def __enter__(self) -> FakeCapture:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def bulk_out(self) -> list[Packet]:
        return self.out

    def bulk_in(self) -> list[Packet]:
        return self.into

    def interrupt_in(self) -> list[Packet]:
        return []

    def control_requests(self) -> list[bytes]:
        return []

    def exchange(
        self, request: bytes, response: bytes | None, *, status: int = Status.SUCCESS
    ) -> None:
        """The Host sends ``request``; the Device answers with ``response`` (or not at all)."""
        self.clock += 0.001
        self.out.append(Packet(request, self.clock))
        if response is not None:
            self.clock += 0.001
            channel = request[0]
            header = HEADER.pack(channel, 0x80 | status, len(response))
            self.into.append(Packet(header + response, self.clock))

    def read(self, address: int, data: bytes) -> None:
        """A Channel 0 Short Read at ``address`` that the Device answered with ``data``."""
        self.exchange(short_read(address, len(data)), bytes([MMIO_SHORT_READ, 0]) + data)

    def write(self, address: int, data: bytes) -> None:
        self.exchange(short_write(address, data), bytes([0, 0]))


def capture_with_discovery() -> FakeCapture:
    """The reads a driver makes to find two channels: I2C Controller (1) and GPIO (2)."""
    capture = FakeCapture()
    capture.read(NUM_OF_CHANNELS, b"\x02")
    capture.read(CHANNEL_OFFSET_TABLE, struct.pack("<II", I2C_BASE, GPIO_BASE))
    capture.read(I2C_BASE + CH_TYPE, bytes([ChannelType.I2C_CONTROLLER, 1]))
    capture.read(GPIO_BASE + CH_TYPE, bytes([ChannelType.GPIO, 2]))
    return capture


def test_the_layout_is_what_the_drivers_own_reads_found() -> None:
    layout = channel_layout(capture_with_discovery())

    assert [(slot.number, slot.type, slot.base) for slot in layout] == [
        (1, ChannelType.I2C_CONTROLLER, I2C_BASE),
        (2, ChannelType.GPIO, GPIO_BASE),
    ]


def test_a_read_of_the_right_length_elsewhere_is_not_the_channel_table() -> None:
    capture = FakeCapture()
    capture.read(NUM_OF_CHANNELS, b"\x01")
    capture.read(0x80, struct.pack("<I", I2C_BASE))
    capture.read(I2C_BASE, bytes([ChannelType.I2C_CONTROLLER, 1]))

    assert channel_layout(capture) == []


@pytest.mark.parametrize("last_base", [0, I2C_BASE, CHANNEL_OFFSET_TABLE])
def test_a_bad_table_entry_invalidates_discovery(last_base: int) -> None:
    capture = capture_with_discovery()
    capture.read(CHANNEL_OFFSET_TABLE + 4, struct.pack("<I", last_base))

    assert channel_layout(capture) == []


def test_runtime_config_disable_is_not_reserved() -> None:
    capture = capture_with_discovery()
    capture.write(I2C_BASE + CH_CONTROL, b"\x21\x00")

    assert reserved_bits_set_by_host(capture) == []


def test_config_control_is_checked_even_without_channel_discovery() -> None:
    capture = FakeCapture()
    capture.write(CONFIG_CONTROL, b"\x20")
    capture.write(CONFIG_STATUS, b"\xff\xff")

    assert reserved_bits_set_by_host(capture) == ["CONFIG_CONTROL written 20, bits 15:5"]
    assert lock_or_commit_writes(capture) == []


def test_a_capture_that_began_after_discovery_has_no_layout() -> None:
    capture = FakeCapture()
    capture.write(I2C_BASE + CH_CONTROL, b"\x01")

    assert channel_layout(capture) == []
    assert channel_control_writes(capture) == []  # nothing says where CHANNEL_CONTROL is
    assert configuration_data_writes(capture, ChannelType.GPIO) == []
    assert control_accesses(capture, ChannelType.GPIO) == []


def test_every_short_write_is_listed_in_order() -> None:
    capture = capture_with_discovery()
    capture.write(I2C_BASE + CH_CONTROL, b"\x01")
    capture.write(CONFIG_CONTROL, b"\x04\x00")

    assert channel0_writes(capture) == [
        (I2C_BASE + CH_CONTROL, b"\x01"),
        (CONFIG_CONTROL, b"\x04\x00"),
    ]


def test_a_truncated_write_keeps_its_declared_length_and_captured_prefix() -> None:
    capture = FakeCapture()
    data = bytes(range(64))
    capture.exchange(short_write(0x12345678, data)[:32], None)
    (access,) = _mmio_accesses(capture)
    assert access.address == 0x12345678
    assert access.length == len(data)
    assert access.data == data[:22]


def test_an_incomplete_version_read_is_not_discovery() -> None:
    capture = FakeCapture()
    capture.exchange(short_read(OBMF_VER, 2)[:-1], None)
    assert requests_after_reset(capture) == []
    assert _mmio_accesses(capture) == []


def test_a_failed_read_supplies_no_discovery_data() -> None:
    capture = FakeCapture()
    capture.exchange(short_read(NUM_OF_CHANNELS, 1), b"\x00\x00\x02", status=Status.INVALID)
    (access,) = _mmio_accesses(capture)
    assert access.data == b""


@pytest.mark.parametrize("delivered", [False, True])
def test_host_notify_needs_the_request_on_bulk_in(
    monkeypatch: pytest.MonkeyPatch, delivered: bool
) -> None:
    capture = FakeCapture()
    capture.write(CONFIG_CONTROL, b"\x00")  # before the notification, not an answer

    def send(request: bytes) -> None:
        assert request == frame(I2C_CHANNEL, b"\x04\x2c\x00\x00\xef\xbe")
        if delivered:
            capture.into.append(Packet(request, 1.0))
        response = HEADER.pack(I2C_CHANNEL, 0x80, 4) + b"\x04\x00\x00\x00"
        capture.out.append(Packet(response, 1.1))

    monkeypatch.setattr(notify, "RESPONSE_BOUND_S", 0)
    simulator = Mock(send_request_to_host=send)
    checks = Checks()
    notify.test_host_answers_host_notify(I2C_CHANNEL, capture, simulator, checks)
    if delivered:
        checks.assert_all()
    else:
        assert "Bulk IN" in checks.failures()[0]


@pytest.mark.parametrize(
    "reply, known_issue",
    [
        pytest.param(None, False, id="no-answer"),
        pytest.param(HEADER.pack(I2C_CHANNEL, 0x83, 1) + b"\x04", True, id="busy-echo"),
        pytest.param(HEADER.pack(I2C_CHANNEL + 1, 0x83, 1) + b"\x04", False, id="wrong-channel"),
        pytest.param(HEADER.pack(I2C_CHANNEL, 0x83, 4) + b"\x04", False, id="truncated"),
    ],
)
def test_only_the_busy_command_echo_is_ki7(
    monkeypatch: pytest.MonkeyPatch, reply: bytes | None, known_issue: bool
):
    capture = FakeCapture()

    def send(request: bytes) -> None:
        capture.into.append(Packet(request, 1.0))
        if reply:
            capture.out.append(Packet(reply, 1.1))

    monkeypatch.setattr(notify, "RESPONSE_BOUND_S", 0)
    simulator = Mock(send_request_to_host=send)
    checks = Checks()
    if known_issue:
        with pytest.raises(notify.UnsupportedHostNotify, match="I2CC-068"):
            notify.test_host_answers_host_notify(I2C_CHANNEL, capture, simulator, checks)
    else:
        notify.test_host_answers_host_notify(I2C_CHANNEL, capture, simulator, checks)
        assert checks.failures()


def test_channel_control_writes_are_the_writes_to_a_channel_control_register() -> None:
    capture = capture_with_discovery()
    capture.write(GPIO_BASE + CH_CONTROL, b"\x05")
    capture.write(CONFIG_CONTROL, b"\x04\x00")

    assert channel_control_writes(capture) == [(GPIO_BASE + CH_CONTROL, b"\x05")]


def test_configuration_data_writes_stay_inside_the_channel_that_was_asked_for() -> None:
    capture = capture_with_discovery()
    capture.write(I2C_BASE + CH_CONFIGURATION_DATA, b"\x01" * 4)
    capture.write(GPIO_BASE + CH_CONFIGURATION_DATA, b"\x02" * 4)
    capture.write(GPIO_BASE + CH_CONFIGURATION_DATA + 8, b"\x03" * 4)

    writes = configuration_data_writes(capture, ChannelType.GPIO)

    assert [(w.address, w.data) for w in writes] == [
        (GPIO_BASE + CH_CONFIGURATION_DATA, b"\x02" * 4),
        (GPIO_BASE + CH_CONFIGURATION_DATA + 8, b"\x03" * 4),
    ]


def test_a_channel_type_that_is_not_in_the_layout_has_no_configuration_writes() -> None:
    capture = capture_with_discovery()
    capture.write(GPIO_BASE + CH_CONFIGURATION_DATA, b"\x02")

    assert configuration_data_writes(capture, ChannelType.SERIAL) == []


def test_control_accesses_keep_the_read_that_came_before_a_write() -> None:
    capture = capture_with_discovery()
    capture.read(GPIO_BASE + CH_SPECIFIC_CONTROL, b"\x06")
    capture.write(GPIO_BASE + CH_SPECIFIC_CONTROL, b"\x07")

    read, write = control_accesses(capture, ChannelType.GPIO)

    assert (read.is_write, read.value) == (False, 6)
    assert (write.is_write, write.value, write.read_before) == (True, 7, read)


def test_runtime_capture_uses_probe_addresses_but_not_probe_reads(monkeypatch) -> None:
    probe = capture_with_discovery()
    probe.read(I2C_BASE + CH_SPECIFIC_CONTROL, b"\x00")
    bind = Mock()
    monkeypatch.setattr("utils.driver.rebind_driver", bind)
    layout = discovery_layout(LOCATION, probe, ChannelType.I2C_CONTROLLER)
    bind.assert_called_once_with(LOCATION)

    runtime = FakeCapture()
    runtime.write(GPIO_BASE + CH_CONFIGURATION_DATA, b"gpio")
    runtime.write(I2C_BASE + CH_SPECIFIC_CONTROL, b"\x04")
    (write,) = configuration_data_writes(runtime, ChannelType.GPIO, layout)
    assert write.data == b"gpio"
    (access,) = control_accesses(runtime, ChannelType.I2C_CONTROLLER, layout)
    assert access.is_write and access.read_before is None


def test_missing_discovery_is_not_a_missing_runtime_write(monkeypatch) -> None:
    monkeypatch.setattr("utils.driver.rebind_driver", Mock())
    with pytest.raises(pytest.fail.Exception, match="discovery capture"):
        discovery_layout(LOCATION, FakeCapture(), ChannelType.GPIO)


def test_a_clean_capture_has_no_reserved_bits_set() -> None:
    capture = capture_with_discovery()
    capture.write(I2C_BASE + CH_CONTROL, b"\x01")
    capture.exchange(frame(1, b"\x01\x50\x00\x00\x00"), b"\x00")

    assert reserved_bits_set_by_host(capture) == []


def test_reserved_bits_the_host_set_are_named() -> None:
    capture = capture_with_discovery()
    capture.write(I2C_BASE + CH_CONTROL, b"\xe1\x00")  # bits 7:6
    capture.write(CONFIG_CONTROL, b"\x24\x00")  # bit 5

    problems = reserved_bits_set_by_host(capture)

    assert any("CHANNEL_CONTROL of channel 1" in problem for problem in problems)
    assert any("CONFIG_CONTROL" in problem for problem in problems)


def test_byte_one_of_a_request_is_reserved() -> None:
    capture = capture_with_discovery()
    capture.exchange(bytes([1, 0x20, 1, 0, 0x01]), None)

    assert any("byte 1 of a request to channel 1" in p for p in reserved_bits_set_by_host(capture))


def test_a_response_goes_with_the_request_of_its_channel_in_order() -> None:
    capture = FakeCapture()
    capture.exchange(frame(1, b"\x01\x50"), b"\x00")
    capture.exchange(frame(1, b"\x01\x51"), None)  # never answered
    capture.exchange(frame(2, b"\x07"), b"\x00", status=Status.INVALID)

    first, second, third = exchanges(capture)

    assert first.response is not None and first.response.status == Status.SUCCESS
    assert second.response is None
    assert third.response is not None and third.response.status == Status.INVALID
    assert [e.position for e in (first, second, third)] == [0, 1, 2]


def test_host_answers_are_not_requests_or_reserved_bit_violations() -> None:
    capture = FakeCapture()
    capture.exchange(frame(1, b"\x01\x50"), b"\x00")
    answer = HEADER.pack(0, 0x80 | Status.NOT_READY, 1) + b"\x00"
    capture.out.append(Packet(answer, 1.0))

    assert [m.channel for m in host_requests(capture)] == [1]
    assert host_requests_on_channel(capture, 0) == 0
    assert host_requests_on_channel(capture, 1) == 1
    assert [m.raw for m in host_answers(capture)] == [answer]
    assert reserved_bits_set_by_host(capture) == []


def test_i2c_statuses_follow_the_address_of_each_request() -> None:
    capture = capture_with_discovery()
    capture.exchange(frame(1, b"\x01\x50\x01\x00"), b"\x00")
    capture.exchange(frame(1, b"\x01\x51\x01\x00"), b"\x00", status=Status.PERMANENT_ERROR)
    capture.exchange(frame(1, b"\x01\x50\x01\x00"), b"\x00", status=Status.TIMEOUT)

    assert i2c_statuses_for(capture, I2C_CHANNEL, 0x50) == [Status.SUCCESS, Status.TIMEOUT]
    assert i2c_statuses_for(capture, I2C_CHANNEL, 0x51) == [Status.PERMANENT_ERROR]


def test_an_i2c_transaction_shows_what_the_target_is_asked_and_what_it_answers() -> None:
    capture = capture_with_discovery()
    # command 3 (write-read) to 0x50: write 0x20, read 3; the response holds 3 data bytes
    capture.exchange(
        frame(1, bytes([3, 0x50, 3, 0]) + b"\x20"), bytes([3, 3, 0, 0, 0x20, 0x21, 0x22])
    )
    # command 1 (write) to 0x50 of 0x20 0xA5, and a write to another address
    capture.exchange(frame(1, bytes([1, 0x50, 0, 0]) + b"\x20\xa5"), bytes([1, 0, 0, 0]))
    capture.exchange(frame(1, bytes([1, 0x51, 0, 0]) + b"\x01"), bytes([1, 0, 0, 0]))

    assert i2c_transactions(capture, I2C_CHANNEL, 0x50) == [
        I2cTransaction(3, b"\x20", 3, Status.SUCCESS, bytes([0x20, 0x21, 0x22])),
        I2cTransaction(1, b"\x20\xa5", 0, Status.SUCCESS, b""),
    ]


def test_a_transaction_with_no_stop_is_the_same_command() -> None:
    capture = capture_with_discovery()
    capture.exchange(frame(1, bytes([0x83, 0x50, 1, 0]) + b"\x00"), bytes([3, 1, 0, 0, 7]))

    assert i2c_transactions(capture, I2C_CHANNEL, 0x50)[0].command == 3


def test_a_failed_or_unanswered_transaction_has_no_data() -> None:
    capture = capture_with_discovery()
    capture.exchange(frame(1, bytes([0, 0x33, 1, 0])), b"", status=0x43)
    capture.exchange(frame(1, bytes([0, 0x33, 1, 0])), None)

    assert i2c_transactions(capture, I2C_CHANNEL, 0x33) == [
        I2cTransaction(0, b"", 1, 0x43, b""),
        I2cTransaction(0, b"", 1, None, b""),
    ]


def read(submitted: float, completed: float | None) -> InTransfer:
    return InTransfer(submitted, completed, None if completed is None else 0)


def test_a_read_that_is_always_pending_leaves_no_gap() -> None:
    transfers = [read(0.0, 0.5), read(0.4, 1.0), read(0.9, None)]

    assert longest_time_without_pending_read(transfers) == 0


def test_the_longest_gap_is_between_a_completion_and_the_next_submit() -> None:
    transfers = [read(0.0, 0.5), read(0.52, 1.0), read(1.1, None)]

    assert longest_time_without_pending_read(transfers) == pytest.approx(0.1)


def test_no_transfers_means_no_gap() -> None:
    assert longest_time_without_pending_read([]) == 0


# ---- readers that look for one kind of write or request


def test_discovery_after_a_reset_runs_from_obmf_ver_to_the_first_other_channel() -> None:
    capture = FakeCapture()
    capture.read(OBMF_VER, b"\x00\x01\x00\x00")
    capture.read(NUM_OF_CHANNELS, b"\x02")
    capture.exchange(frame(1, bytes(2)), bytes(2))
    capture.read(OBMF_VER, b"\x00\x01\x00\x00")  # a later read is not the start

    requests = requests_after_reset(capture)

    assert [item.message.channel for item in requests] == [0, 0, 1]


def test_a_capture_without_an_obmf_ver_read_has_no_discovery_after_a_reset() -> None:
    capture = FakeCapture()
    capture.exchange(frame(1, bytes(2)), bytes(2))

    assert requests_after_reset(capture) == []


def test_lock_and_commit_writes_are_the_writes_that_set_those_bits() -> None:
    capture = capture_with_discovery()
    capture.write(CONFIG_CONTROL, b"\x04\x00")  # apply only
    capture.write(CONFIG_CONTROL, b"\x08\x00")  # lock request
    capture.write(CONFIG_CONTROL, b"\x10\x00")  # commit
    capture.write(GPIO_BASE + CH_CONTROL, b"\x05")  # enable and apply
    capture.write(GPIO_BASE + CH_CONTROL, b"\x08")  # lock request on a channel

    writes = lock_or_commit_writes(capture)

    assert [(w.address, w.data) for w in writes] == [
        (CONFIG_CONTROL, b"\x08\x00"),
        (CONFIG_CONTROL, b"\x10\x00"),
        (GPIO_BASE + CH_CONTROL, b"\x08"),
    ]


def test_persist_on_apply_writes_are_the_config_control_writes_with_bit_1() -> None:
    capture = capture_with_discovery()
    capture.write(CONFIG_CONTROL, b"\x06\x00")
    capture.write(CONFIG_CONTROL, b"\x04\x00")

    assert [w.data for w in persist_on_apply_writes(capture)] == [b"\x06\x00"]


LOCATION = UsbLocation(1, (2,), "1-2:1.0")


def test_the_log_is_clean_when_it_has_only_ordinary_driver_lines() -> None:
    lines = [f"[1.0] obmf {LOCATION.sysfs_name}: registered gpiochip", "[2.0] usb 1-2: reset"]

    assert problem_lines(lines, LOCATION) == []


def test_oopses_warnings_and_driver_errors_are_problems() -> None:
    mine = f"[3.0] obmf {LOCATION.sysfs_name}: transfer failed: -71"
    other = "[4.0] obmf 9-9:1.0: error on another device"
    lines = ["[1.0] BUG: unable to handle", "[2.0] WARNING: CPU: 1", mine, other]

    assert problem_lines(lines, LOCATION) == lines[:3]


def test_auxiliary_device_errors_are_attributed_even_after_unplug() -> None:
    lines = [
        "gpio-obmf obmf.gpio.7: command failed",
        "i2c-obmf obmf.i2c.12: transfer error",
        "gpio-obmf obmf.gpio.17: command failed",
        "obmf_tty obmf.serial.2: tty registered",
    ]
    names = {"obmf.gpio.7", "obmf.i2c.12", "obmf.serial.2"}
    assert problem_lines(lines, LOCATION, names) == lines[:2]
