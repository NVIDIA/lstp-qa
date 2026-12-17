# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The manufacturing lock, for the security test cases.

OBMF-ICP 1.0.0 section 5.15.2 Tables 64 and 65, Errata 1 issues 6, 7 and 8.  Locking is permanent,
so a test that calls ``lock_every_channel`` carries the gates ``manufacturing_lock_allowed``,
``manufacturing_mode`` and ``unlocked_device``.

The hostile writes are sent with their status unchecked: a refusal is the right answer, and the
test looks at what the Device holds afterwards, not at what it said.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils.usb.usb import WireInterface

from .channel0 import (
    APPLY_CONFIGURATION,
    CONFIG_CONTROL,
    CONFIG_STATUS,
    MANUF_CONFIG_LOCK_COMMIT,
    MANUF_CONFIG_LOCK_REQUEST,
    MANUF_CONFIG_LOCKED,
    MANUF_PERSIST_ON_APPLY,
    NUM_OF_CHANNELS,
    ERRATA1_HEADER,
    read_channel_list,
)
from .configuration import (
    CONTROL_APPLY,
    CONTROL_ENABLE,
    CONTROL_LOCK_REQUEST,
    SERIAL_9600,
    commit_every_channel,
    read_channel_state,
    read_every_configuration,
)
from .discovery import read_config_status
from .messages import CHANNEL0_MIN_DATA, send_request, short_write
from .multichannel import DataChannels

CONFIG_REGISTER_SIZE = 2  # CONFIG_STATUS and CONFIG_CONTROL
CONTROL_WRITES = (0x05, 0x09, 0x00, 0x13)  # CHANNEL_CONTROL values that must not unlock anything
# Errata 1 issue 7 separates selection of Channel 0 from the global commit.
CONFIG_CONTROL_WRITES = (
    MANUF_CONFIG_LOCK_REQUEST,
    MANUF_CONFIG_LOCK_COMMIT,
    MANUF_PERSIST_ON_APPLY,
    APPLY_CONFIGURATION,
)
READ_ONLY_START = 0x00  # OBMF_VER
CLEARING_VALUES = (0x00, 0xFF)


@dataclass(frozen=True)
class LockBits:
    """MANUF_CONFIG_LOCKED and the CONFIGURATION_LOCKED bit of each channel."""

    manufacturing: bool
    channels: dict[int, bool]  # channel number -> CONFIGURATION_LOCKED

    def every_bit_set(self) -> bool:
        """True when MANUF_CONFIG_LOCKED and the lock bit of every channel read 1."""
        return self.manufacturing and all(self.channels.values())


def _poke(link: WireInterface, address: int, data: bytes) -> None:
    """Short Writes of Channel 0 whose Status is not looked at."""
    for offset in range(0, len(data), CHANNEL0_MIN_DATA):
        chunk = data[offset : offset + CHANNEL0_MIN_DATA]
        send_request(link, short_write(address + offset, chunk))


def lock_every_channel(link: WireInterface, *, runtime_config_disable: bool | None = None) -> None:
    """Set the per-channel and then the global MANUF_CONFIG_LOCK_REQUEST until
    MANUF_CONFIG_LOCKED reads 1 (Channel 0 and every channel).  Permanent."""
    commit_every_channel(link, runtime_config_disable=runtime_config_disable)


def read_lock_bits(link: WireInterface, channels: DataChannels) -> LockBits:
    """Read MANUF_CONFIG_LOCKED and the CONFIGURATION_LOCKED bit of every channel."""
    return LockBits(
        manufacturing=bool(read_config_status(link) & MANUF_CONFIG_LOCKED),
        channels={
            channel.number: read_channel_state(link, channel).configuration_locked
            for channel in read_channel_list(link)
        },
    )


def read_images(link: WireInterface, channels: DataChannels) -> dict[int, bytes]:
    """CONFIGURATION_DATA of every channel, by channel number: the image ``I`` of the lock cases."""
    return read_every_configuration(link, read_channel_list(link))


def hostile_writes(link: WireInterface, channels: DataChannels) -> None:
    """Send every message that must not change a locked Device (TS-WIRE-SEC-004):
    CONFIGURATION_DATA writes of 0xFF; CHANNEL_CONTROL writes 0x05, 0x09, 0x00 and 0x13; a new
    Serial configuration with a lock request; another commit and a persistent apply;
    writes to every read-only Channel 0 field."""
    header = ERRATA1_HEADER
    every_channel = read_channel_list(link)
    sizes = {number: len(image) for number, image in read_images(link, channels).items()}
    for channel in every_channel:
        _poke(link, channel.base + header.configuration_data, b"\xff" * sizes[channel.number])
    for channel in every_channel:
        for value in CONTROL_WRITES:
            _poke(link, channel.base + header.control, bytes([value]))

    serial = channels.serial
    _poke(link, serial.base + header.configuration_data, SERIAL_9600)
    selection = CONTROL_ENABLE | CONTROL_APPLY | CONTROL_LOCK_REQUEST
    _poke(link, serial.base + header.control, bytes([selection]))

    for value in CONFIG_CONTROL_WRITES:
        _poke(link, CONFIG_CONTROL, value.to_bytes(CONFIG_REGISTER_SIZE, "little"))

    _poke(link, READ_ONLY_START, b"\xff" * (NUM_OF_CHANNELS + 1))
    _poke(link, CONFIG_STATUS, b"\xff" * CONFIG_REGISTER_SIZE)
    for channel in every_channel:
        _poke(link, channel.base + header.status, b"\xff" * header.status_size)


def lock_clearing_attempts(link: WireInterface, channels: DataChannels) -> list[LockBits]:
    """Write 0x00 and 0xFF to CONFIG_STATUS, CONFIG_CONTROL and every CHANNEL_STATUS, then the
    CHANNEL_CONTROL writes 0x00, 0x05, 0x09 and 0x13 on every channel.  Returns the lock bits read
    after each write (TS-WIRE-SEC-005)."""
    header = ERRATA1_HEADER
    every_channel = read_channel_list(link)
    bits_after_each_write: list[LockBits] = []

    def write_and_read(address: int, data: bytes) -> None:
        _poke(link, address, data)
        bits_after_each_write.append(read_lock_bits(link, channels))

    for value in CLEARING_VALUES:
        write_and_read(CONFIG_STATUS, bytes([value]) * CONFIG_REGISTER_SIZE)
        write_and_read(CONFIG_CONTROL, bytes([value]) * CONFIG_REGISTER_SIZE)
        for channel in every_channel:
            write_and_read(channel.base + header.status, bytes([value]) * header.status_size)
    for channel in every_channel:
        for value in CONTROL_WRITES:
            write_and_read(channel.base + header.control, bytes([value]))
    return bits_after_each_write
