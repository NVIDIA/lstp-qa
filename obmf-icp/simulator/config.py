# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reads a device file of ``devices/simulator/`` into plain dataclasses (default: the hub)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from simulator.gpio import ENTRY as GPIO_ENTRY
from simulator.messages import HEADER
from simulator.registers import CHANNEL_SLOT_SIZE, ERRATA1_HEADER
from utils.device_config import (
    SIMULATORS_DIR,
    GpioWiring,
    MmioSettings,
    UartSettings,
    gpio_pin_names,
    gpio_wiring,
    mmio_settings,
    read_device_yaml,
    uart_settings,
)
from utils.device_i2c import I2cSettings, i2c_settings

DEFAULT_CONFIG = SIMULATORS_DIR / "simulator_usb_hub.yaml"
ROLES = {"producer": 0, "consumer": 1, "symmetric": 2}  # DEVICE_ROLE values, Core Table 65
CHANNEL_TYPES = ("mmio", "gpio", "i2c_controller", "serial")

# The smallest Interrupt IN endpoint that can carry a notification: the 4-byte header, the command
# byte and the 2-byte index of one pin.  A smaller one could carry none, and the Device would have
# to drop every interrupt (or send a message larger than the endpoint).
MIN_INTERRUPT_IN_SIZE = HEADER.size + 1 + 2

# A channel slot holds the channel header, then CONFIGURATION_DATA.  A GPIO table of more pins
# than fit would run over the header of the next channel.
GPIO_TABLE_COUNT_SIZE = 2  # GPIO_COUNT, in front of the pin entries
MAX_GPIO_PINS = (
    CHANNEL_SLOT_SIZE - ERRATA1_HEADER.configuration_data - GPIO_TABLE_COUNT_SIZE
) // GPIO_ENTRY.size

# What a device file may say.  The file is shared with the tests, which read more keys at the top
# level than the simulator does, so a misspelled key anywhere in it is caught by listing both.
# The sections the simulator builds from are checked in more detail: a misspelled optional key
# there would otherwise run as the default hub.
SIMULATOR_FILE_KEYS = {
    "name", "usb", "channel0", "channels", "manufacturing_mode",
    "runtime_config_supported", "apply_delay_ms",
}  # fmt: skip
TEST_FILE_KEYS = {  # read by utils/device_config.py, utils/limitations.py
    "nodes", "usb_hub", "pci_sig_vendor_id", "vendor_region",
    "capabilities", "analyser", "not_required",
}  # fmt: skip
REQUIRED_USB_KEYS = {
    "vendor_id", "product_id", "manufacturer", "product", "serial_number", "interface",
    "max_transfer_size",
}  # fmt: skip
OPTIONAL_USB_KEYS = {"interrupt_in", "interrupt_out"}
CHANNEL0_KEYS = {"vendor_id", "device_id", "vendor_region_size"}
COMMON_CHANNEL_KEYS = {"name", "number", "type", "uses_gpio", "role"}
CHANNEL_KEYS_OF_TYPE = {  # beyond the common ones; the readers are in utils/device_config.py
    "gpio": {
        "pins", "outputs", "index_limit", "datagram_notify", "no_interrupts", "test_pins",
        "loopback", "pin_names",
    },
    "i2c_controller": {
        "speeds_khz", "default_speed_khz", "options", "max_arbitration_retries", "alert_pin",
        "devices",
    },
    "serial": {
        "baud_rates", "data_bits", "stop_bits", "parity", "flow_control", "peer", "tx_buffer",
        "rx_buffer", "carrier_detect", "line_override",
    },
    "mmio": {
        "window_base", "window_size", "max_read_size", "max_write_size", "regions",
        "window_size_error", "trigger",
    },
}  # fmt: skip


