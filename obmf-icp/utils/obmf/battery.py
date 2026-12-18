# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sets of requests that several tests send: the valid ones, and the batteries of every kind.

OBMF-ICP 1.0.0 §5.2 (status codes, Table 4 and the per-channel tables).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from utils.usb.usb import WireInterface

from .channel0 import (
    OBMF_VER,
    ChannelInfo,
    ChannelType,
    ERRATA1_HEADER,
    channel_is_enabled,
    enable_channel,
    find_readable_address,
    find_writable_address,
    read_channel_list,
    read_register,
    wait_until_enabled,
    write_register,
)
from .defects import RESERVED_GPIO_COMMAND, empty_request, unlisted_channel_number
from .errors import ObmfError, ObmfUnavailable
from .gpio import find_gpio_channel, first_output_pin, get_values_request, set_values
from .i2c import I2cControllerChannel, read_request
from .messages import Message, byte_pattern, frame, send_request, short_read, short_write
from .mmio import ADDRESS_SIZE
from .registers import disable_channel
from .serial import find_serial_channel, transmit, transmit_request_of_size

# The 4 bytes that ``send_valid_requests`` writes to a writable location and reads back.
VALID_WRITE_DATA = byte_pattern(4)

SERIAL_TEST_CHARACTERS = b"OBMF"  # 4 characters
EEPROM_ADDRESS = 0x50  # a read from an address nobody answers is a NACK, which is also a status
LOW = 0

# Types 0 to 7 of the MMIO battery: the two that exist and the six that are reserved.
MMIO_TRANSACTION_TYPES = range(8)
SHORT_WRITE, LONG_WRITE = 1, 3
MMIO_ADDRESSES = (0x00, 0x26, 0xFFFFF000, 0xFFFFFFFF)
MMIO_LENGTHS = (0, 2, 4, 0xFFFF)
OUT_OF_RANGE_ADDRESS = 0xFFFFF000

# Status values 0x40 and up that the table of each channel type defines (Core Tables 7, 17, 21,
# 25, 30, 34, 45, 49, 54 and 60). Channel 0 is described by the MMIO table.
_DEFINED_STATUSES: dict[int, frozenset[int]] = {
    0: frozenset({0x40, 0x41}),  # Channel 0: the MMIO table
    1: frozenset({0x40, 0x41}),  # MMIO: address out of range, access denied
    2: frozenset({0x40, 0x41, 0x42}),  # GPIO: index, interrupt, invalid operation
    3: frozenset({0x40}),  # Serial: line timeout
    4: frozenset({0x40, 0x41, 0x42, 0x43}),  # I2C controller: timeout, arbitration, busy, NACK
    5: frozenset({0x40}),  # I2C target: transaction
    6: frozenset(range(0x40, 0x47)),  # I3C controller
    7: frozenset(),  # IPMI: none
    8: frozenset(),  # SPI controller: none
    9: frozenset({0x40, 0x41}),  # IO: address out of range, access denied
    10: frozenset(range(0x40, 0x44)),  # Memory device
}


@dataclass(frozen=True)
class Reply:
    """One request of a battery, and the Status that came back."""

    channel: int
    channel_type: int
    request: str  # what was sent, in words: "reserved command to GPIO, channel disabled"
    status: int


def _writable_location(link: WireInterface, length: int) -> int | None:
    """A Channel 0 address that takes ``length`` bytes in one write, or ``None`` if none does."""
    try:
        return find_writable_address(link, length)
    except ObmfUnavailable:  # the helper skips a test; a battery leaves the request out
        return None


def _mmio_responses(link: WireInterface) -> dict[str, Message]:
    """Channel 0 requests: the version, and a write of 4 bytes read back (if a place exists)."""
    responses = {"MMIO Short Read of OBMF_VER": send_request(link, short_read(OBMF_VER, 2))}
    address = _writable_location(link, len(VALID_WRITE_DATA))
    if address is None:
        return responses
    original = read_register(link, address, len(VALID_WRITE_DATA))
    try:
        responses["MMIO Short Write"] = send_request(link, short_write(address, VALID_WRITE_DATA))
        responses["MMIO Short Read"] = send_request(
            link, short_read(address, len(VALID_WRITE_DATA))
        )
    finally:
        write_register(link, address, original)
    return responses


