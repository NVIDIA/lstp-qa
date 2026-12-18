# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A device file that the simulator cannot build a Device from is refused when it loads, with the
file and the key in the message.  Without that, a misspelt key silently ran as the default hub."""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from simulator import registers as reg
from simulator.config import DEFAULT_CONFIG, MAX_GPIO_PINS, MIN_INTERRUPT_IN_SIZE, load_hub_settings
from simulator.gpio import ENTRY as GPIO_ENTRY
from utils.device_config import read_device_yaml

Edit = Callable[[dict], None]


def load_edited(tmp_path: Path, edit: Edit):
    """Load the default hub's device file after ``edit`` has changed its contents."""
    data = copy.deepcopy(read_device_yaml(DEFAULT_CONFIG))
    data.pop("extends", None)
    edit(data)
    path = tmp_path / "edited.yaml"
    path.write_text(yaml.safe_dump(data))
    return load_hub_settings(path)


def first_channel_of_type(data: dict, channel_type: str) -> dict:
    return next(entry for entry in data["channels"] if entry["type"] == channel_type)


def test_the_default_hub_loads_unchanged(tmp_path: Path) -> None:
    assert load_edited(tmp_path, lambda data: None).channels


def test_an_explicit_errata1_declaration_does_not_change_the_hub(tmp_path: Path) -> None:
    settings = load_edited(tmp_path, lambda data: data.update(spec="errata1"))
    assert settings == load_hub_settings()
    assert not hasattr(settings, "spec")


def test_an_unknown_spec_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="spec"):
        load_edited(tmp_path, lambda data: data.update(spec="0.7"))


@pytest.mark.parametrize("section", ["name", "usb", "channel0", "channels"])
def test_a_missing_section_is_named(tmp_path: Path, section: str) -> None:
    with pytest.raises(ValueError, match=rf"edited.yaml.*lacks.*{section}"):
        load_edited(tmp_path, lambda data: data.pop(section))


def test_a_missing_usb_key_is_named(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"usb lacks.*product_id"):
        load_edited(tmp_path, lambda data: data["usb"].pop("product_id"))


def test_a_misspelt_usb_key_is_refused_instead_of_ignored(tmp_path: Path) -> None:
    def misspell(data: dict) -> None:
        data["usb"]["interupt_in"] = 64  # one letter short

    with pytest.raises(ValueError, match=r"usb has interupt_in"):
        load_edited(tmp_path, misspell)


def test_a_misspelt_channel0_key_is_refused(tmp_path: Path) -> None:
    def misspell(data: dict) -> None:
        data["channel0"]["vendor_region_sise"] = 1

    with pytest.raises(ValueError, match=r"channel0 has vendor_region_sise"):
        load_edited(tmp_path, misspell)


def test_a_channel_of_an_unknown_type_is_refused_with_the_types_there_are(tmp_path: Path) -> None:
    def retype(data: dict) -> None:
        data["channels"][0]["type"] = "toaster"

    with pytest.raises(ValueError, match=r"type must be one of.*gpio.*not 'toaster'"):
        load_edited(tmp_path, retype)


def test_a_misspelt_channel_key_is_refused_with_the_channel_named(tmp_path: Path) -> None:
    def misspell(data: dict) -> None:
        first_channel_of_type(data, "gpio")["pinz"] = 14

    with pytest.raises(ValueError, match=r"channel HUB_GPIO has pinz"):
        load_edited(tmp_path, misspell)


def test_a_key_of_another_channel_type_is_refused(tmp_path: Path) -> None:
    def put_a_uart_key_on_the_gpio_channel(data: dict) -> None:
        first_channel_of_type(data, "gpio")["rx_buffer"] = 16

    with pytest.raises(ValueError, match=r"channel HUB_GPIO has rx_buffer"):
        load_edited(tmp_path, put_a_uart_key_on_the_gpio_channel)