@dataclass(frozen=True)
class UsbSettings:
    vendor_id: int
    product_id: int
    strings: tuple[str, ...]  # manufacturer, product, serial number, interface (string index 1..4)
    max_transfer_size: int
    interrupt_in: int = 0  # wMaxRdInterruptSize; 0: no Interrupt IN endpoint
    interrupt_out: int = 0  # wMaxWrInterruptSize; 0: no Interrupt OUT endpoint


@dataclass(frozen=True)
class ChannelSettings:
    name: str
    number: int
    type: str  # "mmio", "gpio", "i2c_controller" or "serial"
    uses_gpio: tuple[int, ...] = ()  # pads this channel takes over from GPIO while it is enabled
    pins: int = 0  # gpio: how many pins
    outputs: tuple[int, ...] = ()  # gpio: the pins that are outputs
    index_limit: int = 0  # gpio: GPIO_INDEX values below this are valid; 0 means `pins`
    role: int = 0  # DEVICE_ROLE: 0 producer, 1 consumer, 2 symmetric
    datagram_notify: bool = False  # gpio: notify with command 5 (no response), not command 4
    no_interrupts: tuple[int, ...] = ()  # gpio: inputs that cannot raise interrupts (status 0x41)
    wiring: GpioWiring | None = None  # gpio: the wires on the board (loopback) and the test pins
    pin_names: dict[int, str] = field(default_factory=dict)  # gpio: GPIO_NAME; else GPIO<index>
    i2c: I2cSettings | None = None  # i2c_controller: speeds, options and the targets on the bus
    uart: UartSettings | None = None  # serial: the line settings that apply accepts
    mmio: MmioSettings | None = None  # mmio: the window and the access sizes


@dataclass(frozen=True)
class HubSettings:
    name: str
    usb: UsbSettings
    vendor_id: int
    device_id: int
    vendor_region_size: int
    channels: tuple[ChannelSettings, ...]
    manufacturing_mode: bool = False  # MANUF_CONFIG_LOCK_SUPPORTED (Errata 1 issue 7)
    runtime_config_supported: bool = True  # CONFIG_STATUS RUNTIME_CONFIG_SUPPORTED
    apply_delay_ms: int = 0  # validation of a new channel configuration after the acknowledgement


def _role(entry: dict) -> int:
    role = entry.get("role", "producer")
    if role not in ROLES:
        raise ValueError(f"channel {entry['name']}: role must be one of {', '.join(ROLES)}")
    return ROLES[role]


def _require(path: Path, where: str, section: dict, required: set[str]) -> None:
    missing = sorted(required - section.keys())
    if missing:
        raise ValueError(f"{path}: {where} lacks {', '.join(missing)}")


def _refuse_unknown_keys(path: Path, where: str, section: dict, allowed: set[str]) -> None:
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise ValueError(
            f"{path}: {where} has {', '.join(unknown)}, which the simulator does not read; "
            f"the keys are {', '.join(sorted(allowed))}"
        )