def _gpio_responses(link: WireInterface) -> dict[str, Message]:
    try:
        gpio = find_gpio_channel(link)
    except LookupError:
        return {}
    responses = {}
    if gpio.input_pins:
        request = get_values_request(gpio, gpio.input_pins[:1])
        responses["GPIO Get Values"] = send_request(link, request)
    try:
        output = first_output_pin(link, gpio)
    except LookupError:
        return responses
    responses["GPIO Set Values"] = set_values(link, gpio, output, LOW)
    return responses


def _serial_responses(link: WireInterface) -> dict[str, Message]:
    try:
        serial = find_serial_channel(link)
    except LookupError:
        return {}
    return {"Serial transmit": transmit(link, serial, SERIAL_TEST_CHARACTERS)}


def send_valid_requests(link: WireInterface) -> dict[str, Message]:
    """One valid request for each channel type the Device has, with its response, by name.

    "MMIO Short Write" of ``VALID_WRITE_DATA`` to a writable location, "MMIO Short Read" of the
    same 4 bytes, "MMIO Short Read of OBMF_VER", "GPIO Get Values" of one input, "GPIO Set
    Values" of one output (to low), "Serial transmit" of 4 characters. A channel type the Device
    lacks is left out. Needs the channels enabled (the ``default_configuration`` fixture).
    """
    responses = _mmio_responses(link)
    responses |= _gpio_responses(link)
    responses |= _serial_responses(link)
    return responses


def _valid_request(link: WireInterface, channel: ChannelInfo) -> bytes | None:
    """A request that is valid on this channel (its own number, pins and limits), or ``None`` for
    a type with no stimulus-free one."""
    if channel.type == ChannelType.GPIO:
        gpio = find_gpio_channel(link, channel.number)
        return get_values_request(gpio, gpio.input_pins[:1]) if gpio.input_pins else None
    if channel.type == ChannelType.SERIAL:
        serial = find_serial_channel(link, channel.number)
        return transmit_request_of_size(serial, 4)  # 1 character
    if channel.type == ChannelType.I2C_CONTROLLER:
        i2c = I2cControllerChannel(channel.number, channel.base)
        return read_request(i2c, EEPROM_ADDRESS, 1)
    return None


def _requests_for(link: WireInterface, channel: ChannelInfo) -> dict[str, bytes]:
    """The valid, malformed and reserved-command request for the channel, by name."""
    requests = {}
    valid = _valid_request(link, channel)
    if valid is not None:
        requests["valid request"] = valid
    requests["malformed request (no command)"] = empty_request(channel.number)
    reserved_command = bytes([RESERVED_GPIO_COMMAND, 0, 0, 0])  # reserved in every table
    requests["reserved command"] = frame(channel.number, reserved_command)
    return requests


def every_channel_battery(link: WireInterface) -> list[Reply]:
    """A valid, a malformed and a reserved-command request to every channel, enabled and disabled.

    Each channel is enabled first, so that the "enabled" results are those of an enabled channel
    (an I2C Controller can start disabled).  Afterwards it is as it was found: the control byte
    is written back, and a channel that was enabled is enabled again, with an apply (Errata 1:
    the disabled pass applied the disable, and the raw byte alone does not undo it).
    """
    replies = []
    for channel in read_channel_list(link):
        control_address = channel.base + ERRATA1_HEADER.control
        original_control = read_register(link, control_address, 1)
        was_enabled = channel_is_enabled(link, channel)
        enable_channel(link, channel)
        if not wait_until_enabled(link, channel):
            raise ObmfError(f"channel {channel.number} ({channel.name!r}) does not become enabled")
        requests = _requests_for(link, channel)  # built while the channel is enabled
        try:
            for state in ("enabled", "disabled"):
                if state == "disabled":
                    disable_channel(link, channel)
                for what, request in requests.items():
                    status = send_request(link, request).status
                    replies.append(
                        Reply(channel.number, channel.type, f"{what}, channel {state}", status)
                    )
        finally:
            write_register(link, control_address, original_control)
            if was_enabled:
                enable_channel(link, channel)
    return replies


