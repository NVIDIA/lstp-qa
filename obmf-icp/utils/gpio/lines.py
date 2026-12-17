# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: which gpiochip and which line names are the pins A to E of the test cases.

A wire test names a pin by its GPIO_INDEX; a tool names it by its line name.  ``PinLine`` carries
both, so a driver test can drive a pin with the pin driver (``pins.c.index``) and read it with
a tool (``pins.c.name``).  The line names are the GPIO_NAME fields of the Device's configuration,
which the driver passes to gpiolib.

The driver numbers its lines by GPIO_INDEX: the chip has one line for every index up to the
highest the configuration lists, and an index the configuration does not list is a hole with no
name (BRINGUP.md of the driver).  ``wire_gpio_names`` gives the names the same way, so the two can
be compared line by line.

The roles of the pins are found on the wire, once, because the wire needs the driver unbound and
binding the driver again changes the number of the gpiochip.  A test looks the chip up after.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest
from utils.device_config import DeviceConfig
from utils.driver import ensure_channel_enabled, wire_link
from utils.linux.sysfs import Sysfs
from utils.obmf.channel0 import ChannelType, ERRATA1_HEADER, read_channel_list, read_register
from utils.obmf.configuration import read_configuration, read_gpio_entry, write_configuration
from utils.obmf.gpio import INDEX_MASK, find_gpio_channel
from utils.obmf.gpio_config import (
    BIAS_PULL_UP,
    DIRECTION_INPUT,
    GPIO_BIAS_PULL_CONFIG,
    GPIO_DIRECTION,
    GPIO_NAME,
    Field,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import pin_roles
from utils.usb.usb import UsbLocation, WireInterface


@dataclass(frozen=True)
class PinLine:
    """A pin as the Device and as Linux know it."""

    index: int  # GPIO_INDEX, for the pin driver, the pad monitor and the wire
    name: str  # GPIO_NAME, the line name that the gpio tools take


@dataclass(frozen=True)
class DriverPins:
    """The pins the test cases call A to E, with their line names."""

    a: PinLine  # output
    b: PinLine  # output
    c: PinLine  # input that can raise interrupts
    d: PinLine  # input that can raise interrupts
    e: PinLine | None  # input without interrupts; None when the Device has none
    outputs: tuple[PinLine, ...]  # every output pin; A and B come first
    # Every configured pin, for the equipment that follows a wire to a pin that is not A to E.
    by_index: Mapping[int, PinLine] = field(default_factory=dict)
    inputs: frozenset[int] = frozenset()  # GPIO_INDEX of every pin configured as an input
    pulled_up: frozenset[int] = frozenset()  # GPIO_INDEX of every pin with a pull-up


def find_gpiochip(location: UsbLocation, sysfs: Sysfs | None = None) -> str:
    """Name of the gpiochip that the driver registered for the interface's GPIO channel.

    The driver registers the chip only when the channel is enabled as it runs discovery, and a
    Device that has been reset boots with the channel disabled.  So the channel is enabled first
    when the driver has no chip, which binds the driver again.

    Fails the test when the driver registered none, or more than one.
    """
    sysfs = sysfs or Sysfs()
    ensure_channel_enabled(location, ChannelType.GPIO, "gpio", sysfs)
    chips = sysfs.gpiochips(location)
    if len(chips) != 1:
        pytest.fail(
            f"the driver registered {len(chips)} gpiochip(s) for {location.sysfs_name}: {chips}; "
            "the GPIO tests need exactly one"
        )
    return chips[0]


@dataclass(frozen=True)
class WirePin:
    """One GPIO entry as the Device holds it."""

    name: str  # GPIO_NAME
    direction: int  # GPIO_DIRECTION
    bias: int = 0  # GPIO_BIAS_PULL_CONFIG


def _pins_by_index(link: WireInterface) -> dict[int, WirePin]:
    """Name and direction of every configured pin, by GPIO_INDEX, as the Device holds it now."""
    info = next((c for c in read_channel_list(link) if c.type == ChannelType.GPIO), None)
    if info is None:
        pytest.skip("the Device lists no GPIO channel")
    count = int.from_bytes(
        read_register(link, info.base + ERRATA1_HEADER.configuration_data, 2), "little"
    )
    pins = {}
    for position in range(count):
        entry = read_gpio_entry(link, info, position)
        index = int.from_bytes(entry[:2], "little") & INDEX_MASK
        raw = entry[GPIO_NAME.offset : GPIO_NAME.offset + GPIO_NAME.size]
        name = raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
        pins[index] = WirePin(
            name, entry[GPIO_DIRECTION.offset], entry[GPIO_BIAS_PULL_CONFIG.offset]
        )
    return pins


def _entries_by_index(link: WireInterface) -> dict[int, str]:
    """GPIO_NAME of every configured pin, by GPIO_INDEX, as the Device holds it now."""
    return {index: pin.name for index, pin in _pins_by_index(link).items()}


def _names_by_line(names: dict[int, str]) -> list[str]:
    """One name per line offset up to the highest GPIO_INDEX; a hole has an empty name."""
    return [names.get(offset, "") for offset in range(max(names, default=-1) + 1)]


def wire_gpio_names(location: UsbLocation) -> list[str]:
    """GPIO_NAME of every line, in line order, read on the wire.

    The driver is unbound for the read and bound again afterwards.
    """
    with wire_link(location) as link:
        return _names_by_line(_entries_by_index(link))


def driver_pins(location: UsbLocation, device: DeviceConfig) -> DriverPins:
    """Assign the pin roles from the Device's GPIO configuration, as ``pin_roles`` does on the
    wire, and attach each pin's line name.  The driver is unbound for the read."""
    with wire_link(location) as link:
        gpio = find_gpio_channel(link)
        roles = pin_roles(link, gpio, device)
        wire_pins = _pins_by_index(link)

    def line(index: int) -> PinLine:
        pin = wire_pins.get(index)
        return PinLine(index, pin.name if pin else "")

    return DriverPins(
        a=line(roles.a),
        b=line(roles.b),
        c=line(roles.c),
        d=line(roles.d),
        e=line(roles.e) if roles.e is not None else None,
        outputs=tuple(line(index) for index in roles.outputs),
        by_index={index: line(index) for index in wire_pins},
        inputs=frozenset(i for i, pin in wire_pins.items() if pin.direction == DIRECTION_INPUT),
        pulled_up=frozenset(i for i, pin in wire_pins.items() if pin.bias == BIAS_PULL_UP),
    )


def read_gpio_configuration(location: UsbLocation) -> bytes:
    """The Device's GPIO configuration (CONFIGURATION_DATA), read on the wire."""
    with wire_link(location) as link:
        return read_configuration(link, find_gpio_channel(link))


def restore_gpio_configuration(location: UsbLocation, shipped: bytes) -> None:
    """Write ``shipped`` back to the GPIO channel and apply it, on the wire."""
    with wire_link(location) as link:
        gpio = find_gpio_channel(link)
        write_configuration(link, gpio, shipped)
        GpioConfiguration(link, gpio).apply()


def configure_gpio_entry(location: UsbLocation, pin: PinLine, field: Field, value: int) -> None:
    """Write one field of one pin's entry in the Device's GPIO configuration, over the wire.

    The driver is unbound while the configuration is written and applied, and bound again
    afterwards, so it registers the lines the new configuration describes.  The Device's
    configuration is put back by the fixture that holds the shipped one.
    """
    with wire_link(location) as link:
        configuration = GpioConfiguration(link, find_gpio_channel(link))
        configuration.set(pin.index, field, value)
        configuration.apply()
