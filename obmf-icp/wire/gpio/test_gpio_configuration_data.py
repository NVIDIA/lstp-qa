# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: the layout of the configuration data and its index and name fields.

Test spec: TS-WIRE-GPIO-001, 002, 003, 004, 016, 017, 018, 019, 033, 035.

The fixtures `gpio`, `pins` and `configuration` are in `conftest.py` of this folder;
`configuration` puts the shipped configuration back after a test that changed it.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.gpio import ENTRY_SIZE, INDEX_MASK, GpioChannel, InterruptMode
from utils.obmf.gpio_commands import (
    STATUS_INDEX_ERROR,
    GpioStatus,
    clear_gpio_status,
    read_gpio_control,
    read_gpio_status,
    send_get_values,
    send_set_interrupt_config,
    send_set_values,
)
from utils.obmf.gpio_config import (
    GPIO_BIAS_PULL_CONFIG,
    GPIO_DEFAULT_OUTPUT,
    GPIO_DIRECTION,
    GPIO_INDEX,
    GPIO_NAME,
    GPIO_OUTPUT_DRIVE_CONFIG,
    GPIO_OUTPUT_PERSIST_STATE,
    RESERVED,
    RESERVED_0X27,
    GpioConfiguration,
    config_size,
)
from utils.obmf.gpio_pins import PinRoles
from utils.stimulus import PinDriver
from utils.usb.usb import WireInterface

MAX_GPIO_COUNT = 4096  # GPIO_COUNT is 2 bytes "to support up to 4096 GPIOs" (Table 76)
NAME_SIZE = 32


def index_of(entry: bytes) -> int:
    """GPIO_INDEX of an entry: bits 11:0 of its first two bytes."""
    return int.from_bytes(entry[GPIO_INDEX.offset : GPIO_INDEX.offset + 2], "little") & INDEX_MASK


def index_reserved_bits(entry: bytes) -> int:
    """Bits 15:12 of the first two bytes of an entry, which are reserved."""
    return int.from_bytes(entry[GPIO_INDEX.offset : GPIO_INDEX.offset + 2], "little") >> 12


def reserved_bytes(entry: bytes) -> bytes:
    """The reserved bytes of an entry (Errata 1): the one at 0x27 and the 2 at the end."""
    middle = entry[RESERVED_0X27.offset : RESERVED_0X27.offset + RESERVED_0X27.size]
    return middle + entry[RESERVED.offset : RESERVED.offset + RESERVED.size]


