# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reserved bits and fields: where the Device must send 0 (MSG-011, MSG-021).

OBMF-ICP 1.0.0 §5.1 Table 3, §5.3 Table 5, §5.4 Table 19, §5.5 Table 23 for messages and §5.15
Tables 64 to 87 for registers. Each function returns the names of the reserved bits that are
set, so a test compares the result with ``[]`` and a failure says which bits.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping

from utils.usb.usb import WireInterface

from .channel0 import (
    CONFIG_CONTROL,
    CONFIG_CONTROL_RESERVED,
    CONFIG_STATUS,
    CONFIG_STATUS_RESERVED,
    RESERVED_BYTE,
    ChannelInfo,
    ChannelType,
    ERRATA1_HEADER,
    read_channel_list,
    read_register,
)
from .errors import ObmfError
from .gpio import DATA_SHIFT
from .gpio import ENTRY_SIZE as GPIO_ENTRY_SIZE
from .messages import Message

# Reserved bits ("Read as 0") of the registers, as masks. Core Tables 64 to 74.
CHANNEL_CONTROL_RESERVED = 0xFFC0  # bits 15:6 of the Errata 1 CHANNEL_CONTROL
CHANNEL_STATUS_RESERVED = 0xFC00  # bits 15:10 of the Errata 1 CHANNEL_STATUS (bit 9 is ENABLED)
# Channel type -> (CHANNEL_SPECIFIC_STATUS, CHANNEL_SPECIFIC_CONTROL) reserved bits.
SPECIFIC_RESERVED: dict[int, tuple[int, int]] = {
    ChannelType.MMIO: (0xF8, 0xFE),  # Table 66
    ChannelType.GPIO: (0xF8, 0xFE),  # Table 67
    ChannelType.SERIAL: (0xFF, 0xF0),  # Table 68
    ChannelType.I2C_CONTROLLER: (0xF0, 0x80),  # Table 69
    ChannelType.I2C_TARGET: (0xF8, 0xFC),  # Table 70
}

GPIO_ENTRY_RESERVED_BEFORE_STRENGTH = 39  # Errata 1: one reserved byte, at table offset 0x27
GPIO_ENTRY_RESERVED_TAIL = 48  # the 2 reserved bytes that end an Errata 1 entry
GPIO_INDEX_RESERVED = 0xF000  # bits 15:12 of GPIO_INDEX

MMIO_TRANSACTION_RESERVED = 0xF8  # bits 7:3 of the first MMIO byte
SERIAL_ACK_RESERVED = 0xFE  # bits 7:1 of the ACK byte
GPIO_DATA_LEVELS = (0, 1)
NOTHING_TO_CHECK = frozenset({"GPIO Set Values"})  # the response is the command byte alone


def _mmio_problems(response: Message) -> list[str]:
    if len(response.payload) < 2:
        return [f"MMIO payload is {len(response.payload)} byte(s), the header alone is 2"]
    transaction, reserved_byte = response.payload[0], response.payload[1]
    problems = []
    if transaction & MMIO_TRANSACTION_RESERVED:
        problems.append(f"MMIO transaction byte {transaction:#04x}, bits 7:3")
    if reserved_byte:
        problems.append(f"reserved MMIO byte {reserved_byte:#04x}")
    return problems


def _gpio_problems(response: Message) -> list[str]:
    entries = response.payload[1:]  # the first byte is the command
    if len(entries) % 2:
        return [f"GPIO data is {len(entries)} bytes, whole 2-byte entries are expected"]
    levels = [word >> DATA_SHIFT for (word,) in struct.iter_unpack("<H", entries)]
    return [f"GPIO data nibble {level}" for level in levels if level not in GPIO_DATA_LEVELS]


def _serial_problems(response: Message) -> list[str]:
    if not response.payload:
        return ["Serial response has no ACK byte"]
    acknowledgement = response.payload[0]
    if acknowledgement & SERIAL_ACK_RESERVED:
        return [f"Serial ACK byte {acknowledgement:#04x}, bits 7:1"]
    return []


