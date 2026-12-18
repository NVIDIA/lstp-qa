# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""usbmon's binary interface, and the messages built from it.

The records are authored from ``struct usbmon_packet`` in ``Documentation/usb/usbmon.rst``, not
captured from a machine: that the layout here is the kernel's has not been checked on hardware.
"""

from __future__ import annotations

import ctypes
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from utils.linux import usbmon
from utils.linux.sysfs import wait_until
from utils.linux.usbmon import (
    BINARY_HEADER,
    URB_ZERO_PACKET,
    InTransfer,
    UsbmonCapture,
    bulk_out_messages,
    packets_of,
    parse_binary,
)
from utils.usb.usb import Packet, UsbError, UsbLocation

LOCATION = UsbLocation(bus=1, ports=(2,), sysfs_name="1-2:1.2")
PACKET_SIZE = 64


def record(
    *,
    kind: str = "S",
    transfer: int = 3,
    endpoint: int = 0x02,
    device: int = 5,
    data: bytes = b"",
    length: int | None = None,
    flags: int = 0,
    setup: bytes | None = None,
    seconds: int = 1,
    microseconds: int = 250,
    ident: int = 0xFFFF0001,
) -> bytes:
    """One usbmon_packet, 64 bytes of header followed by the data."""
    header = BINARY_HEADER.pack(
        ident,
        ord(kind),
        transfer,
        endpoint,
        device,
        1,  # bus
        0 if setup else ord("-"),  # flag_setup: 0 means the setup packet is valid
        0 if data else ord("<"),  # flag_data
        seconds,
        microseconds,
        -115 if kind == "S" else 0,
        len(data) if length is None else length,
        len(data),
        setup or bytes(8),
        0,
        0,
        flags,
        0,
    )
    return header + data


def test_the_header_is_64_bytes_long() -> None:
    assert BINARY_HEADER.size == 64


def test_a_bulk_out_submit_gives_its_direction_endpoint_and_data() -> None:
    events, rest = parse_binary(record(data=b"\x01\x02\x03\x04"))

    [event] = events
    assert (event.event, event.transfer, event.direction) == ("S", "B", "o")
    assert (event.bus, event.device, event.endpoint) == (1, 5, 2)
    assert event.data == b"\x01\x02\x03\x04"
    assert rest == b""


def test_an_in_endpoint_is_told_by_its_top_bit() -> None:
    [event] = parse_binary(record(kind="C", endpoint=0x81, data=b"abcd"))[0]

    assert (event.direction, event.endpoint) == ("i", 1)


def test_the_time_is_in_microseconds_from_both_words_of_the_timestamp() -> None:
    [event] = parse_binary(record(seconds=5_000_000_000, microseconds=7))[0]

    assert event.time_us == 5_000_000_000 * 1_000_000 + 7


def test_the_zero_packet_flag_of_the_urb_is_kept() -> None:
    [plain, asked] = parse_binary(record(data=b"ab") + record(data=b"cd", flags=URB_ZERO_PACKET))[0]

    assert (plain.flags & URB_ZERO_PACKET, asked.flags & URB_ZERO_PACKET) == (0, URB_ZERO_PACKET)


def test_a_control_submit_gives_its_setup_bytes() -> None:
    setup = bytes([0x21, 0x09, 0, 0, 2, 0, 0, 0])

    [event] = parse_binary(record(transfer=2, endpoint=0, setup=setup))[0]

    assert (event.transfer, event.setup) == ("C", setup)


def test_a_transfer_longer_than_the_kept_data_still_reports_its_length() -> None:
    [event] = parse_binary(record(data=bytes(10), length=500))[0]

    assert (event.length, len(event.data)) == (500, 10)


def test_a_record_cut_short_waits_for_the_rest_of_it() -> None:
    whole = record(data=bytes(100))

    events, rest = parse_binary(whole[:80])
    assert (events, rest) == ([], whole[:80])

    events, rest = parse_binary(rest + whole[80:])
    assert len(events) == 1
    assert rest == b""


def test_two_records_and_the_start_of_a_third_are_split_correctly() -> None:
    first, second, third = (record(data=b"a" * 5), record(data=b"b" * 6), record(data=b"c" * 7))

    events, rest = parse_binary(first + second + third[:70])

    assert [event.data for event in events] == [b"a" * 5, b"b" * 6]
    assert rest == third[:70]


def test_a_record_of_a_kind_that_is_not_an_event_is_left_out() -> None:
    assert parse_binary(record(kind="?"))[0] == []


def test_the_packets_of_a_device_carry_the_zero_packet_flag_of_each_bulk_out() -> None:
    events, _ = parse_binary(
        record(data=bytes(64), flags=URB_ZERO_PACKET) + record(data=bytes(10), microseconds=500)
    )

    lists = packets_of(events, bus=1, device=5, start_us=0)

    assert [packet.zero_packet for packet in lists["bulk_out"]] == [True, False]


# ------------------------------------------------------------------ messages from the URBs


def urbs(*specs: tuple[int, bool]) -> list[Packet]:
    """Bulk OUT URBs of (length, URB_ZERO_PACKET), as the capture lists them."""
    events = []
    for index, (length, asked) in enumerate(specs):
        flags = URB_ZERO_PACKET if asked else 0
        data = bytes(length)
        events += parse_binary(record(data=data, flags=flags, microseconds=index))[0]
    return packets_of(events, bus=1, device=5, start_us=0)["bulk_out"]


def lengths(message) -> list[int]:
    return [len(packet.data) for packet in message.packets]


def test_a_short_last_packet_ends_a_message_without_a_zero_length_packet() -> None:
    [message] = bulk_out_messages(urbs((PACKET_SIZE + 1, False)), PACKET_SIZE)

    assert lengths(message) == [PACKET_SIZE, 1]
    assert message.ended_by_zlp is False
    assert message.unfinished is False


def test_a_full_message_with_the_zero_packet_flag_ends_with_a_zero_length_packet() -> None:
    [message] = bulk_out_messages(urbs((2 * PACKET_SIZE, True)), PACKET_SIZE)

    assert lengths(message) == [PACKET_SIZE, PACKET_SIZE, 0]
    assert message.ended_by_zlp is True


def test_a_full_message_without_the_flag_is_left_unfinished() -> None:
    [message] = bulk_out_messages(urbs((PACKET_SIZE, False)), PACKET_SIZE)

    assert lengths(message) == [PACKET_SIZE]
    assert (message.ended_by_zlp, message.unfinished) == (False, True)


def test_the_flag_on_a_message_that_is_not_full_adds_no_packet() -> None:
    [message] = bulk_out_messages(urbs((PACKET_SIZE - 1, True)), PACKET_SIZE)

    assert lengths(message) == [PACKET_SIZE - 1]
    assert message.ended_by_zlp is False


def test_a_zero_length_urb_after_a_full_message_ends_that_message() -> None:
    messages = bulk_out_messages(urbs((PACKET_SIZE, False), (0, False)), PACKET_SIZE)

    assert len(messages) == 1
    assert (lengths(messages[0]), messages[0].ended_by_zlp) == ([PACKET_SIZE, 0], True)


def test_a_zero_length_urb_after_a_short_message_is_a_message_of_its_own() -> None:
    messages = bulk_out_messages(urbs((10, False), (0, False)), PACKET_SIZE)

    assert [len(message.data) for message in messages] == [10, 0]
    assert messages[1].ended_by_zlp is True


def test_each_urb_is_one_message() -> None:
    messages = bulk_out_messages(urbs((70, False), (30, False)), PACKET_SIZE)

    assert [len(message.data) for message in messages] == [70, 30]


def test_urbs_that_kept_less_than_they_sent_are_refused() -> None:
    [event] = parse_binary(record(data=bytes(32), length=100))[0]
    packets = packets_of([event], bus=1, device=5, start_us=0)["bulk_out"]

    with pytest.raises(UsbError, match="binary usbmon"):
        bulk_out_messages(packets, PACKET_SIZE)


def test_packets_that_are_not_urbs_are_taken_as_they_are() -> None:
    [message] = bulk_out_messages([Packet(bytes(10), 0.0)], PACKET_SIZE)

    assert len(message.data) == 10


# ------------------------------------------------------------------------- the capture


def test_the_capture_picks_the_binary_interface_when_its_device_exists(tmp_path: Path) -> None:
    (tmp_path / "usbmon1").write_bytes(b"")

    assert UsbmonCapture(LOCATION, binary_root=tmp_path).binary is True
    assert UsbmonCapture(LOCATION, binary_root=tmp_path / "none").binary is False


def test_the_binary_capture_says_it_shows_the_zero_packet_flag(tmp_path: Path) -> None:
    (tmp_path / "usbmon1").write_bytes(b"")

    capture = UsbmonCapture(LOCATION, binary_root=tmp_path)

    assert capture.shows_zero_length_packets is True
    assert capture.keeps_whole_transfers is True


def test_the_text_capture_does_not(tmp_path: Path) -> None:
    capture = UsbmonCapture(LOCATION, binary_root=tmp_path)

    assert capture.shows_zero_length_packets is False
    assert capture.keeps_whole_transfers is False


def test_a_binary_capture_without_the_module_says_how_to_get_it(tmp_path: Path) -> None:
    with pytest.raises(UsbError, match="modprobe usbmon"):
        with UsbmonCapture(LOCATION, binary_root=tmp_path, binary=True):
            pass


READ_WAIT_S = 5.0  # a bound for the reader thread to catch up, not a delay every run pays


def read_record_from_a_fifo(descriptor: int) -> bytes:
    """Stands in for the ioctl of ``read_record``, which a fifo does not have."""
    header = os.read(descriptor, BINARY_HEADER.size)
    captured = BINARY_HEADER.unpack(header)[12]
    return header + (os.read(descriptor, captured) if captured else b"")


@dataclass
class FifoBench:
    """A usbmon binary node that is a fifo: the test writes records, the capture reads them."""

    capture: UsbmonCapture
    writer: int
    dropped_by_the_kernel: list[int]  # what the stand-in MON_IOCG_STATS answers

    def send(self, data: bytes) -> None:
        os.write(self.writer, data)

    def wait_for_events(self, count: int) -> None:
        """Block until the reader thread has recorded ``count`` events, or fail."""
        if not wait_until(lambda: self.capture.events_seen() >= count, READ_WAIT_S):
            pytest.fail(f"the reader recorded fewer than {count} events: {self.capture.describe()}")


@pytest.fixture
def fifo_bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FifoBench]:
    dropped: list[int] = [0]
    monkeypatch.setattr(usbmon, "read_record", read_record_from_a_fifo)
    monkeypatch.setattr(usbmon, "read_dropped_count", lambda descriptor: dropped[0])
    node = tmp_path / "usbmon1"
    os.mkfifo(node)
    sysfs = tmp_path / "sys"
    (sysfs / "1-2").mkdir(parents=True)
    (sysfs / "1-2/devnum").write_text("5\n")
    writer = os.open(node, os.O_RDWR)  # keeps the fifo open so the capture can open it
    capture = UsbmonCapture(LOCATION, binary_root=tmp_path, sysfs_root=sysfs)
    yield FifoBench(capture, writer, dropped)
    os.close(writer)


def test_the_capture_reads_records_from_a_fifo_into_messages(fifo_bench: FifoBench) -> None:
    with fifo_bench.capture:
        fifo_bench.send(record(data=bytes(PACKET_SIZE), flags=URB_ZERO_PACKET))
        fifo_bench.wait_for_events(1)

    [message] = fifo_bench.capture.bulk_out_messages(PACKET_SIZE)
    assert message.ended_by_zlp is True


def test_the_description_says_what_the_capture_saw_of_which_devices(fifo_bench: FifoBench) -> None:
    with fifo_bench.capture:
        fifo_bench.send(record(data=b"\x01\x02"))
        fifo_bench.wait_for_events(1)

    description = fifo_bench.capture.describe()
    assert "binary interface, wanted bus 1 device 5" in description
    assert "1 events" in description
    assert "Bo: 1" in description


# ------------------------------------------------- a capture that missed events is not a result


def test_a_record_the_parser_rejects_fails_the_capture(fifo_bench: FifoBench) -> None:
    unknown_transfer_type = record(data=b"ab", transfer=9)

    with pytest.raises(UsbError, match="reader stopped on KeyError"):
        with fifo_bench.capture:
            fifo_bench.send(unknown_transfer_type)
            assert wait_until(lambda: fifo_bench.capture._reader_error is not None, READ_WAIT_S)

    with pytest.raises(UsbError, match="reader stopped"):
        fifo_bench.capture.bulk_in_transfers()


def test_a_read_that_fails_fails_the_capture(
    fifo_bench: FifoBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read_that_fails(descriptor: int) -> bytes:
        raise OSError(5, "usbmon went away")

    monkeypatch.setattr(usbmon, "read_record", read_that_fails)

    with pytest.raises(UsbError, match="usbmon went away"):
        with fifo_bench.capture:
            fifo_bench.send(record(data=b"ab"))
            assert wait_until(lambda: fifo_bench.capture._reader_error is not None, READ_WAIT_S)


def test_a_reader_error_does_not_replace_the_error_of_the_test_body(fifo_bench: FifoBench) -> None:
    with pytest.raises(AssertionError, match="the body failed"):
        with fifo_bench.capture:
            fifo_bench.dropped_by_the_kernel[0] = 3
            raise AssertionError("the body failed")


def test_events_the_kernel_dropped_fail_the_capture_and_every_result(fifo_bench: FifoBench) -> None:
    fifo_bench.dropped_by_the_kernel[0] = 7

    with pytest.raises(UsbError, match="dropped 7 events"):
        with fifo_bench.capture:
            fifo_bench.send(record(data=b"ab"))
            fifo_bench.wait_for_events(1)

    for result in (
        fifo_bench.capture.bulk_in_transfers,
        fifo_bench.capture.bulk_in,
        fifo_bench.capture.bulk_out,
    ):
        with pytest.raises(UsbError, match="dropped 7 events"):
            result()
    assert "dropped 7 events" in fifo_bench.capture.describe()


def test_a_capture_without_drops_gives_the_bulk_in_transfers(fifo_bench: FifoBench) -> None:
    with fifo_bench.capture:
        fifo_bench.send(record(kind="S", endpoint=0x81, microseconds=0, ident=1))
        fifo_bench.send(record(kind="C", endpoint=0x81, microseconds=300, ident=1, data=b"abcd"))
        fifo_bench.wait_for_events(2)

    assert fifo_bench.capture.bulk_in_transfers() == [InTransfer(0.0, 0.0003, 0)]


def test_a_node_that_cannot_say_how_many_events_it_dropped_fails_the_capture(
    fifo_bench: FifoBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_a_usbmon_node(descriptor: int) -> int:
        raise OSError(25, "Inappropriate ioctl for device")

    monkeypatch.setattr(usbmon, "read_dropped_count", not_a_usbmon_node)

    with pytest.raises(UsbError, match="Inappropriate ioctl"):
        with fifo_bench.capture:
            pass


def test_the_descriptor_is_closed_when_the_device_number_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "usbmon1").write_bytes(b"")
    opened: list[int] = []
    real_open = os.open

    def recording_open(*arguments, **keywords) -> int:
        descriptor = real_open(*arguments, **keywords)
        opened.append(descriptor)
        return descriptor

    monkeypatch.setattr(os, "open", recording_open)

    with pytest.raises(UsbError, match="device number"):
        with UsbmonCapture(LOCATION, binary_root=tmp_path, sysfs_root=tmp_path / "no-sysfs"):
            pass

    [descriptor] = opened
    with pytest.raises(OSError):  # EBADF: it is closed
        os.fstat(descriptor)


# --------------------------------------------------------- transfers the ring cut short


def test_a_transfer_longer_than_the_kept_data_is_reported_as_truncated() -> None:
    [event] = parse_binary(record(data=bytes(10), length=500))[0]
    [packet] = packets_of([event], bus=1, device=5, start_us=0)["bulk_out"]

    assert packet.is_truncated is True


def test_the_message_error_for_the_binary_interface_does_not_advise_the_binary_interface() -> None:
    [event] = parse_binary(record(data=bytes(32), length=100))[0]
    packets = packets_of([event], bus=1, device=5, start_us=0)["bulk_out"]

    with pytest.raises(UsbError, match="ring buffer") as binary_error:
        bulk_out_messages(packets, PACKET_SIZE, binary=True)

    assert "use the binary" not in str(binary_error.value)


def test_the_capture_lists_the_transfers_it_kept_only_part_of(fifo_bench: FifoBench) -> None:
    with fifo_bench.capture:
        fifo_bench.send(record(data=bytes(10), length=500))
        fifo_bench.send(record(data=bytes(10), microseconds=400))
        fifo_bench.wait_for_events(2)

    [cut] = fifo_bench.capture.truncated_transfers()
    assert (len(cut.data), cut.length) == (10, 500)


def test_the_ioctl_number_is_the_kernels_for_a_64_bit_host() -> None:
    # _IOW(0x92, 10, struct mon_bin_get): a 24-byte struct of two pointers and a size.
    assert ctypes.sizeof(usbmon._MonBinGet) in (12, 24)
    if ctypes.sizeof(usbmon._MonBinGet) == 24:
        assert usbmon.MON_IOCX_GETX == 0x4018920A


def test_the_stats_ioctl_number_is_the_kernels() -> None:
    # _IOR(0x92, 3, struct mon_bin_stats): two u32, 8 bytes, read from the kernel.
    assert usbmon.MON_IOCG_STATS == 0x80089203