def _mmio_request(transaction_type: int, address: int, length: int) -> bytes:
    """A Channel 0 request of any MMIO transaction type; a write carries ``length`` bytes.

    The address has the size of the transaction (Short 4 bytes, Long 8 bytes).  A reserved type
    (4 to 7) is sent as a Short one.  A read ends with the Read Length, a write with its data.
    """
    mmio_header = bytes([transaction_type, 0])
    address_bytes = address.to_bytes(ADDRESS_SIZE.get(transaction_type, 4), "little")
    is_write = transaction_type in (SHORT_WRITE, LONG_WRITE)
    if is_write:
        data = b"" if length == 0xFFFF else byte_pattern(length)  # 0xFFFF bytes cannot be sent
        return frame(0, mmio_header + address_bytes + data)
    return frame(0, mmio_header + address_bytes + struct.pack("<H", length))


def channel0_mmio_battery(link: WireInterface) -> list[Reply]:
    """Channel 0 requests of MMIO transaction types 0 to 7.

    Each type is sent with addresses 0x00, 0x26, 0xFFFFF000 and 0xFFFFFFFF, and with lengths
    0, 2, 4 and 0xFFFF (a write carries that many data bytes, except for 0xFFFF). Writes land on
    read-only registers and on addresses outside the map; the test resets the Device afterwards.
    """
    replies = []
    for transaction_type in MMIO_TRANSACTION_TYPES:
        for address in MMIO_ADDRESSES:
            for length in MMIO_LENGTHS:
                request = _mmio_request(transaction_type, address, length)
                status = send_request(link, request).status
                what = f"MMIO type {transaction_type} at {address:#x}, length {length:#x}"
                replies.append(Reply(0, 0, what, status))
    return replies


def defined_statuses(channel_type: int) -> frozenset[int]:
    """The Status values from 0x40 to 0x7F that the table of this channel type defines.

    MMIO 0x40 and 0x41, Serial 0x40 and so on (Core Tables 7, 17, 21, 25, 30, 34, 45, 49, 54, 60).
    A type this suite has no table for defines none.
    """
    return _DEFINED_STATUSES.get(channel_type, frozenset())


def timing_requests(link: WireInterface) -> dict[str, bytes]:
    """The seven kinds of request that the response-time test sends, by name.

    A Channel 0 read of 64 bytes, a Channel 0 write of 64 bytes, a Channel 0 read out of range, a
    GPIO Get Values, a Serial transmit of the maximum size, a Serial request with an invalid
    command and a request to an unknown channel. The write is left out when the Device has no
    location that takes 64 bytes, and it leaves its pattern there.
    """
    gpio = find_gpio_channel(link)
    serial = find_serial_channel(link)
    channels = read_channel_list(link)
    requests = {"Channel 0 read of 64 bytes": short_read(find_readable_address(link, 64), 64)}
    writable = _writable_location(link, 64)
    if writable is not None:
        requests["Channel 0 write of 64 bytes"] = short_write(writable, byte_pattern(64))
    requests["Channel 0 read out of range"] = short_read(OUT_OF_RANGE_ADDRESS, 4)
    requests["GPIO Get Values"] = get_values_request(gpio, gpio.input_pins[:1])
    requests["Serial transmit of the maximum size"] = transmit_request_of_size(
        serial, serial.max_request
    )
    requests["Serial request with an invalid command"] = frame(
        serial.number, bytes([RESERVED_GPIO_COMMAND, 0, 0])
    )
    requests["request to an unknown channel"] = frame(unlisted_channel_number(channels), bytes(2))
    return requests
