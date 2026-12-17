# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The I2C keys of a device config: speeds, options and the devices on the bus."""

from __future__ import annotations

from pathlib import Path

import pytest
from utils.device_config import load_device_config
from utils.device_i2c import I2cSettings, i2c_settings

DEVICES = Path(__file__).parent.parent / "devices" / "simulator"


def settings(**keys: object) -> I2cSettings:
    return i2c_settings(keys)


def device(**keys: object) -> dict:
    return {"address": 0x50, "type": "eeprom", **keys}


# ---- what an entry that says nothing means
def test_defaults_are_the_programs_assumption() -> None:
    i2c = settings()
    assert i2c.speeds_khz == (100, 400, 1000) and i2c.default_speed_khz == 400
    assert i2c.speed_codes == (0, 1, 2) and i2c.unsupported_speed_codes == (3,)
    assert i2c.options_byte == 0 and not i2c.multi_controller
    assert i2c.alert_pin is None and i2c.devices == ()


def test_a_channel_that_is_not_i2c_has_no_i2c_settings(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: G, type: gpio}\n")
    assert load_device_config(path).channels[0].i2c is None


def test_i2c_keys_on_another_channel_type_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: G, type: gpio, speeds_khz: [100]}\n")
    with pytest.raises(ValueError, match="I2C keys"):
        load_device_config(path)


# ---- the simulated hub
def test_the_simulated_hub_says_what_the_user_decided() -> None:
    i2c = load_device_config(DEVICES / "simulator_usb_hub.yaml").channels[1].i2c
    assert i2c.speeds_khz == (100, 400, 1000) and i2c.default_speed_khz == 400
    assert i2c.unsupported_speed_codes == (3,)
    assert i2c.max_arbitration_retries == 4 and i2c.multi_controller
    assert (i2c.bus_recovery, i2c.auto_bus_recovery, i2c.bus_override) == (True, True, True)
    assert i2c.bus_timeouts and not i2c.glitch_filter and not i2c.host_notify
    assert i2c.options_byte == 0b0111
    assert i2c.alert_pin == 12


def test_the_simulated_hub_has_an_eeprom_and_one_smbus_device() -> None:
    i2c = load_device_config(DEVICES / "simulator_usb_hub.yaml").channels[1].i2c
    assert [(d.address, d.type) for d in i2c.devices] == [(0x50, "eeprom"), (0x48, "register")]
    assert [d.address for d in i2c.devices_of_type("eeprom", "fru")] == [0x50]
    sensor = i2c.device(0x48)
    assert sensor.fixed_register.value == b"\x19\x80" and sensor.rw_register == 2
    assert sensor.alert and not i2c.device(0x50).alert
    assert i2c.device(0x33) is None


def test_the_smbalert_pin_is_not_a_pin_the_lab_drives() -> None:
    device = load_device_config(DEVICES / "simulator_usb_hub.yaml")
    assert device.smbalert_pin == 12
    assert device.lab_interrupt_pins([1, 3, 12]) == [1, 3]


def test_gpio_pin_zero_is_a_valid_smbalert_pin(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: I, type: i2c_controller, alert_pin: 0}\n")

    device = load_device_config(path)

    assert device.smbalert_pin == 0
    assert device.lab_interrupt_pins([0, 1, 2]) == [1, 2]


# ---- refusals: a mistake in the file is found when the file is read
@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ({"speeds_khz": [100, 500]}, "speeds_khz"),
        ({"speeds_khz": []}, "speeds_khz"),
        ({"speeds_khz": [100, 400], "default_speed_khz": 1000}, "not in speeds_khz"),
        ({"options": {"warp_drive": True}}, "warp_drive"),
        ({"max_arbitration_retries": 300}, "max_arbitration_retries"),
        ({"devices": [device(), device()]}, "listed twice"),
        ({"devices": [device(address=0x0C)]}, "Alert Response Address"),
        ({"devices": [device(address=0x03)]}, "7-bit address"),
        ({"devices": [device(type="flash")]}, "type must be"),
        ({"devices": [device(address_bytes=3)]}, "address_bytes"),
        ({"devices": [device(type="register", size=64)]}, "EEPROM keys"),
        ({"devices": [device(rw_register=300)]}, "rw_register"),
        ({"devices": [device(fixed_register={"offset": 255, "value": [1, 2]})]}, "fixed_register"),
        (
            {"devices": [device(fixed_register={"offset": 0, "value": [1, 2]}, rw_register=1)]},
            "inside fixed_register",
        ),
    ],
)
def test_a_mistake_in_the_i2c_keys_is_refused(keys: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        settings(**keys)
