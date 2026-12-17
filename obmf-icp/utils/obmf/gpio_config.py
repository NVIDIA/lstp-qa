# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Edit the GPIO channel's configuration entries, field by field (Core Table 77).

A GPIO test changes one field of one pin and applies, so it reads like the test spec:

    configuration.set(pins.a, GPIO_DEFAULT_OUTPUT, 1)
    configuration.apply()

``GpioConfiguration`` remembers the configuration it found, so the test (or the fixture that
hands the object out) can put it back with ``restore``.  Run against the simulator,
not yet against a Device.
"""

from __future__ import annotations

from typing import NamedTuple

from .channel0 import ERRATA1_HEADER, read_register
from .configuration import (
    apply_configuration_and_settle,
    commit_channels,
    gpio_entry_position,
    read_channel_state,
    read_configuration,
    read_gpio_entry,
    write_configuration,
    write_gpio_entry,
)
from .gpio import (  # the directions are re-exported: tests import them from here
    DIRECTION_DISABLED,  # noqa: F401
    DIRECTION_INPUT,  # noqa: F401
    DIRECTION_OUTPUT,  # noqa: F401
    GpioChannel,
)
from utils.usb.usb import WireInterface


class Field(NamedTuple):
    """Where a field sits inside one 50-byte entry, and how long it is."""

    name: str
    offset: int
    size: int


# Table 77.  Offsets are from the start of the entry.
GPIO_INDEX = Field("GPIO_INDEX", 0x00, 2)  # bits 11:0; bits 15:12 are reserved
GPIO_NAME = Field("GPIO_NAME", 0x02, 32)
GPIO_DIRECTION = Field("GPIO_DIRECTION", 0x22, 1)
GPIO_DEFAULT_OUTPUT = Field("GPIO_DEFAULT_OUTPUT", 0x23, 1)
GPIO_OUTPUT_DRIVE_CONFIG = Field("GPIO_OUTPUT_DRIVE_CONFIG", 0x24, 1)
GPIO_OUTPUT_PERSIST_STATE = Field("GPIO_OUTPUT_PERSIST_STATE", 0x25, 1)
GPIO_BIAS_PULL_CONFIG = Field("GPIO_BIAS_PULL_CONFIG", 0x26, 1)
RESERVED_0X27 = Field("RESERVED", 0x27, 1)  # Errata 1: keeps the 2-byte fields even
GPIO_BIAS_PULL_STRENGTH = Field("GPIO_BIAS_PULL_STRENGTH", 0x28, 2)
GPIO_OUTPUT_DRIVE_STRENGTH = Field("GPIO_OUTPUT_DRIVE_STRENGTH", 0x2A, 2)
GPIO_SLEW_RATE = Field("GPIO_SLEW_RATE", 0x2C, 2)
GPIO_INPUT_DEBOUNCE_TIME = Field("GPIO_INPUT_DEBOUNCE_TIME", 0x2E, 2)
RESERVED = Field("RESERVED", 0x30, 2)

# Values of the enumerated fields (Table 77; 0x02 for Disabled and Hi-Z is Errata 1 issue 2).
# The directions are in gpio.py.
DEFAULT_LOW, DEFAULT_HIGH, DEFAULT_HI_Z = 0, 1, 2
DRIVE_PUSH_PULL, DRIVE_OPEN_DRAIN, DRIVE_OPEN_SOURCE = 0, 1, 2
BIAS_NONE, BIAS_PULL_UP, BIAS_PULL_DOWN = 0, 1, 2


def config_size(link: WireInterface, gpio: GpioChannel) -> int:
    """CONFIG_SIZE of the GPIO channel: the length of its configuration data in bytes."""
    return int.from_bytes(read_register(link, gpio.base + ERRATA1_HEADER.config_size, 4), "little")


def as_bytes(field: Field, value: int | bytes) -> bytes:
    """``value`` as the bytes of ``field``: a number is little endian, bytes are NUL padded."""
    if isinstance(value, int):
        return value.to_bytes(field.size, "little")
    return value.ljust(field.size, b"\x00")


class GpioConfiguration:
    """The GPIO channel's configuration data, edited in place and applied on request."""

    def __init__(self, link: WireInterface, gpio: GpioChannel) -> None:
        self.link = link
        self.gpio = gpio
        self.shipped = read_configuration(link, gpio)  # what the Device held when we started
        # Entries edited since the last apply.  A read shows the applied configuration (Errata 1
        # issue 8), so a second ``set`` on the same entry must start from this copy, not from
        # what the Device shows, or it would write back the first field unchanged.
        self._edited: dict[int, bytearray] = {}

    # ---- reading

    def position(self, pin: int) -> int:
        """Position (0 for the first) of the entry whose GPIO_INDEX is ``pin``."""
        return gpio_entry_position(self.link, self.gpio, pin)

    def entry(self, position: int) -> bytes:
        """The 50 bytes of one entry."""
        return read_gpio_entry(self.link, self.gpio, position)

    def entries(self) -> list[bytes]:
        """Every entry, in the order the configuration lists them."""
        count = int.from_bytes(self.shipped[:2], "little")
        return [self.entry(position) for position in range(count)]

    def get_bytes(self, pin: int, field: Field) -> bytes:
        """The bytes of ``field`` in the entry of ``pin``."""
        return self.get_bytes_at(self.position(pin), field)

    def get_bytes_at(self, position: int, field: Field) -> bytes:
        entry = self.entry(position)
        return entry[field.offset : field.offset + field.size]

    def get(self, pin: int, field: Field) -> int:
        """``field`` of the entry of ``pin`` as a little-endian number."""
        return int.from_bytes(self.get_bytes(pin, field), "little")

    # ---- writing

    def set(self, pin: int, field: Field, value: int | bytes) -> None:
        """Write ``field`` of the entry of ``pin``.  The Device buffers it until ``apply``."""
        self.set_at(self.position(pin), field, value)

    def set_at(self, position: int, field: Field, value: int | bytes) -> None:
        """Write ``field`` of the entry at ``position``: for a test that changes GPIO_INDEX."""
        new_bytes = as_bytes(field, value)
        if len(new_bytes) != field.size:
            raise ValueError(
                f"{field.name} is {field.size} bytes; {len(new_bytes)} bytes cannot be written"
            )
        staged = self._edited.get(position)
        # Work on a copy: the cached entry changes only after the Device took the write, so a
        # refused edit leaves the cache as it was and the next edit of the entry still works.
        candidate = bytearray(staged if staged is not None else self.entry(position))
        candidate[field.offset : field.offset + field.size] = new_bytes
        write_gpio_entry(self.link, self.gpio, position, bytes(candidate))
        self._edited[position] = candidate

    def apply(self) -> None:
        """Set APPLY_CONFIGURATION and let it settle (``APPLY_SETTLE_S``)."""
        apply_configuration_and_settle(self.link, self.gpio)
        self._edited.clear()

    def configuration_valid(self) -> bool:
        """CONFIGURATION_VALID of CHANNEL_STATUS, read now."""
        return read_channel_state(self.link, self.gpio).configuration_valid

    def error_indicated(self) -> bool:
        """CHANNEL_ERROR_INDICATOR of CHANNEL_STATUS, read now."""
        return read_channel_state(self.link, self.gpio).error

    def commit(self) -> None:
        """Store the applied configuration in non-volatile memory and lock it.

        **Cannot be undone** (decision 2026-11-26).  A test that calls it carries the requirement
        ``manufacturing_lock_allowed``.
        """
        commit_channels(self.link, [self.gpio])

    def restore(self) -> None:
        """Write the configuration the Device held at the start back, and apply it."""
        write_configuration(self.link, self.gpio, self.shipped)
        self.apply()