# TS-WIRE-GPIO-001  Configuration size and entry layout  [Mandatory when present]
# Covers: GPIO-001, GPIO-019
# Needs: usb-host
def test_configuration_size_and_entry_layout(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Read CONFIG_SIZE of the GPIO channel and GPIO_COUNT (offset 0x00 of the data).
    size = config_size(link, gpio)
    entries = configuration.entries()
    gpio_count = int.from_bytes(configuration.shipped[:2], "little")

    # 2. Read the first byte of each entry, which is the low byte of its GPIO_INDEX, at the
    #    offset 0x02 + 0x32 x i.  Ask the Device about that byte as an index and about the
    #    whole 12-bit GPIO_INDEX of the entry; the two requests must be answered alike.
    #    (A pad that another channel is using answers 0x40 to both, so the Status alone does
    #    not tell a configured pin from an unconfigured one.)
    # Checks
    check.equal("GPIO-001", size, 2 + ENTRY_SIZE * gpio_count, "CONFIG_SIZE")
    for position, entry in enumerate(entries):
        index = index_of(entry)
        if index > 0xFF:
            continue  # the first byte holds only the low byte of such an index
        status_of_first_byte = send_get_values(link, gpio, [entry[0]]).status
        status_of_index = send_get_values(link, gpio, [index]).status
        check.equal(
            "GPIO-001",
            status_of_first_byte,
            status_of_index,
            f"Get Values for the first byte of entry {position}, read at "
            f"{2 + ENTRY_SIZE * position:#04x}, and for its GPIO_INDEX {index}",
        )
    check.at_most("GPIO-019", gpio_count, MAX_GPIO_COUNT, "GPIO_COUNT")


# TS-WIRE-GPIO-002  Indexes are unique and reserved bits are zero  [Mandatory when present]
# Covers: GPIO-020, GPIO-024
# Needs: usb-host
def test_indexes_are_unique_and_reserved_bits_are_zero(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Read every entry of the shipped configuration and GPIO_STATUS.
    entries = configuration.entries()
    status = read_gpio_status(link, gpio)

    # 2. List the GPIO_INDEX values (bits 11:0). Take bits 15:12 of each GPIO_INDEX and the
    #    the reserved bytes at entry offsets 0x27 and 0x30.
    indexes = [index_of(entry) for entry in entries]
    reserved_index_bits = [index_reserved_bits(entry) for entry in entries]
    reserved = [reserved_bytes(entry) for entry in entries]

    # Checks
    check.equal("GPIO-020", len(set(indexes)), len(indexes), "distinct GPIO_INDEX values")
    check.equal("GPIO-020", status & STATUS_INDEX_ERROR, 0, "GPIO_STATUS INDEX_ERROR")
    check.equal("GPIO-024", reserved_index_bits, [0] * len(entries), "GPIO_INDEX bits 15:12")
    check.equal("GPIO-024", reserved, [bytes(3)] * len(entries), "reserved bytes")


# TS-WIRE-GPIO-003  Line names are UTF-8 padded with NUL  [Mandatory when present]
# Covers: GPIO-002
# Needs: usb-host
def test_line_names_are_utf8_padded_with_nul(
    configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Read the 32-byte GPIO_NAME (entry offset 0x02) of every entry.
    names = [
        entry[GPIO_NAME.offset : GPIO_NAME.offset + NAME_SIZE] for entry in configuration.entries()
    ]

    # 2. Decode each name as UTF-8. Find the first NUL byte and read the bytes after it.
    for name in names:
        text = name.split(b"\x00", 1)[0]
        after_first_nul = name[len(text) + 1 :]

        # Checks
        check.true("GPIO-002", _decodes(text), f"name {text!r} decodes as UTF-8")
        check.equal("GPIO-002", after_first_nul, bytes(len(after_first_nul)), f"{text!r}: padding")


def _decodes(text: bytes) -> bool:
    try:
        text.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


# TS-WIRE-GPIO-004  Written name reads back  [Mandatory when present]
# Covers: GPIO-025
# Needs: usb-host
def test_written_name_reads_back(
    gpio: GpioChannel, pins: PinRoles, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    names = [
        "Pin\u00e9\u20ac\U0001f4a1".encode(),  # 1 byte, 2 bytes, 3 bytes and 4 bytes per character
        b"N" * NAME_SIZE,  # fills the field: no NUL
        b"X",
    ]

    for name in names:
        # Steps
        # 1. Write GPIO_NAME for one entry. Set APPLY_CONFIGURATION. Read CHANNEL_STATUS and
        #    the entry. Repeat with each name.
        configuration.set(pins.a, GPIO_NAME, name)
        configuration.apply()
        valid = configuration.configuration_valid()
        read_back = configuration.get_bytes(pins.a, GPIO_NAME)

        # Checks
        check.true("GPIO-025", valid, f"CONFIGURATION_VALID after writing {name!r}")
        check.equal("GPIO-025", read_back, name.ljust(NAME_SIZE, b"\x00"), f"name {name!r}")


# TS-WIRE-GPIO-016  Duplicate and out-of-range indexes set INDEX_ERROR  [Mandatory when present]
# Covers: GPIO-021, GPIO-022
# Needs: usb-host
def test_duplicate_and_out_of_range_indexes_set_index_error(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    #   Writes are buffered until apply, so INDEX_ERROR is read before and after it.
    first_entry = 0
    second_entry = 1

    # Steps
    # 1. Write the GPIO_INDEX of entry 1 equal to that of entry 0, without apply. Read
    #    GPIO_STATUS. Set APPLY_CONFIGURATION and read GPIO_STATUS.
    index_of_first = index_of(configuration.entry(first_entry))
    configuration.set_at(second_entry, GPIO_INDEX, index_of_first)
    before_apply = read_gpio_status(link, gpio)
    configuration.apply()
    after_duplicate = read_gpio_status(link, gpio)

    # 2. Restore the entries and clear the status (INDEX_ERROR stays set after a correction:
    #    GPIO-050), so that the error read below comes from this attempt. For one entry write
    #    GPIO_INDEX 0x1002, apply, read GPIO_STATUS. Repeat with 0xF002.
    before_reserved_bits = []
    after_reserved_bits = []
    for index_with_reserved_bits in (0x1002, 0xF002):
        configuration.restore()
        clear_gpio_status(link, gpio)
        before_reserved_bits.append(read_gpio_status(link, gpio))
        configuration.set(pins.a, GPIO_INDEX, index_with_reserved_bits)
        configuration.apply()
        after_reserved_bits.append(read_gpio_status(link, gpio))

    # Checks
    check.equal("GPIO-021", before_apply & STATUS_INDEX_ERROR, 0, "INDEX_ERROR before apply")
    check.equal("GPIO-021", after_duplicate & STATUS_INDEX_ERROR, 1, "INDEX_ERROR after apply")
    for status in before_reserved_bits:
        check.equal("GPIO-022", status & STATUS_INDEX_ERROR, 0, "INDEX_ERROR after CLEAR_STATUS")
    for status in after_reserved_bits:
        check.equal("GPIO-022", status & STATUS_INDEX_ERROR, 1, "INDEX_ERROR, bits 15:12 set")


# TS-WIRE-GPIO-017  Index is programmable over 12 bits  [Mandatory when present]
# Covers: GPIO-023
# Needs: usb-host
def test_index_is_programmable_over_12_bits(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    highest_index = 0x0FFF
    old_index_of_c = pins.c

    # Steps
    # 1. Write GPIO_INDEX = 0x0FFF for input pin C. Apply. Read CHANNEL_STATUS.
    configuration.set(pins.c, GPIO_INDEX, highest_index)
    configuration.apply()
    valid = configuration.configuration_valid()

    # 2. Send Get Values for 0x0FFF, and then for the old index of C.
    new_index_response = send_get_values(link, gpio, [highest_index])
    old_index_response = send_get_values(link, gpio, [old_index_of_c])

    # Checks
    check.true("GPIO-023", valid, "CONFIGURATION_VALID after the apply")
    check.equal("GPIO-023", new_index_response.status, 0x00, "Get Values for 0x0FFF")
    check.equal(
        "GPIO-023", old_index_response.status, GpioStatus.INDEX_NOT_CONFIGURED, "Get Values, old"
    )


# TS-WIRE-GPIO-018  Index error clears through CLEAR_STATUS  [Mandatory when present]
# Covers: GPIO-050
# Needs: usb-host
def test_index_error_clears_through_clear_status(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    #   Table 67 does not call INDEX_ERROR sticky, but CLEAR_STATUS clears sticky GPIO status
    #   bits and INDEX_ERROR is the only candidate.

    # Steps
    # 1. Apply a configuration with a duplicate GPIO_INDEX. Read GPIO_STATUS.
    configuration.set_at(1, GPIO_INDEX, index_of(configuration.entry(0)))
    configuration.apply()
    after_duplicate = read_gpio_status(link, gpio)

    # 2. Correct the configuration and apply. Read GPIO_STATUS.
    configuration.restore()
    after_correction = read_gpio_status(link, gpio)

    # 3. Write GPIO_CONTROL = 0x01. Read GPIO_STATUS and GPIO_CONTROL.
    clear_gpio_status(link, gpio)
    after_clear = read_gpio_status(link, gpio)
    control = read_gpio_control(link, gpio)

    # Checks
    check.equal("GPIO-050", after_duplicate & STATUS_INDEX_ERROR, 1, "INDEX_ERROR, duplicate")
    check.equal("GPIO-050", after_correction & STATUS_INDEX_ERROR, 1, "INDEX_ERROR, corrected")
    check.equal("GPIO-050", after_clear & STATUS_INDEX_ERROR, 0, "INDEX_ERROR, CLEAR_STATUS")
    check.equal("GPIO-050", control & 1, 0, "GPIO_CONTROL bit 0")


# TS-WIRE-GPIO-019  Reserved status and control bits read zero  [Mandatory when present]
# Covers: GPIO-051
# Needs: usb-host, pin-driver
def test_reserved_status_and_control_bits_read_zero(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pin driver sets C and D (fixture `pin_driver`).

    reserved_status_bits = 0b1111_1000  # GPIO_STATUS bits 7:3
    reserved_control_bits = 0b1111_1110  # GPIO_CONTROL bits 7:1
    reads: list[tuple[int, int]] = []  # (GPIO_STATUS, GPIO_CONTROL) after each step

    def read_both() -> None:
        reads.append((read_gpio_status(link, gpio), read_gpio_control(link, gpio)))

    # Steps
    # 1. Read GPIO_STATUS and GPIO_CONTROL.
    read_both()

    # 2. Send Set Values, raise a rising edge on D with its interrupt enabled, and write
    #    GPIO_CONTROL = 0x01. Read both registers after each.
    send_set_values(link, gpio, [(pins.a, 1)])
    read_both()
    send_set_interrupt_config(link, gpio, pins.d, InterruptMode.RISING_EDGE)
    pin_driver.set_level(pins.d, 0)
    pin_driver.set_level(pins.d, 1)
    read_both()
    clear_gpio_status(link, gpio)
    read_both()

    # Checks
    for status, control in reads:
        check.equal("GPIO-051", status & reserved_status_bits, 0, "GPIO_STATUS bits 7:3")
        check.equal("GPIO-051", control & reserved_control_bits, 0, "GPIO_CONTROL bits 7:1")


# TS-WIRE-GPIO-033  Names match the board definition  [Recommended]
# Covers: GPIO-026
# Needs: usb-host
# The board definition is the device config: its GPIO channel lists the pin names of the board
# (``pin_names``, GPIO_INDEX to name).  A pin the device config does not list is a failure, so
# the list has to be complete.
def test_names_match_the_board_definition(
    configuration: GpioConfiguration, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The device config lists the pin names of the board.
    board_names = device.gpio_pin_names
    if not board_names:
        pytest.skip("the device config lists no pin_names for the GPIO channel")

    # Steps
    # 1. Read GPIO_NAME of every entry.
    entries = configuration.entries()

    # 2. Compare each with the board definition name for the same entry index.
    for entry in entries:
        index = index_of(entry)
        name = entry[GPIO_NAME.offset : GPIO_NAME.offset + NAME_SIZE].split(b"\x00", 1)[0]

        # Checks
        expected = board_names.get(index)
        # GPIO-002 checks that a name is valid UTF-8; a malformed one fails the comparison here
        # and does not end the test before the other entries are compared.
        decoded = name.decode("utf-8", errors="replace")
        check.equal("GPIO-026", decoded, expected, f"GPIO_NAME of index {index}")


# TS-WIRE-GPIO-035  Enumerated values outside Table 77 fail apply  [Recommended]
# Covers: GPIO-039
# Needs: usb-host
def test_enumerated_values_outside_table_77_fail_apply(
    pins: PinRoles, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    #   Table 77 lists the valid values and does not say what happens for others; flow step 3
    #   uses CONFIGURATION_VALID 0 for a rejected configuration.
    invalid_values = [
        (GPIO_DIRECTION, 0x03),
        (GPIO_DEFAULT_OUTPUT, 0x03),
        (GPIO_OUTPUT_DRIVE_CONFIG, 0x03),
        (GPIO_OUTPUT_PERSIST_STATE, 0x02),
        (GPIO_BIAS_PULL_CONFIG, 0x03),
    ]

    for field, value in invalid_values:
        # Steps
        # 1. In separate attempts, for one entry, write one of the invalid values.
        configuration.set(pins.a, field, value)

        # 2. Apply after each and read CHANNEL_STATUS. Restore the entry.
        configuration.apply()
        valid = configuration.configuration_valid()
        configuration.restore()

        # Checks
        check.true(
            "GPIO-039", not valid, f"CONFIGURATION_VALID is 0 after {field.name} = {value:#x}"
        )
