# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where the tests read and write Channel 0 (``utils/obmf/channel0.py``), against the simulator.

``find_writable_address`` and ``find_writable_region`` pick the storage that a test writes to, and
the channel table check must reject unsafe locations before even a temporary probe write.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from simulator.bench import SimulatorBench
from simulator.config import DEFAULT_CONFIG
from simulator.device import Device
from utils.device_config import read_device_yaml
from utils.obmf.channel0 import (
    CHANNEL0_MIN_DATA,
    CHANNEL_OFFSET_TABLE,
    ERRATA1_HEADER,
    VENDOR_CONFIGURATION_OFFSET,
    find_writable_address,
    find_writable_region,
    read_channel_list,
    read_register,
    write_default_configuration,
)
from utils.obmf.discovery import read_channel_headers, vendor_region_offset
from utils.obmf.errors import ObmfError, ObmfUnavailable
from utils.obmf.messages import MMIO_SHORT_READ, parse_message
from utils.usb.usb import WireInterface

FOUR_CHANNELS = ["HUB_GPIO", "HUB_I2C", "HUB_UART", "HUB_MMIO"]  # simulator_usb_hub.yaml
REACH_OF_DISC_003 = 0x2D + 64  # the writes of TS-WIRE-DISC-003 end here, from W


def open_link_with_region(tmp_path: Path, region_size: int) -> WireInterface:
    """A link to the default hub, its vendor-defined region ``region_size`` bytes long."""
    data = copy.deepcopy(read_device_yaml(DEFAULT_CONFIG))
    data.pop("extends", None)
    data["channel0"]["vendor_region_size"] = region_size
    path = tmp_path / "hub.yaml"
    path.write_text(yaml.safe_dump(data))
    return SimulatorBench(path).open()


@pytest.fixture
def link() -> Iterator[WireInterface]:
    with SimulatorBench().open() as wire_interface:
        yield wire_interface


# ---- find_writable_region


def test_a_region_is_found_for_the_reach_of_the_writes_that_use_it(link: WireInterface) -> None:
    address = find_writable_region(link, REACH_OF_DISC_003)

    assert address == vendor_region_offset(link)


def test_a_region_longer_than_one_message_is_found_and_put_back(link: WireInterface) -> None:
    size = 5 * CHANNEL0_MIN_DATA + 3
    before = read_register(link, vendor_region_offset(link), size)

    address = find_writable_region(link, size)

    assert read_register(link, address, size) == before


def test_a_region_that_ends_before_the_reach_of_the_writes_skips_the_case(tmp_path: Path) -> None:
    # 64 bytes are there, so the probe of one 64-byte write would have said yes
    with open_link_with_region(tmp_path, REACH_OF_DISC_003 - 1) as small_link:
        assert find_writable_address(small_link, CHANNEL0_MIN_DATA)

        with pytest.raises(ObmfUnavailable, match=r"does not (return|take) 109 bytes"):
            find_writable_region(small_link, REACH_OF_DISC_003)


def test_a_region_of_exactly_the_reach_is_enough(tmp_path: Path) -> None:
    with open_link_with_region(tmp_path, REACH_OF_DISC_003) as exact_link:
        assert find_writable_region(exact_link, REACH_OF_DISC_003) == vendor_region_offset(
            exact_link
        )


def test_the_region_that_was_too_small_is_left_as_it_was(tmp_path: Path) -> None:
    with open_link_with_region(tmp_path, 70) as small_link:
        before = read_register(small_link, vendor_region_offset(small_link), 70)

        with pytest.raises(ObmfUnavailable):
            find_writable_region(small_link, REACH_OF_DISC_003)

        assert read_register(small_link, vendor_region_offset(small_link), 70) == before


# ---- the channel table check


def corrupt_register(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface, address: int, value: int
) -> None:
    """Return a bad 32-bit register on every read and catch even writes that get restored."""
    render = Device.render_space
    send = link.send_message

    def corrupted_space(device: Device) -> bytearray:
        space = render(device)
        space[address : address + 4] = value.to_bytes(4, "little")
        return space

    def read_only(request: bytes) -> None:
        assert parse_message(request).command == MMIO_SHORT_READ, "unexpected probe write"
        send(request)

    monkeypatch.setattr(Device, "render_space", corrupted_space)
    monkeypatch.setattr(link, "send_message", read_only)


@pytest.mark.parametrize("base", [0, CHANNEL_OFFSET_TABLE, 0x100000, 0xFFFFFFFF])
def test_bad_last_entry_stops_the_whole_walk_before_writing(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface, base: int
) -> None:
    corrupt_register(monkeypatch, link, CHANNEL_OFFSET_TABLE + 3 * 4, base)

    for walk in (read_channel_list, read_channel_headers, write_default_configuration):
        with pytest.raises(ObmfError, match="entry 4"):
            walk(link)
    for probe in (find_writable_address, find_writable_region):
        with pytest.raises(ObmfError, match="entry 4"):
            probe(link, CHANNEL0_MIN_DATA)


def test_a_readable_header_for_another_channel_is_not_a_valid_entry(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface
) -> None:
    second = read_channel_list(link)[1]
    corrupt_register(monkeypatch, link, CHANNEL_OFFSET_TABLE, second.base)

    with pytest.raises(ObmfError, match="entry 1 .* holds CHANNEL_NUMBER 2"):
        find_writable_address(link, CHANNEL0_MIN_DATA)


@pytest.mark.parametrize("relative_offset", [-1, 0, ERRATA1_HEADER.configuration_data])
def test_a_vendor_write_must_not_reach_any_part_of_a_channel(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface, relative_offset: int
) -> None:
    first = read_channel_list(link)[0]
    corrupt_register(monkeypatch, link, VENDOR_CONFIGURATION_OFFSET, first.base + relative_offset)

    with pytest.raises(ObmfError, match="overlaps channel 1"):
        find_writable_region(link, CHANNEL0_MIN_DATA)


@pytest.mark.parametrize("offset", [CHANNEL_OFFSET_TABLE, 0xFFFFFFFF])
def test_vendor_write_must_fit_after_the_table(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface, offset: int
) -> None:
    corrupt_register(monkeypatch, link, VENDOR_CONFIGURATION_OFFSET, offset)

    with pytest.raises(ObmfError, match="invalid vendor region"):
        find_writable_address(link, CHANNEL0_MIN_DATA)


def test_an_absent_vendor_region_skips_without_probing_address_zero(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface
) -> None:
    corrupt_register(monkeypatch, link, VENDOR_CONFIGURATION_OFFSET, 0)

    with pytest.raises(ObmfUnavailable, match="no vendor-defined"):
        find_writable_address(link, CHANNEL0_MIN_DATA)


def test_overlapping_channel_spaces_stop_the_probe(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface
) -> None:
    first, second, *_ = read_channel_list(link)
    too_large = second.base - first.base
    corrupt_register(monkeypatch, link, first.base + ERRATA1_HEADER.config_size, too_large)

    with pytest.raises(ObmfError, match="invalid channel 2 space"):
        find_writable_region(link, CHANNEL0_MIN_DATA)


def test_the_table_lists_all_four_channels(link: WireInterface) -> None:
    assert [channel.name for channel in read_channel_list(link)] == FOUR_CHANNELS
    assert [header.number for header in read_channel_headers(link)] == [1, 2, 3, 4]
