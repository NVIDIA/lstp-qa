# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Channel 0 (discovery and configuration), OBMF-ICP 1.0.0 §5.15 with Errata 1 (7 December 2026).

Everything here is MMIO Short Read / Short Write on Channel 0.  Register offsets are those of
Table 64 (Channel 0) and Table 65 (the header at the start of every channel's configuration space).

Both tables use the fixed offsets of Errata 1 issues 7 and 8. Device data supplies the
channel bases, never the register layout.
"""

from __future__ import annotations

import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol

from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import BulkMessage, UsbStall, UsbTimeout, WireInterface

from .errors import ObmfError, ObmfUnavailable
from .messages import (
    CHANNEL0_MIN_DATA,
    Message,
    Status,
    is_device_request,
    byte_pattern,
    frame,
    parse_message,
    send_request,
    short_read,
    short_write,
)

# Channel 0 registers (Table 64)
OBMF_VER = 0x00  # Channel 0 address of the OBMF_VER register
OBMF_VERSION_1_0 = 0x0100
OBMF_VER_BYTES = OBMF_VERSION_1_0.to_bytes(2, "little")  # 00 01, as OBMF_VER reads
NUM_OF_CHANNELS = 0x26
RESERVED_BYTE = 0x27  # keeps CONFIG_STATUS and CONFIG_CONTROL on even offsets; reads 0
CONFIG_STATUS = 0x28  # 2 bytes, read-only; bits 15:7 are reserved
CONFIG_CONTROL = 0x2A  # 2 bytes; bits 0 RUNTIME_CONFIG_DISABLE, 1 PERSIST_ON_APPLY, 2 APPLY, 3 LOCK
VENDOR_CONFIGURATION_OFFSET = 0x2C
CHANNEL_OFFSET_TABLE = 0x30

# CONFIG_STATUS bits (Errata 1 issue 7)
MANUF_CONFIG_LOCK_SUPPORTED = 1 << 0
MANUF_CONFIG_LOCKED = 1 << 1  # Channel 0 and every channel are locked
RUNTIME_CONFIG_SUPPORTED = 1 << 2  # Channel 0 takes runtime configuration (not disabled)
MANUF_CONFIG_VALID = 1 << 3
RUNTIME_CONFIG_APPLIED = 1 << 4
CONFIGURATION_VALID = 1 << 5  # Channel 0
CONFIGURATION_LOCKED = 1 << 6  # Channel 0
CONFIG_STATUS_RESERVED = 0xFF80  # bits 15:7

# CONFIG_CONTROL bits (Errata 1 issue 7).  Bits 4:1 are triggers: write 1, they clear
# themselves.  RUNTIME_CONFIG_DISABLE is part of the next apply: it reads the value written until
# the apply (or a reset) clears it.  MANUF_CONFIG_LOCK_COMMIT reads 0.
RUNTIME_CONFIG_DISABLE = 1 << 0
MANUF_PERSIST_ON_APPLY = 1 << 1
APPLY_CONFIGURATION = 1 << 2
MANUF_CONFIG_LOCK_REQUEST = 1 << 3  # selects Channel 0 for the commit
MANUF_CONFIG_LOCK_COMMIT = 1 << 4  # the global commit
CONFIG_CONTROL_RESERVED = 0xFFE0  # bits 15:5

# Channel header (Table 65), relative to the channel's configuration space.
CH_TYPE, CH_NUMBER, CH_NAME, CH_NAME_SIZE = 0x00, 0x01, 0x02, 16
CH_DEVICE_ROLE = 0x12
CH_HEADER_SIZE = CH_DEVICE_ROLE  # up to and including CHANNEL_NAME; DEVICE_ROLE follows


@dataclass(frozen=True)
class HeaderMap:
    """Table 65 register offsets and widths (Errata 1 issue 8)."""

    status_size: int
    control_size: int
    status: int
    control: int
    specific_status: int
    specific_control: int
    max_request_payload_size: int
    max_response_payload_size: int
    reserved: int  # the first reserved byte before CONFIG_SIZE
    reserved_size: int
    reserved_before_status: int
    config_size: int
    configuration_data: int


ERRATA1_HEADER = HeaderMap(
    status_size=2, control_size=2, status=0x14, control=0x16, specific_status=0x18,
    specific_control=0x19, max_request_payload_size=0x1A, max_response_payload_size=0x1C,
    reserved=0x1E, reserved_size=2, reserved_before_status=0x13,
    config_size=0x20, configuration_data=0x24,
)  # fmt: skip

# CHANNEL_SPECIFIC_CONTROL of an I2C controller channel (I2C_CONTROLLER_CONTROL)
I2C_SCL_STATE, I2C_TRIGGER_BUS_RECOVERY, I2C_SCL_OVERRIDE_ENABLE = (1 << 1, 1 << 2, 1 << 6)

# CHANNEL_CONTROL bits (Errata 1 issue 8)
CONTROL_ENABLE, CONTROL_APPLY, CONTROL_LOCK_REQUEST, CONTROL_CLEAR_ERROR = (0x01, 0x04, 0x08, 0x10)
CONTROL_RUNTIME_CONFIG_DISABLE = 0x20
# How long a Device may take to carry out the apply of a default configuration
DEFAULT_CONFIGURATION_WAIT_S = 1.0
DEFAULT_CONFIGURATION_POLL_S = 0.01

# CHANNEL_STATUS bits (Errata 1 issue 8)
STATUS_CONFIGURATION_VALID, STATUS_ERROR = 0x20, 0x80
STATUS_RESET_DONE = 1 << 4  # Errata 1 issue 8: the read that returns 1 clears it
STATUS_RUNTIME_CONFIG_SUPPORTED = 1 << 8
# Errata 1: the channel is enabled (CHANNEL_ENABLE is write-1, not the state)
STATUS_ENABLED = 1 << 9


def read_config_size(link: WireInterface, channel: Channel) -> int:
    """CONFIG_SIZE of the channel (4 bytes of its header): the length of CONFIGURATION_DATA."""
    address = channel.base + ERRATA1_HEADER.config_size
    return int.from_bytes(read_register(link, address, 4), "little")


class ChannelType(IntEnum):
    """Channel types of Table 65 that the hub profile uses.  Extend from the spec when needed."""

    MMIO = 0x01
    GPIO = 0x02
    SERIAL = 0x03
    I2C_CONTROLLER = 0x04
    I2C_TARGET = 0x05


@dataclass(frozen=True)
class ChannelInfo:
    """Where a channel is, from the first bytes of its header: the light view of the channel list.

    This is what the tests that only use a channel need (``read_channel_list``): which one it is
    and where its configuration space starts.  ``ChannelHeader`` (``discovery.py``) is the whole
    header, read for the tests that check what the Device reports; ``ChannelHeader.info()`` gives
    the same channel as a ``ChannelInfo``.
    """

    number: int
    type: int  # a ChannelType, or an unknown value
    name: str
    base: int  # offset of the channel's configuration space in Channel 0


# ----------------------------------------------------------------- registers


def _register_data(response: Message, address: int, count: int) -> bytes:
    """Require a successful Short Read of exactly the requested number of bytes."""
    if response.status != Status.SUCCESS:
        raise ObmfError(
            f"Channel 0 read of {count} bytes at {address:#x}: Status {response.status:#04x}"
        )
    if len(response.data) != count:
        raise ObmfError(
            f"Channel 0 read of {count} bytes at {address:#x} returned "
            f"{len(response.data)} bytes ({response.raw[:16].hex(' ')}...): "
            "a response to another request?"
        )
    return response.data


def read_register(link: WireInterface, address: int, length: int) -> bytes:
    """Short Reads of Channel 0, at most ``CHANNEL0_MIN_DATA`` bytes each.  Fails on any error."""
    data = bytearray()
    for offset in range(0, length, CHANNEL0_MIN_DATA):
        count = min(CHANNEL0_MIN_DATA, length - offset)
        response = send_request(link, short_read(address + offset, count))
        data += _register_data(response, address + offset, count)
    return bytes(data)


def write_register(link: WireInterface, address: int, data: bytes) -> None:
    """Short Writes of Channel 0, at most ``CHANNEL0_MIN_DATA`` bytes each.  Fails on any error."""
    for offset in range(0, len(data), CHANNEL0_MIN_DATA):
        chunk = data[offset : offset + CHANNEL0_MIN_DATA]
        response = send_request(link, short_write(address + offset, chunk))
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"Channel 0 write of {len(chunk)} bytes at {address + offset:#x}: "
                f"Status {response.status:#04x}"
            )


def read_obmf_ver_response(link: WireInterface) -> Message:
    """Return the OBMF_VER reply unchanged for tests that check the response themselves."""
    return send_request(link, short_read(OBMF_VER, len(OBMF_VER_BYTES)))


def read_obmf_version(link: WireInterface) -> int:
    """Validate the OBMF_VER reply and decode its little-endian version number."""
    response = read_obmf_ver_response(link)
    return int.from_bytes(_register_data(response, OBMF_VER, len(OBMF_VER_BYTES)), "little")


def read_channel_table(link: WireInterface) -> list[tuple[int, int]]:
    """``(entry, base)`` of every channel the CHANNEL_OFFSET table lists, entries counted from 1.

    Validate every announced entry before returning any channel to a caller that may write.
    A zero entry would point into Channel 0 itself (DISC-007); a header must follow the table
    and hold the number of its entry (DISC-008, DISC-010).
    """
    count = read_register(link, NUM_OF_CHANNELS, 1)[0]
    table = CHANNEL_OFFSET_TABLE
    offsets = struct.unpack(f"<{count}I", read_register(link, table, 4 * count))
    listed = list(enumerate(offsets, start=1))
    for entry, base in listed:
        entry_address = table + 4 * (entry - 1)
        if base < table + 4 * count or base + ERRATA1_HEADER.configuration_data > 1 << 32:
            raise ObmfError(
                f"entry {entry} of the Channel 0 offset table at {entry_address:#x} "
                f"has invalid channel base {base:#x}: the header must fit after the table"
            )
        header_start = _short_read_data(link, base, CH_NUMBER + 1)
        if header_start is not None and header_start[CH_NUMBER] == entry:
            continue
        if header_start is None:
            found = f"{base:#x} cannot be read"
        else:
            found = f"{base:#x} holds CHANNEL_NUMBER {header_start[CH_NUMBER]}"
        raise ObmfError(
            f"entry {entry} of the Channel 0 offset table at {entry_address:#x} does not lead "
            f"to the header of channel {entry} ({found})"
        )
    return listed


def read_channel_list(link: WireInterface) -> list[ChannelInfo]:
    """The channel list that Channel 0 reports."""
    channels = []
    for _, base in read_channel_table(link):
        header = read_register(link, base, CH_HEADER_SIZE)
        raw_name = header[CH_NAME : CH_NAME + CH_NAME_SIZE]
        channels.append(
            ChannelInfo(
                number=header[CH_NUMBER],
                type=header[CH_TYPE],
                name=raw_name.split(b"\0", 1)[0].decode(errors="replace"),
                base=base,
            )
        )
    return channels


def write_default_configuration(link: WireInterface) -> None:
    """Configure and enable every channel the way the Device's default configuration says.

    The default configuration is what each channel already holds, so this enables the channel
    and applies that configuration; it fails when a channel rejects it.  A Device may
    acknowledge the apply before it has carried it out, and a channel can still show the
    CONFIGURATION_VALID of an earlier configuration, so the function waits (at most
    ``DEFAULT_CONFIGURATION_WAIT_S``) until the channel reports itself enabled.  An error that an
    earlier test left in CHANNEL_STATUS (a rejected configuration sets it) is cleared after the
    apply, as it does not say anything about the default configuration.
    """
    header = ERRATA1_HEADER
    for channel in read_channel_list(link):
        control = channel.base + header.control
        write_register(link, control, bytes([CONTROL_ENABLE | CONTROL_APPLY]))
        enabled = wait_until_enabled(link, channel)
        write_register(link, control, bytes([CONTROL_ENABLE | CONTROL_CLEAR_ERROR]))
        status = read_register(link, channel.base + header.status, 1)[0]
        if not enabled or not status & STATUS_CONFIGURATION_VALID or status & STATUS_ERROR:
            state = "enabled" if enabled else "not enabled"
            raise ObmfError(
                f"channel {channel.name!r} rejected its default configuration "
                f"(CHANNEL_STATUS {status:#04x}, {state} within "
                f"{DEFAULT_CONFIGURATION_WAIT_S} s of the apply)"
            )


def wait_until_enabled(link: WireInterface, channel: Located) -> bool:
    """Poll until the channel is enabled, the first check at once; False at the deadline."""
    return _poll(lambda: channel_is_enabled(link, channel))


def wait_for_configuration_valid(link: WireInterface, channel: Located, *, valid: bool) -> bool:
    """Poll CHANNEL_STATUS until CONFIGURATION_VALID reads ``valid``; False at the deadline.

    An apply may be acknowledged before the Device has carried it out, so a test that looks at
    the result of an apply waits for the bit to take the value it expects.  The first check is at
    once, and a Device that never shows the value is not an error here: the caller reads
    CHANNEL_STATUS next and reports what it finds.
    """
    address = channel.base + ERRATA1_HEADER.status

    def shows_valid() -> bool:
        return bool(read_register(link, address, 1)[0] & STATUS_CONFIGURATION_VALID) is valid

    return _poll(shows_valid)


def _poll(condition: Callable[[], bool]) -> bool:
    """Call ``condition`` until it is true, the first time at once; False at the deadline."""
    deadline = time.monotonic() + DEFAULT_CONFIGURATION_WAIT_S
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(DEFAULT_CONFIGURATION_POLL_S)
    return True


class Located(Protocol):
    """Anything that knows where its configuration space is: ``ChannelInfo``, ``GpioChannel``."""

    base: int


class Channel(Protocol):
    """A channel of Channel 0's list: ``ChannelInfo``, ``GpioChannel``, ``SerialChannel``."""

    number: int
    base: int


def channel_is_enabled(link: WireInterface, channel: Located) -> bool:
    """Whether the channel is enabled.

    Errata 1: CHANNEL_STATUS[CHANNEL_ENABLED], which only an apply or a reset changes.  The
    function reads the byte that holds bit 9 and not CHANNEL_RESET_DONE, which a read of the low
    byte clears.
    """
    header = ERRATA1_HEADER
    high_byte = read_register(link, channel.base + header.status + 1, 1)[0]
    return bool(high_byte & (STATUS_ENABLED >> 8))


def enable_channel(link: WireInterface, channel: Located) -> None:
    """Enable the channel with the configuration it holds: CHANNEL_ENABLE with an apply.

    Errata 1: CHANNEL_ENABLE is write-1 and the apply carries it out, so one write sets both.
    """
    control = bytes([CONTROL_ENABLE | CONTROL_APPLY])
    write_register(link, channel.base + ERRATA1_HEADER.control, control)


# ------------------------------------------------------------------ locations


def vendor_region_offset(link: WireInterface) -> int:
    """VENDOR_CONFIGURATION_OFFSET: where the vendor-defined region starts, 0 when absent."""
    return int.from_bytes(read_register(link, VENDOR_CONFIGURATION_OFFSET, 4), "little")


def vendor_offset_for_write(link: WireInterface, length: int) -> int:
    """Check the entire proposed write against the table and all channel spaces (EXT-005).

    Read CONFIG_SIZE separately: reading the whole header would clear CHANNEL_RESET_DONE.
    Zero means no vendor region, not permission to write at OBMF_VER.
    """
    channels = read_channel_table(link)
    offset = vendor_region_offset(link)
    if not offset:
        return 0
    table_end = CHANNEL_OFFSET_TABLE + 4 * len(channels)
    if offset < table_end or offset + length > 1 << 32:
        raise ObmfError(f"invalid vendor region at {offset:#x} for a write of {length} bytes")
    previous_end = table_end
    for entry, base in sorted(channels, key=lambda item: item[1]):
        size = int.from_bytes(read_register(link, base + ERRATA1_HEADER.config_size, 4), "little")
        end = base + ERRATA1_HEADER.configuration_data + size
        if base < previous_end or end > 1 << 32:
            raise ObmfError(f"invalid channel {entry} space [{base:#x}, {end:#x})")
        if offset < end and offset + length > base:
            raise ObmfError(f"vendor write at {offset:#x} overlaps channel {entry} at {base:#x}")
        previous_end = end
    return offset


def _try_exchange(link: WireInterface, request: bytes) -> BulkMessage | None:
    """Send a request and read what comes back; ``None`` when the Device refuses or is silent.

    Setup must not depend on the behaviour a test is checking, so a response that is not ended
    by a ZLP (see TS-WIRE-USB-004) is still returned: its bytes are what the caller wants.
    This function only tolerates the transport; ``_short_read_data`` checks the message.

    A request that the Device starts itself (RqResp 0) is passed over, as ``send_request`` does.
    A STALL is cleared on the endpoint that stalled: Bulk OUT when the request was refused,
    Bulk IN when the response could not be read.
    """
    try:
        link.send_message(request)
    except UsbTimeout:
        return None
    except UsbStall:
        _clear_halt(link, Direction.OUT)
        return None
    try:
        reply = link.read_message(allow_unfinished=True)
        while is_device_request(reply.data):
            link.passed_over.append(reply)
            reply = link.read_message(allow_unfinished=True)
    except UsbTimeout:
        return None
    except UsbStall:
        _clear_halt(link, Direction.IN)
        return None
    return reply


def _clear_halt(link: WireInterface, direction: Direction) -> None:
    """CLEAR_FEATURE(ENDPOINT_HALT) on the Bulk endpoint of ``direction``."""
    endpoint = link.obmf_interface().endpoints(TransferType.BULK, direction)[0]
    link.clear_halt(endpoint.b_endpoint_address)


def _short_read_data(link: WireInterface, address: int, length: int) -> bytes | None:
    """The ``length`` bytes a Short Read of Channel 0 returns, or ``None`` when it does not.

    ``None`` means: no reply, or a reply that is not the success response of a Short Read on
    Channel 0 with exactly ``length`` data bytes.  (A success reply with fewer bytes would let a
    caller overwrite more than it saved.)
    """
    reply = _try_exchange(link, short_read(address, length))
    if reply is None:
        return None
    try:
        response = parse_message(reply.data)
    except ValueError:  # shorter than the 4-byte header
        return None
    is_channel0_response = response.channel == 0 and response.rq_resp == 1
    if not is_channel0_response or response.status != Status.SUCCESS:
        return None
    if len(response.data) != length:
        return None
    return response.data


def find_readable_address(link: WireInterface, length: int) -> int:
    """A Channel 0 address that returns ``length`` bytes in one Short Read.

    Skips the test when the Device has none (it advertises no response that large).
    """
    if _short_read_data(link, OBMF_VER, length) is not None:
        return OBMF_VER
    address = vendor_region_offset(link)
    if address and _short_read_data(link, address, length) is not None:
        return address
    raise ObmfUnavailable(f"no Channel 0 location returns {length} bytes in one Short Read")


def find_writable_address(link: WireInterface, length: int) -> int:
    """A Channel 0 address that takes ``length`` bytes in one Short Write and reads them back.

    The only Channel 0 region that is plain storage is the vendor-defined one
    (VENDOR_CONFIGURATION_OFFSET).  Channel configuration data is buffered until it is applied, so
    writing test patterns there would leave junk behind.  Skips the test when the Device has no
    such region, or its region is too small.

    The bytes that were there are put back and read again to check, also when the probe itself
    goes wrong.  A region that cannot be put back fails the test: a skip would hide that the
    Device was left changed.
    """
    return _find_writable(link, length, message_size=length)


def find_writable_region(link: WireInterface, size: int) -> int:
    """A Channel 0 address from which ``size`` bytes take Short Writes and read back.

    For a test that writes at several addresses inside one stretch of storage, each write a
    message of its own: it needs the whole stretch to be there, not a single message of that
    length (``find_writable_address``).  The probe writes the stretch in Short Writes of at most
    ``CHANNEL0_MIN_DATA`` bytes, and puts the old bytes back as ``find_writable_address`` does.
    """
    return _find_writable(link, size, message_size=CHANNEL0_MIN_DATA)


def _find_writable(link: WireInterface, length: int, message_size: int) -> int:
    address = vendor_offset_for_write(link, length)
    if not address:
        raise ObmfUnavailable("the Device has no vendor-defined configuration region to write to")
    saved = _read_in_messages(link, address, length, message_size)
    if saved is None:
        raise ObmfUnavailable(
            f"the vendor-defined region does not return {length} bytes "
            f"{_in_messages(length, message_size, 'Read')}"
        )
    try:
        takes_it = _region_takes_pattern(link, address, byte_pattern(length), message_size)
    except BaseException:
        # The probe's own error is the one to report, so whether the region is back is not.
        _put_region_back(link, address, saved, message_size)
        raise
    not_restored = _put_region_back(link, address, saved, message_size)
    if not_restored:
        raise ObmfError(not_restored)
    if not takes_it:
        raise ObmfUnavailable(
            f"the vendor-defined region does not take {length} bytes "
            f"{_in_messages(length, message_size, 'Write')}"
        )
    return address


def _in_messages(length: int, message_size: int, kind: str) -> str:
    """How ``length`` bytes travel, for a message: ``in one Short Write`` or ``in Short Reads``."""
    if message_size >= length:
        return f"in one Short {kind}"
    return f"in Short {kind}s of at most {message_size} bytes"


def _read_in_messages(
    link: WireInterface, address: int, length: int, message_size: int
) -> bytes | None:
    """``length`` bytes at ``address`` in Short Reads of at most ``message_size``; else ``None``."""
    parts = []
    for offset in range(0, length, message_size):
        part = _short_read_data(link, address + offset, min(message_size, length - offset))
        if part is None:
            return None
        parts.append(part)
    return b"".join(parts)


def _write_in_messages(link: WireInterface, address: int, data: bytes, message_size: int) -> str:
    """Short Writes of at most ``message_size`` bytes.  The problem in words, "" when all worked."""
    for offset in range(0, len(data), message_size):
        chunk = data[offset : offset + message_size]
        written = _try_exchange(link, short_write(address + offset, chunk))
        if written is None:
            return f"no response to the Short Write of {len(chunk)} bytes at {address + offset:#x}"
        status = parse_message(written.data).status
        if status != Status.SUCCESS:
            return (
                f"Status {status:#04x} to the Short Write of {len(chunk)} bytes "
                f"at {address + offset:#x}"
            )
    return ""


def _region_takes_pattern(
    link: WireInterface, address: int, pattern: bytes, message_size: int
) -> bool:
    """Write ``pattern`` and read it back.  Leaves the pattern in place."""
    if _write_in_messages(link, address, pattern, message_size):
        return False
    return _read_in_messages(link, address, len(pattern), message_size) == pattern


def _put_region_back(link: WireInterface, address: int, saved: bytes, message_size: int) -> str:
    """Write ``saved`` back and read it again.  The problem in words, or "" when it is back."""
    problem = _write_in_messages(link, address, saved, message_size)
    if problem:
        return (
            f"the vendor-defined region at {address:#x} could not be put back after the probe "
            f"({problem}): the Device was left changed"
        )
    if _read_in_messages(link, address, len(saved), message_size) != saved:
        return (
            f"the vendor-defined region at {address:#x} does not hold the {len(saved)} bytes it "
            "held before the probe: the Device was left changed"
        )
    return ""


def largest_requests(link: WireInterface) -> list[bytes]:
    """For each enabled channel type, the largest request that it accepts.

    Only GPIO is covered: its largest request, a Get Values naming as many inputs as
    MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE allow, needs no equipment on the other
    side.  An I2C or serial request would act on a device or a line the Device does not own.
    Channels are enabled as a side effect.
    """
    from .gpio import GET_VALUES, find_gpio_channel  # gpio.py imports this module

    try:
        gpio = find_gpio_channel(link)
    except LookupError:
        return []
    inputs = gpio.input_pins
    if not inputs:
        return []
    entries = min((gpio.max_request - 1) // 2, (gpio.max_response - 1) // 2)
    pins = [inputs[position % len(inputs)] for position in range(max(entries, 1))]
    payload = bytes([GET_VALUES]) + b"".join(struct.pack("<H", pin) for pin in pins)
    return [frame(gpio.number, payload)]