@pytest.mark.parametrize("size", range(1, MIN_INTERRUPT_IN_SIZE))
def test_an_interrupt_in_endpoint_too_small_for_one_pin_is_refused(
    tmp_path: Path, size: int
) -> None:
    def set_size(data: dict) -> None:
        data["usb"]["interrupt_in"] = size

    with pytest.raises(ValueError, match=rf"usb.interrupt_in is 0 or at least .*not {size}"):
        load_edited(tmp_path, set_size)


@pytest.mark.parametrize("size", [0, MIN_INTERRUPT_IN_SIZE, 64])
def test_no_interrupt_in_endpoint_and_one_that_holds_a_pin_are_accepted(
    tmp_path: Path, size: int
) -> None:
    def set_size(data: dict) -> None:
        data["usb"]["interrupt_in"] = size

    assert load_edited(tmp_path, set_size).usb.interrupt_in == size


def test_a_misspelt_top_level_key_is_refused_with_the_file_named(tmp_path: Path) -> None:
    def misspell(data: dict) -> None:
        data["manufactoring_mode"] = True

    with pytest.raises(ValueError, match=r"edited.yaml: the file has manufactoring_mode"):
        load_edited(tmp_path, misspell)


def test_top_level_keys_that_only_the_tests_read_are_accepted(tmp_path: Path) -> None:
    def add_test_keys(data: dict) -> None:
        data["nodes"] = 1
        data["not_required"] = {"tests": {"TS-WIRE-USB-011": "no pad to drive"}}

    assert load_edited(tmp_path, add_test_keys).channels


def test_a_gpio_table_that_fits_its_slot_is_accepted(tmp_path: Path) -> None:
    def fill_the_slot(data: dict) -> None:
        first_channel_of_type(data, "gpio")["pins"] = MAX_GPIO_PINS

    assert load_edited(tmp_path, fill_the_slot).channels[0].pins == MAX_GPIO_PINS


def test_a_gpio_table_that_overflows_its_slot_is_refused(tmp_path: Path) -> None:
    def overflow(data: dict) -> None:
        first_channel_of_type(data, "gpio")["pins"] = MAX_GPIO_PINS + 1

    with pytest.raises(ValueError, match=rf"channel HUB_GPIO: pins is at most {MAX_GPIO_PINS}"):
        load_edited(tmp_path, overflow)


@pytest.mark.parametrize("pins", ["14", [14], None])
def test_a_pin_count_that_is_not_an_integer_is_refused(tmp_path: Path, pins: object) -> None:
    def set_pins(data: dict) -> None:
        first_channel_of_type(data, "gpio")["pins"] = pins

    with pytest.raises(ValueError, match=r"edited.yaml: channel HUB_GPIO: pins must be an integer"):
        load_edited(tmp_path, set_pins)


def test_the_most_pins_that_fit_is_the_most_that_the_slot_can_hold() -> None:
    table_end = reg.ERRATA1_HEADER.configuration_data + 2 + MAX_GPIO_PINS * GPIO_ENTRY.size
    assert table_end <= reg.CHANNEL_SLOT_SIZE < table_end + GPIO_ENTRY.size


@pytest.mark.parametrize("number", [0, -1])
def test_a_channel_number_below_one_is_refused(tmp_path: Path, number: int) -> None:
    def renumber(data: dict) -> None:
        first_channel_of_type(data, "gpio")["number"] = number  # 0 is Channel 0

    with pytest.raises(
        ValueError, match=rf"channel HUB_GPIO: number must be .*1 or more.*{number}"
    ):
        load_edited(tmp_path, renumber)


def test_two_channels_with_the_same_number_are_refused(tmp_path: Path) -> None:
    def clash(data: dict) -> None:
        gpio = first_channel_of_type(data, "gpio")
        first_channel_of_type(data, "i2c_controller")["number"] = gpio["number"]

    with pytest.raises(ValueError, match=r"number \d+ is also used by channel HUB_GPIO"):
        load_edited(tmp_path, clash)
