# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated MMIO channel (OBMF-ICP 1.0.0 §5.3): a window of memory the host reads and writes.

The wire tests of the channel (``wire/mmio``) run against this model; these tests keep it honest
without a USB link."""

from __future__ import annotations

import struct

import pytest
from simulator import registers as reg
from simulator.config import load_hub_settings
from simulator.device import Device
from simulator.messages import Status
from simulator.mmio import (
    ADDRESS_OUT_OF_RANGE,
    CONFIG,
    LONG_READ,
    LONG_WRITE,
    SHORT_READ,
    SHORT_WRITE,
    STATUS_ACCESS_ERROR,
    STATUS_WINDOW_READY,
    STATUS_WINDOW_SIZE_ERROR,
    MmioChannel,
)
from utils.device_config import MmioSettings, mmio_settings

BASE, SIZE = 0x1000_0000, 4096
MMIO_CHANNEL = 4  # in simulator_usb_hub.yaml


@pytest.fixture
def mmio() -> MmioChannel:
    channel = MmioChannel(MMIO_CHANNEL, "MMIO", MmioSettings(window_base=BASE, window_size=SIZE))
    channel.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    return channel


def short_read(address: int, length: int) -> bytes:
    return bytes([SHORT_READ, 0]) + struct.pack("<IH", address, length)


def short_write(address: int, data: bytes) -> bytes:
    return bytes([SHORT_WRITE, 0]) + struct.pack("<I", address) + data


def long_read(address: int, length: int) -> bytes:
    return bytes([LONG_READ, 0]) + struct.pack("<QH", address, length)


def long_write(address: int, data: bytes) -> bytes:
    return bytes([LONG_WRITE, 0]) + struct.pack("<Q", address) + data


def specific_status(channel: MmioChannel) -> int:
    return channel.render()[channel.header.specific_status]


# ---- the transactions
def test_a_short_write_is_read_back_by_a_short_read(mmio: MmioChannel) -> None:
    assert mmio.handle(short_write(BASE + 0x10, b"\xde\xad\xbe\xef")) == (
        Status.SUCCESS,
        bytes([SHORT_WRITE, 0]),
    )
    status, response = mmio.handle(short_read(BASE + 0x10, 4))
    assert status == Status.SUCCESS
    assert response == bytes([SHORT_READ, 0]) + b"\xde\xad\xbe\xef"


def test_a_long_write_is_read_back_by_a_long_read(mmio: MmioChannel) -> None:
    mmio.handle(long_write(BASE + 0x20, b"\x01\x02\x03"))
    status, response = mmio.handle(long_read(BASE + 0x20, 3))
    assert status == Status.SUCCESS
    assert response == bytes([LONG_READ, 0]) + b"\x01\x02\x03"


def test_short_and_long_transactions_see_the_same_window(mmio: MmioChannel) -> None:
    mmio.handle(short_write(BASE, b"\xa5"))
    assert mmio.handle(long_read(BASE, 1))[1][2:] == b"\xa5"


def test_the_window_starts_zeroed(mmio: MmioChannel) -> None:
    assert mmio.handle(short_read(BASE, 8))[1][2:] == bytes(8)


def test_the_first_and_the_last_byte_of_the_window_are_in_range(mmio: MmioChannel) -> None:
    assert mmio.handle(short_write(BASE, b"\x01"))[0] == Status.SUCCESS
    assert mmio.handle(short_write(BASE + SIZE - 1, b"\x02"))[0] == Status.SUCCESS
    assert mmio.handle(short_read(BASE + SIZE - 1, 1))[1][2:] == b"\x02"


# ---- refusals
@pytest.mark.parametrize(
    "address, length",
    [(BASE - 1, 1), (BASE + SIZE, 1), (BASE + SIZE - 1, 2), (0, 1)],
    ids=["below", "above", "straddles the end", "at zero"],
)
def test_an_access_outside_the_window_is_out_of_range_and_latches_the_error(
    mmio: MmioChannel, address: int, length: int
) -> None:
    status, payload = mmio.handle(short_read(address, length))
    assert (status, payload) == (ADDRESS_OUT_OF_RANGE, bytes([SHORT_READ, 0]))  # header, no data
    assert specific_status(mmio) & STATUS_ACCESS_ERROR


def test_a_write_outside_the_window_changes_nothing(mmio: MmioChannel) -> None:
    mmio.handle(short_write(BASE + SIZE - 2, b"\x01\x02\x03"))
    assert mmio.handle(short_read(BASE + SIZE - 2, 2))[1][2:] == bytes(2)


def test_clear_status_clears_the_access_error(mmio: MmioChannel) -> None:
    mmio.handle(short_read(0, 1))
    mmio.write_byte(reg.ERRATA1_HEADER.specific_control, 1)  # MMIO_CONTROL.CLEAR_STATUS
    assert not specific_status(mmio) & STATUS_ACCESS_ERROR


def test_a_read_longer_than_the_maximum_is_refused(mmio: MmioChannel) -> None:
    longest = CONFIG.unpack(mmio.applied)[0]
    assert mmio.handle(short_read(BASE, longest))[0] == Status.SUCCESS
    assert mmio.handle(short_read(BASE, longest + 1))[0] == Status.SIZE_NOT_SUPPORTED


def test_a_write_longer_than_the_maximum_is_refused(mmio: MmioChannel) -> None:
    longest = CONFIG.unpack(mmio.applied)[1]
    assert mmio.handle(short_write(BASE, bytes(longest)))[0] == Status.SUCCESS
    assert mmio.handle(short_write(BASE, bytes(longest + 1)))[0] == Status.SIZE_NOT_SUPPORTED


@pytest.mark.parametrize(
    "payload",
    [bytes([4, 0]) + bytes(6), bytes([SHORT_READ, 1]) + bytes(6), bytes([0x08, 0]) + bytes(6)],
    ids=["transaction 4", "reserved byte 1", "reserved bits in byte 0"],
)
def test_reserved_header_values_are_invalid(mmio: MmioChannel, payload: bytes) -> None:
    assert mmio.handle(payload)[0] == Status.INVALID


def test_a_read_of_no_bytes_is_not_supported(mmio: MmioChannel) -> None:
    assert mmio.handle(short_read(BASE, 0))[0] == Status.SIZE_NOT_SUPPORTED


def test_a_request_without_its_address_is_too_short(mmio: MmioChannel) -> None:
    assert mmio.handle(bytes([SHORT_READ, 0, 1, 2]))[0] == Status.SIZE_NOT_SUPPORTED
    assert mmio.handle(bytes([SHORT_WRITE, 0]))[0] == Status.SIZE_NOT_SUPPORTED


@pytest.mark.parametrize(
    ("request_of_no_data", "transaction"),
    [(short_write(BASE, b""), SHORT_WRITE), (long_write(BASE, b""), LONG_WRITE)],
    ids=["Short Write", "Long Write"],
)
def test_a_write_of_no_bytes_is_not_supported_and_repeats_the_header(
    mmio: MmioChannel, request_of_no_data: bytes, transaction: int
) -> None:
    # Errata 1 issue 1: a write request carries at least one byte of Data
    status, payload = mmio.handle(request_of_no_data)

    assert status == Status.SIZE_NOT_SUPPORTED
    assert payload == bytes([transaction, 0])


def test_a_write_of_one_byte_lands_at_the_last_byte_of_the_request(mmio: MmioChannel) -> None:
    mmio.handle(short_write(BASE + 7, b"\xee"))

    assert mmio.handle(short_read(BASE, 8))[1][2:] == bytes(7) + b"\xee"


# ---- configuration and state
def test_the_configuration_is_12_bytes_in_the_order_of_table_75(mmio: MmioChannel) -> None:
    assert len(mmio.applied) == 12
    assert CONFIG.unpack(mmio.applied) == (256, 256, BASE, SIZE)


def test_the_window_base_and_size_are_read_only(mmio: MmioChannel) -> None:
    for index in range(4, 12):
        assert not mmio.config_byte_writable(index)
    for index in range(4):
        assert mmio.config_byte_writable(index)


def test_a_maximum_access_size_of_zero_is_refused_on_apply(mmio: MmioChannel) -> None:
    configuration = reg.ERRATA1_HEADER.configuration_data
    mmio.write_byte(configuration, 0)
    mmio.write_byte(configuration + 1, 0)  # MAX_MMIO_READ_SIZE = 0
    mmio.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    assert not mmio.valid


def test_window_ready_follows_the_channel(mmio: MmioChannel) -> None:
    assert specific_status(mmio) & STATUS_WINDOW_READY
    mmio.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_APPLY)  # an apply without ENABLE
    assert not specific_status(mmio) & STATUS_WINDOW_READY


def test_window_size_error_follows_the_applied_limits(mmio: MmioChannel) -> None:
    configuration = reg.ERRATA1_HEADER.configuration_data
    too_large = struct.pack("<H", SIZE + 1)
    for offset, byte in enumerate(too_large):
        mmio.write_byte(configuration + offset, byte)  # MAX_MMIO_READ_SIZE = SIZE + 1
    assert not specific_status(mmio) & STATUS_WINDOW_SIZE_ERROR  # buffered, not applied
    mmio.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    assert specific_status(mmio) & STATUS_WINDOW_SIZE_ERROR


def test_a_channel_reset_clears_the_window(mmio: MmioChannel) -> None:
    mmio.handle(short_write(BASE, b"\xff"))
    mmio.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_RESET)
    assert mmio.handle(short_read(BASE, 1))[1][2:] == b"\x00"


# ---- in the hub
def test_the_default_hub_lists_an_mmio_channel_that_the_host_can_use() -> None:
    hub = Device(load_hub_settings())
    mmio = hub.channels[MMIO_CHANNEL]
    assert mmio.type_code == reg.TYPE_MMIO
    mmio.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    assert mmio.ready


# ---- the device file
def test_the_mmio_keys_default_to_the_values_of_mmio_settings() -> None:
    assert mmio_settings({"name": "M"}) == MmioSettings()


def test_the_mmio_keys_are_read() -> None:
    entry = {"name": "M", "window_base": 0x2000, "window_size": 64, "max_read_size": 8}
    assert mmio_settings(entry) == MmioSettings(0x2000, 64, 8, 256)


@pytest.mark.parametrize(
    "keys, problem",
    [
        ({"window_size": 0}, "at least 1"),
        ({"max_write_size": 0}, "at least 1"),
        ({"window_base": 0xFFFF_FFF0, "window_size": 32}, "32-bit"),
    ],
)
def test_an_impossible_window_is_refused(keys: dict, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        mmio_settings({"name": "M", **keys})


def test_the_mmio_regions_are_read() -> None:
    settings = mmio_settings({
        "name": "M", "window_base": 0x2000, "window_size": 0x2000,
        "regions": [
            {"name": "otp", "address": 0x2000, "size": 0x2000, "access": "r"},
            {"name": "scratch", "address": 0x3000, "size": 512, "access": "rw"},
            {"name": "fuses", "address": 0x3800, "size": 16, "access": "r", "privileged": True},
        ],
    })  # fmt: skip
    assert [region.name for region in settings.regions] == ["otp", "scratch", "fuses"]
    assert settings.scratch_address == 0x3000
    assert [region.name for region in settings.privileged_regions] == ["fuses"]


def test_a_window_without_regions_is_one_readable_region_and_its_base_is_r() -> None:
    settings = MmioSettings()
    assert [(r.address, r.size) for r in settings.readable_regions] == [(0x1000_0000, 4096)]
    assert settings.scratch_address == 0x1000_0000


def test_regions_without_a_read_write_region_leave_no_r() -> None:
    settings = mmio_settings({
        "name": "M", "window_base": 0x2000, "window_size": 0x2000,
        "regions": [{"name": "otp", "address": 0x2000, "size": 0x2000, "access": "r"}],
    })  # fmt: skip
    assert settings.scratch_address is None


def test_a_region_outside_the_window_is_refused() -> None:
    with pytest.raises(ValueError, match="outside the window"):
        mmio_settings({
            "name": "M", "window_base": 0x2000, "window_size": 16,
            "regions": [{"name": "far", "address": 0x3000, "size": 16}],
        })  # fmt: skip
