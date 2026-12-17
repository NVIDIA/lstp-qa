# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Channel 0 registers the way the message tests use them: limits, status, name, snapshots.

OBMF-ICP 1.0.0 §5.15, Table 64 (Channel 0) and Table 65 (the header of every channel). They sit on
``read_register`` and ``write_register`` of ``channel0.py``.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from utils.usb.usb import WireInterface

from .channel0 import (
    CH_NAME,
    CH_NAME_SIZE,
    CONTROL_APPLY,
    CONTROL_CLEAR_ERROR,
    CONTROL_ENABLE,
    channel_is_enabled,
    NUM_OF_CHANNELS,
    STATUS_CONFIGURATION_VALID,
    STATUS_ENABLED,
    STATUS_ERROR,
    STATUS_RESET_DONE,
    STATUS_RUNTIME_CONFIG_SUPPORTED,
    Channel,
    CHANNEL_OFFSET_TABLE,
    ERRATA1_HEADER,
    read_register,
    write_register,
)

HEALTH_MASK = 0x0F
STATUS_CONFIGURATION_LOCKED = 1 << 6


@dataclass(frozen=True)
class ChannelLimits:
    """MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE of a channel (Table 65)."""

    max_request: int
    max_response: int


@dataclass(frozen=True)
class ChannelStatus:
    """Both bytes of CHANNEL_STATUS (Table 65, Errata 1 issue 8)."""

    health: int  # bits 3:0, HEALTH_STATUS
    reset_done: bool  # bit 4, cleared by this read
    configuration_valid: bool  # bit 5
    configuration_locked: bool  # bit 6
    error: bool  # bit 7, CHANNEL_ERROR_INDICATOR
    runtime_config_supported: bool  # bit 8
    enabled: bool  # bit 9

    @classmethod
    def decode(cls, status: int) -> ChannelStatus:
        return cls(
            health=status & HEALTH_MASK,
            reset_done=bool(status & STATUS_RESET_DONE),
            configuration_valid=bool(status & STATUS_CONFIGURATION_VALID),
            configuration_locked=bool(status & STATUS_CONFIGURATION_LOCKED),
            error=bool(status & STATUS_ERROR),
            runtime_config_supported=bool(status & STATUS_RUNTIME_CONFIG_SUPPORTED),
            enabled=bool(status & STATUS_ENABLED),
        )


def read_channel_limits(link: WireInterface, channel: Channel) -> ChannelLimits:
    """MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE of the channel."""
    request_size = channel.base + ERRATA1_HEADER.max_request_payload_size
    sizes = read_register(link, request_size, 4)  # the response size follows
    max_request, max_response = struct.unpack("<HH", sizes)
    return ChannelLimits(max_request, max_response)


def read_channel_status(link: WireInterface, channel: Channel) -> ChannelStatus:
    """CHANNEL_STATUS of the channel, split into its fields."""
    header = ERRATA1_HEADER
    raw = read_register(link, channel.base + header.status, header.status_size)
    return ChannelStatus.decode(int.from_bytes(raw, "little"))


def channel_name_address(channel: Channel) -> int:
    """Channel 0 address of the channel's CHANNEL_NAME (Table 65 offset 0x02)."""
    return channel.base + CH_NAME


def read_channel_name(link: WireInterface, channel: Channel) -> bytes:
    """CHANNEL_NAME of the channel (Table 65 offset 0x02, 16 bytes, read-write)."""
    return read_register(link, channel_name_address(channel), CH_NAME_SIZE)


def write_channel_name(link: WireInterface, channel: Channel, name: bytes) -> None:
    """Short Write of ``name`` to CHANNEL_NAME, with Status 0x00 expected."""
    write_register(link, channel_name_address(channel), name)


@contextmanager
def channel_name_preserved(link: WireInterface, channel: Channel) -> Iterator[None]:
    """Put CHANNEL_NAME back as it was when the block ends, also when the test fails."""
    original = read_channel_name(link, channel)
    try:
        yield
    finally:
        write_channel_name(link, channel, original)


def _read_control(link: WireInterface, channel: Channel) -> int:
    return read_register(link, channel.base + ERRATA1_HEADER.control, 1)[0]


def _write_control(link: WireInterface, channel: Channel, value: int) -> None:
    write_register(link, channel.base + ERRATA1_HEADER.control, bytes([value]))


def disable_channel(link: WireInterface, channel: Channel) -> None:
    """Disable the channel: an apply without CHANNEL_ENABLE (Errata 1 issue 8)."""
    _write_control(link, channel, CONTROL_APPLY)


def apply_configuration(link: WireInterface, channel: Channel) -> None:
    """Set APPLY_CONFIGURATION in CHANNEL_CONTROL, so the channel takes its written settings.

    An enabled channel stays enabled: Errata 1 wants CHANNEL_ENABLE with every apply that is
    to leave the channel enabled, so the write carries it when the channel is enabled now.
    """
    enable = CONTROL_ENABLE if channel_is_enabled(link, channel) else 0
    _write_control(link, channel, enable | CONTROL_APPLY)


def clear_channel_error(link: WireInterface, channel: Channel) -> None:
    """Set CLEAR_CHANNEL_ERROR in CHANNEL_CONTROL; the error clears when its cause is gone."""
    _write_control(link, channel, _read_control(link, channel) | CONTROL_CLEAR_ERROR)


def _channel_space_size(link: WireInterface, channel: Channel) -> int:
    """Bytes from the start of the channel's header to the end of its configuration data."""
    header = ERRATA1_HEADER
    config_size = read_register(link, channel.base + header.config_size, 4)
    return header.configuration_data + int.from_bytes(config_size, "little")


def acknowledge_channel_resets(link: WireInterface, channels: Sequence[Channel]) -> None:
    """Read CHANNEL_STATUS of each channel once, which clears CHANNEL_RESET_DONE.

    The read that returns the bit clears it (Errata 1 issue 8).  Call this before the first of two
    snapshots, so that a reset left over from an earlier step is not reported as a change, while a
    reset that the request under test causes still is.
    """
    status_address = ERRATA1_HEADER.status
    for channel in channels:
        read_register(link, channel.base + status_address, 1)


def snapshot_registers(link: WireInterface, channels: Sequence[Channel]) -> dict[str, bytes]:
    """Every readable Channel 0 register and the header of each given channel, by name.

    Two snapshots compare with ``==``: a request that must change nothing leaves them equal.
    The first snapshot reads and so clears CHANNEL_RESET_DONE of each channel; call
    ``acknowledge_channel_resets`` before it, or the two differ in that bit.
    """
    count = read_register(link, NUM_OF_CHANNELS, 1)[0]
    channel0_size = CHANNEL_OFFSET_TABLE + 4 * count
    snapshot = {"Channel 0": read_register(link, 0x00, channel0_size)}
    for channel in channels:
        size = _channel_space_size(link, channel)
        snapshot[f"channel {channel.number}"] = read_register(link, channel.base, size)
    return snapshot


def reset_device(link: WireInterface) -> None:
    """Reset the Device the way the bench allows (a port reset). Channels return to defaults."""
    link.reset_port()