def _validate(path: Path, data: dict) -> None:
    """Check the sections the simulator builds from, before the first Device is built, so that
    a mistake in a device file is reported with the file and the key, not later as a KeyError."""
    _require(path, "the file", data, {"name", "usb", "channel0", "channels"})
    _refuse_unknown_keys(path, "the file", data, SIMULATOR_FILE_KEYS | TEST_FILE_KEYS)
    delay = data.get("apply_delay_ms", 0)
    if type(delay) is not int or delay < 0:
        raise ValueError(f"{path}: apply_delay_ms must be a non-negative integer, not {delay!r}")
    usb, channel0 = data["usb"], data["channel0"]
    _require(path, "usb", usb, REQUIRED_USB_KEYS)
    _refuse_unknown_keys(path, "usb", usb, REQUIRED_USB_KEYS | OPTIONAL_USB_KEYS)
    interrupt_in = usb.get("interrupt_in", 0)
    if 0 < interrupt_in < MIN_INTERRUPT_IN_SIZE:
        raise ValueError(
            f"{path}: usb.interrupt_in is 0 or at least {MIN_INTERRUPT_IN_SIZE} bytes "
            f"(the header, the command and one pin), not {interrupt_in}"
        )
    _require(path, "channel0", channel0, CHANNEL0_KEYS)
    _refuse_unknown_keys(path, "channel0", channel0, CHANNEL0_KEYS)
    numbers_seen: dict[int, str] = {}
    for entry in data["channels"]:
        _require(path, f"a channel ({entry.get('name', 'without a name')})", entry,
                 {"name", "number", "type"})  # fmt: skip
        where = f"channel {entry['name']}"
        if entry["type"] not in CHANNEL_TYPES:
            raise ValueError(
                f"{path}: {where}: type must be one of {', '.join(CHANNEL_TYPES)}, "
                f"not {entry['type']!r}"
            )
        _refuse_unknown_keys(
            path, where, entry, COMMON_CHANNEL_KEYS | CHANNEL_KEYS_OF_TYPE[entry["type"]]
        )
        number = entry["number"]
        if not isinstance(number, int) or number < 1:  # Channel 0 is the control channel
            raise ValueError(
                f"{path}: {where}: number must be an integer of 1 or more "
                f"(Channel 0 is the control channel), not {number!r}"
            )
        if number in numbers_seen:
            raise ValueError(
                f"{path}: {where}: number {number} is also used by channel {numbers_seen[number]}"
            )
        numbers_seen[number] = entry["name"]
        pins = entry.get("pins", 0)
        if entry["type"] == "gpio" and not isinstance(pins, int):
            raise ValueError(f"{path}: {where}: pins must be an integer, not {pins!r}")
        if entry["type"] == "gpio" and pins > MAX_GPIO_PINS:
            raise ValueError(
                f"{path}: {where}: pins is at most {MAX_GPIO_PINS}, the most that the table of "
                f"a channel slot holds, not {pins}"
            )


def load_hub_settings(path: Path = DEFAULT_CONFIG) -> HubSettings:
    data = read_device_yaml(path)
    _validate(path, data)
    usb, channel0 = data["usb"], data["channel0"]
    return HubSettings(
        name=data["name"],
        usb=UsbSettings(
            vendor_id=usb["vendor_id"],
            product_id=usb["product_id"],
            strings=(usb["manufacturer"], usb["product"], usb["serial_number"], usb["interface"]),
            max_transfer_size=usb["max_transfer_size"],
            interrupt_in=usb.get("interrupt_in", 0),
            interrupt_out=usb.get("interrupt_out", 0),
        ),
        vendor_id=channel0["vendor_id"],
        device_id=channel0["device_id"],
        vendor_region_size=channel0["vendor_region_size"],
        manufacturing_mode=bool(data.get("manufacturing_mode", False)),
        runtime_config_supported=bool(data.get("runtime_config_supported", True)),
        apply_delay_ms=data.get("apply_delay_ms", 0),
        channels=tuple(
            ChannelSettings(
                name=entry["name"],
                number=entry["number"],
                type=entry["type"],
                uses_gpio=tuple(entry.get("uses_gpio", ())),
                pins=entry.get("pins", 0),
                outputs=tuple(entry.get("outputs", ())),
                index_limit=entry.get("index_limit", 0),
                role=_role(entry),
                datagram_notify=bool(entry.get("datagram_notify", False)),
                no_interrupts=tuple(entry.get("no_interrupts", ())),
                wiring=gpio_wiring(entry) if entry["type"] == "gpio" else None,
                pin_names=gpio_pin_names(entry) if entry["type"] == "gpio" else {},
                i2c=i2c_settings(entry) if entry["type"] == "i2c_controller" else None,
                uart=uart_settings(entry) if entry["type"] == "serial" else None,
                mmio=mmio_settings(entry) if entry["type"] == "mmio" else None,
            )
            for entry in data["channels"]
        ),
    )