def reserved_response_bits_set(responses: Mapping[str, Message]) -> list[str]:
    """Reserved bits that are 1 in the responses, by request name.

    The MMIO transaction byte bits 7:3 and the reserved MMIO byte, the Serial ACK byte bits 7:1,
    and a GPIO data nibble above 1. The request name starts with the channel type ("MMIO",
    "GPIO", "Serial"), as ``send_valid_requests`` names them. A Set Values response carries
    only the command, so it has no data nibble to check (``NOTHING_TO_CHECK``).  A response that
    is too short to hold its fields is reported as a problem of that request.  Any other name
    fails the test: a renamed or new request must not drop out of the check unnoticed.
    """
    problems = []
    for name, response in responses.items():
        if name.startswith("MMIO"):
            found = _mmio_problems(response)
        elif name == "GPIO Get Values":
            found = _gpio_problems(response)
        elif name.startswith("Serial"):
            found = _serial_problems(response)
        elif name in NOTHING_TO_CHECK:
            found = []
        else:
            raise ObmfError(
                f"no reserved-bit check is defined for the request {name!r}: add it to "
                "reserved_response_bits_set, or to NOTHING_TO_CHECK if its response has no "
                "reserved bits"
            )
        problems += [f"{name}: {problem}" for problem in found]
    return problems


def reserved_register_bits_set(link: WireInterface) -> list[str]:
    """Reserved bits set in Channel 0, the channel headers and GPIO entries (issues 7, 8, 2)."""
    problems = _channel0_problems(link)
    header = ERRATA1_HEADER
    for channel in read_channel_list(link):
        status = int.from_bytes(
            read_register(link, channel.base + header.status, header.status_size), "little"
        )
        if status & CHANNEL_STATUS_RESERVED:
            problems.append(f"{channel.name}: CHANNEL_STATUS {status:#06x}, bits 15:10")
        control = int.from_bytes(
            read_register(link, channel.base + header.control, header.control_size), "little"
        )
        if control & CHANNEL_CONTROL_RESERVED:
            problems.append(f"{channel.name}: CHANNEL_CONTROL {control:#06x}, reserved bits")
        for offset, size in (
            (header.reserved_before_status, 1),
            (header.reserved, header.reserved_size),
        ):
            reserved = read_register(link, channel.base + offset, size)
            if any(reserved):
                problems.append(
                    f"{channel.name}: header reserved bytes at {offset:#04x}: {reserved.hex(' ')}"
                )
        if channel.type == ChannelType.GPIO:
            problems += _gpio_entry_problems(link, channel)
        if channel.type not in SPECIFIC_RESERVED:
            continue
        status_mask, control_mask = SPECIFIC_RESERVED[channel.type]
        specific_status = read_register(link, channel.base + header.specific_status, 1)[0]
        specific_control = read_register(link, channel.base + header.specific_control, 1)[0]
        if specific_status & status_mask:
            problems.append(f"{channel.name}: CHANNEL_SPECIFIC_STATUS {specific_status:#04x}")
        if specific_control & control_mask:
            problems.append(f"{channel.name}: CHANNEL_SPECIFIC_CONTROL {specific_control:#04x}")
    return problems


def _channel0_problems(link: WireInterface) -> list[str]:
    """Reserved bits of the Errata 1 CONFIG_STATUS (15:7), CONFIG_CONTROL (15:5) and byte 0x27."""
    problems = []
    config_status = int.from_bytes(read_register(link, CONFIG_STATUS, 2), "little")
    if config_status & CONFIG_STATUS_RESERVED:
        problems.append(f"CONFIG_STATUS {config_status:#06x}, bits 15:7")
    config_control = int.from_bytes(read_register(link, CONFIG_CONTROL, 2), "little")
    if config_control & CONFIG_CONTROL_RESERVED:
        problems.append(f"CONFIG_CONTROL {config_control:#06x}, bits 15:5")
    reserved_byte = read_register(link, RESERVED_BYTE, 1)[0]
    if reserved_byte:
        problems.append(f"reserved byte {RESERVED_BYTE:#04x} reads {reserved_byte:#04x}")
    return problems


def _gpio_entry_problems(link: WireInterface, channel: ChannelInfo) -> list[str]:
    """GPIO_INDEX bits 15:12 and the reserved bytes at offsets 0x27 and 0x30–0x31."""
    count_address = channel.base + ERRATA1_HEADER.configuration_data
    gpio_count = int.from_bytes(read_register(link, count_address, 2), "little")
    entries = read_register(link, count_address + 2, GPIO_ENTRY_SIZE * gpio_count)
    problems = []
    for position in range(gpio_count):
        entry = entries[GPIO_ENTRY_SIZE * position : GPIO_ENTRY_SIZE * (position + 1)]
        (gpio_index,) = struct.unpack_from("<H", entry)
        if gpio_index & GPIO_INDEX_RESERVED:
            problems.append(f"{channel.name}: entry {position} GPIO_INDEX {gpio_index:#06x}")
        reserved = (
            bytes([entry[GPIO_ENTRY_RESERVED_BEFORE_STRENGTH]]) + entry[GPIO_ENTRY_RESERVED_TAIL:]
        )
        if any(reserved):
            problems.append(f"{channel.name}: entry {position} reserved bytes {reserved.hex(' ')}")
    return problems
