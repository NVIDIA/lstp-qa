# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading what Channel 0 reports about the Device (OBMF-ICP 1.0.0 §5.15, Tables 64 and 65).

The tests of ``wire/disc`` compare these values with the spec and with the product definition
(``utils/device_config.py``). Reads use MMIO Short Read on Channel 0 over the USB bulk pipe.
Tests that check the reply themselves use ``read_obmf_ver_response`` or ``short_reads``.

The register map includes Errata 1 (7 December 2026). The functions that
change the Device (device name, CONFIG_CONTROL, the manufacturing lock, power cycle) are at the end
of this file.
"""

from __future__ import annotations

import struct
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from utils.device_config import ROLES, ExpectedChannel
from utils.params import APPLY_SETTLE_S, RESPONSE_BOUND_S
from utils.stimulus import PowerSwitch
from utils.usb.usb import UsbTimeout, WireInterface

from .channel0 import (
    APPLY_CONFIGURATION,
    CH_DEVICE_ROLE,
    CH_NAME,
    CH_NAME_SIZE,
    CH_NUMBER,
    CH_TYPE,
    CONFIG_CONTROL,
    CONTROL_APPLY,
    CONTROL_ENABLE,
    CONTROL_LOCK_REQUEST,
    CONTROL_RUNTIME_CONFIG_DISABLE,
    MANUF_CONFIG_LOCK_COMMIT,
    MANUF_CONFIG_LOCK_REQUEST,
    MANUF_CONFIG_LOCKED,
    NUM_OF_CHANNELS,
    OBMF_VER,
    RUNTIME_CONFIG_DISABLE,
    ChannelInfo,
    ChannelType,
    CONFIG_STATUS,
    VENDOR_CONFIGURATION_OFFSET,
    CHANNEL_OFFSET_TABLE,
    ERRATA1_HEADER,
    read_channel_table,
    read_obmf_ver_response as read_obmf_ver_response,
    read_register,
    vendor_region_offset as vendor_region_offset,
    write_default_configuration,
    write_register,
)
from .errors import ObmfError
from .gpio import ENTRY_SIZE as GPIO_ENTRY_SIZE
from .messages import (
    CHANNEL0_MIN_DATA,
    Message,
    parse_message,
    send_request,
    short_read,
    short_write,
)
from .registers import ChannelStatus

VENDOR_ID, DEVICE_ID = 0x02, 0x04
DEVICE_NAME, DEVICE_NAME_SIZE = 0x06, 32
CHANNEL_NAME_SIZE = CH_NAME_SIZE
DEFINED_ROLES = (0, 1, 2)  # Producer, Consumer, Symmetric (Errata 1 issue 8)

# The name of each channel type in a device config ("type:" of a channel).
CHANNEL_TYPES = {
    "mmio": ChannelType.MMIO,
    "gpio": ChannelType.GPIO,
    "serial": ChannelType.SERIAL,
    "i2c_controller": ChannelType.I2C_CONTROLLER,
}

# CONFIG_SIZE of a channel type that does not depend on the configuration (Table 75 to 79).
FIXED_CONFIG_SIZE = {ChannelType.MMIO: 12, ChannelType.SERIAL: 7, ChannelType.I2C_CONTROLLER: 7}
GPIO_CONFIG_SIZE_BASE = 2  # GPIO_COUNT precedes the entries (Table 76).


@dataclass(frozen=True)
class ChannelHeader:
    """The whole header of one channel configuration space (Table 65), as the Device reports it.

    The tests of ``wire/disc`` compare every field with the spec.  A test that only needs to find
    and use a channel takes the lighter ``ChannelInfo`` of ``channel0.py`` (``info()`` gives it).
    """

    entry: int  # position in the CHANNEL_OFFSET table, counted from 1
    base: int  # start of the channel's configuration space in Channel 0
    type: int
    number: int
    name: bytes  # the 16 bytes of CHANNEL_NAME, as read
    role: int
    status: int  # CHANNEL_STATUS: bits 3:0 HEALTH_STATUS, bit 5 valid, bit 7 error, 2 bytes
    max_request: int
    max_response: int
    config_size: int
    configuration_data: int  # offset of CONFIGURATION_DATA in the channel's space (a map fact)

    def info(self) -> ChannelInfo:
        """The same channel as the ``ChannelInfo`` that ``read_channel_list`` returns."""
        return ChannelInfo(number=self.number, type=self.type, name=self.text_name, base=self.base)

    @property
    def health(self) -> int:
        return ChannelStatus.decode(self.status).health

    @property
    def error_indicator(self) -> bool:
        return ChannelStatus.decode(self.status).error

    @property
    def text_name(self) -> str:
        """CHANNEL_NAME up to its first NUL, decoded; undecodable bytes become U+FFFD."""
        return self.name.split(b"\0", 1)[0].decode(errors="replace")


# ------------------------------------------------------------------ Channel 0 identity


def read_vendor_id(link: WireInterface) -> int:
    """VENDOR_ID (Table 64 offset 0x02): the vendor's PCI-SIG Vendor ID, 0xFFFF when it has none."""
    return int.from_bytes(read_register(link, VENDOR_ID, 2), "little")


def read_device_id(link: WireInterface) -> int:
    """DEVICE_ID (Table 64 offset 0x04)."""
    return int.from_bytes(read_register(link, DEVICE_ID, 2), "little")


def pad_device_name(name: bytes) -> bytes:
    """``name`` followed by 0x00 up to the 32 bytes of OBMF_DEVICE_NAME."""
    return name.ljust(DEVICE_NAME_SIZE, b"\0")


def read_device_name(link: WireInterface) -> bytes:
    """OBMF_DEVICE_NAME (Table 64 offset 0x06): the 32 bytes as read."""
    return read_register(link, DEVICE_NAME, DEVICE_NAME_SIZE)


def text_of(raw_name: bytes) -> str:
    """The string in a NUL-padded field: the bytes before the first NUL, decoded."""
    return raw_name.split(b"\0", 1)[0].decode(errors="replace")


def nul_padded_utf8_problem(raw: bytes) -> str:
    """Why ``raw`` is not a UTF-8 string padded with 0x00; an empty string when it is."""
    text, _, padding = raw.partition(b"\0")
    try:
        text.decode("utf-8")
    except UnicodeDecodeError as error:
        return f"the bytes before the first 0x00 are not UTF-8 ({error.reason})"
    if padding.strip(b"\0"):
        return f"a byte other than 0x00 follows the first 0x00: {raw.hex(' ')}"
    return ""


# ------------------------------------------------------------------ the channel list


def read_channel_count(link: WireInterface) -> int:
    """NUM_OF_CHANNELS (Table 64 offset 0x26)."""
    return read_register(link, NUM_OF_CHANNELS, 1)[0]


def read_offset_table(link: WireInterface, entries: int | None = None) -> tuple[int, ...]:
    """The CHANNEL_OFFSET entries, 4 bytes each; ``entries`` defaults to NUM_OF_CHANNELS."""
    count = read_channel_count(link) if entries is None else entries
    raw = read_register(link, CHANNEL_OFFSET_TABLE, 4 * count)
    return struct.unpack(f"<{count}I", raw)


def offset_table_end(link: WireInterface) -> int:
    """First address after the CHANNEL_OFFSET entries that NUM_OF_CHANNELS announces."""
    return CHANNEL_OFFSET_TABLE + 4 * read_channel_count(link)


def read_channel_header(link: WireInterface, entry: int, base: int) -> ChannelHeader:
    """The header at ``base``, the channel of table entry ``entry`` (counted from 1)."""
    header = ERRATA1_HEADER
    raw = read_register(link, base, header.configuration_data)
    max_request, max_response = (
        struct.unpack_from("<H", raw, offset)[0]
        for offset in (header.max_request_payload_size, header.max_response_payload_size)
    )
    (config_size,) = struct.unpack_from("<I", raw, header.config_size)
    status = int.from_bytes(raw[header.status : header.status + header.status_size], "little")
    return ChannelHeader(
        entry=entry,
        base=base,
        type=raw[CH_TYPE],
        number=raw[CH_NUMBER],
        name=raw[CH_NAME : CH_NAME + CH_NAME_SIZE],
        role=raw[CH_DEVICE_ROLE],
        status=status,
        max_request=max_request,
        max_response=max_response,
        config_size=config_size,
        configuration_data=header.configuration_data,
    )


def read_channel_headers(link: WireInterface) -> list[ChannelHeader]:
    """The header of every listed channel, in table order.

    Fails when an entry does not lead to the header of its channel (``read_channel_table``).
    """
    return [read_channel_header(link, entry, base) for entry, base in read_channel_table(link)]


def channel_type_is_defined(channel_type: int) -> bool:
    """True for 0x01 to 0x0C and 0xF8 to 0xFF (Table 65)."""
    return 0x01 <= channel_type <= 0x0C or 0xF8 <= channel_type <= 0xFF


def channel_span(header: ChannelHeader) -> range:
    """Addresses of the channel's whole configuration space: header and configuration data."""
    return range(header.base, header.base + header.configuration_data + header.config_size)


def read_configuration_space(link: WireInterface, header: ChannelHeader) -> bytes:
    """Header and configuration data of the channel, read in Short Reads of 64 bytes."""
    return read_register(link, header.base, len(channel_span(header)))


def blocks_of(length: int) -> list[int]:
    """Sizes of the Short Reads that cover ``length`` bytes: 64 bytes each, the last one shorter."""
    return [
        min(CHANNEL0_MIN_DATA, length - offset) for offset in range(0, length, CHANNEL0_MIN_DATA)
    ]


def short_reads(link: WireInterface, address: int, length: int) -> list[Message]:
    """The responses to the Short Reads that cover ``length`` bytes at ``address``.

    Unlike ``read_register`` this does not fail on a bad status: the test looks at the statuses.
    """
    responses = []
    offset = 0
    for size in blocks_of(length):
        responses.append(send_request(link, short_read(address + offset, size)))
        offset += size
    return responses


def read_only_register_fields(channels: Sequence[ChannelHeader]) -> dict[str, tuple[int, int]]:
    """The registers of Channel 0 and of ``channels`` that the map marks read-only, by name.

    The value of each name is ``(address, size)``.  A test that writes over them can do so
    without changing the Device: no register in the list acts on a write. CONFIG_STATUS is
    read-only; CONFIG_CONTROL holds the commit trigger and must never be in the list.
    """
    header = ERRATA1_HEADER
    fields = {
        "OBMF_VER": (OBMF_VER, 2),
        "VENDOR_ID": (VENDOR_ID, 2),
        "DEVICE_ID": (DEVICE_ID, 2),
        "NUM_OF_CHANNELS": (NUM_OF_CHANNELS, 1),
        "CONFIG_STATUS": (CONFIG_STATUS, 2),
        "VENDOR_CONFIGURATION_OFFSET": (VENDOR_CONFIGURATION_OFFSET, 4),
    }
    for entry in range(1, len(channels) + 1):
        fields[f"CHANNEL_OFFSET {entry}"] = (CHANNEL_OFFSET_TABLE + 4 * (entry - 1), 4)
    for channel in channels:
        per_channel = {
            "CHANNEL_TYPE": (CH_TYPE, 1),
            "CHANNEL_NUMBER": (CH_NUMBER, 1),
            "DEVICE_ROLE": (CH_DEVICE_ROLE, 1),
            "CHANNEL_STATUS": (header.status, header.status_size),
            "CHANNEL_SPECIFIC_STATUS": (header.specific_status, 1),
            "payload size limits": (header.max_request_payload_size, 4),
            "CONFIG_SIZE": (header.config_size, 4),
        }
        for name, (offset, size) in per_channel.items():
            fields[f"{name} of channel {channel.number}"] = (channel.base + offset, size)
    return fields


# ------------------------------------------------------------------ expectations


def expected_config_size(link: WireInterface, header: ChannelHeader) -> int | None:
    """CONFIG_SIZE that the spec gives for the channel's type; ``None`` for a type not covered."""
    if header.type == ChannelType.GPIO:
        # GPIO_COUNT is the first field of the configuration data (Table 76).
        count_address = header.base + header.configuration_data
        gpio_count = int.from_bytes(read_register(link, count_address, 2), "little")
        return GPIO_CONFIG_SIZE_BASE + GPIO_ENTRY_SIZE * gpio_count
    return FIXED_CONFIG_SIZE.get(header.type)


def listed_channel(header: ChannelHeader) -> ExpectedChannel:
    """The channel the Device lists, in the words of a device config.

    A type or role that the suite has no name for is written as its number, so that it is
    reported rather than hidden.
    """
    type_name = next(
        (name for name, value in CHANNEL_TYPES.items() if value == header.type),
        f"{header.type:#04x}",
    )
    role_name = next((name for name, value in ROLES.items() if value == header.role), None)
    return ExpectedChannel(
        name=header.text_name, type=type_name, role=role_name or str(header.role)
    )


# ------------------------------------------------------------------ changing the Device
# These change what the Device holds.  A test that calls them puts the old value back, or says in
# its Setup that it cannot (the manufacturing lock).

CONFIG_CONTROL_SIZE = 2  # Errata 1 issue 7; the register is new in Errata 1


def power_cycle(link: WireInterface, power_switch: PowerSwitch) -> None:
    """Switch the Device's power off and on, wait until it enumerates, and claim it again.

    Afterwards ``link`` is usable as it is after ``link.reset_port()``.  Only a bench with a
    ``PowerSwitch`` can do this (the simulator has one; a hardware bench has none yet), so the
    tests that call it skip on any other bench.
    """
    power_switch.cycle()
    link.reclaim()


def read_config_control(link: WireInterface) -> int:
    """CONFIG_CONTROL (Errata 1 issue 7, Channel 0 offset 0x2A, 2 bytes) as a number."""
    return int.from_bytes(read_register(link, CONFIG_CONTROL, CONFIG_CONTROL_SIZE), "little")


def write_config_control(link: WireInterface, value: int) -> int:
    """Short Write of ``value`` (2 bytes) to CONFIG_CONTROL; returns the response Status.

    The status is returned, not checked, so that a test can look at the answer to a write that
    sets reserved bits.
    """
    data = value.to_bytes(CONFIG_CONTROL_SIZE, "little")
    return send_request(link, short_write(CONFIG_CONTROL, data)).status


def read_config_status(link: WireInterface) -> int:
    """CONFIG_STATUS as a number: 2 bytes at 0x28 (Errata 1 issue 7)."""
    return int.from_bytes(read_register(link, CONFIG_STATUS, 2), "little")


def apply_channel0_configuration(
    link: WireInterface, *, runtime_config_disable: bool = False
) -> None:
    """Set CONFIG_CONTROL bit 2 (APPLY_CONFIGURATION), check that it reads 0, and let it settle.

    Errata 1 issue 7: Channel 0 registers (the device name) are buffered until this bit is set.
    The bit is a write-1 trigger: it reads 0 from the first read on and does not show when the
    apply is done, and the spec gives no signal for that.  So the function waits
    ``APPLY_SETTLE_S`` and a test that knows the result it expects reads it until it shows.
    Errata 1: RUNTIME_CONFIG_DISABLE is set by the apply that carries it, so
    ``runtime_config_disable`` is the value that this write gives it.
    """
    disable = RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    status = write_config_control(link, disable | APPLY_CONFIGURATION)
    if status != 0:
        raise ObmfError(f"CONFIG_CONTROL write to apply the configuration: Status {status:#04x}")
    if read_config_control(link) & APPLY_CONFIGURATION:
        raise ObmfError("APPLY_CONFIGURATION reads 1 right after it was written; it should read 0")
    time.sleep(APPLY_SETTLE_S)


def write_device_name(link: WireInterface, name: bytes) -> None:
    """Short Write of ``name`` (32 bytes) to OBMF_DEVICE_NAME. It takes effect at the next apply.

    OBMF_DEVICE_NAME is read-write (Errata 1 issue 7).
    """
    if len(name) != DEVICE_NAME_SIZE:
        raise ValueError(f"OBMF_DEVICE_NAME is {DEVICE_NAME_SIZE} bytes, got {len(name)}")
    write_register(link, DEVICE_NAME, name)


def lock_manufacturing_configuration(link: WireInterface, *, runtime_config_disable: bool) -> None:
    """Commit Channel 0 and every channel, so that MANUF_CONFIG_LOCKED reads 1.

    Every channel is enabled with its default configuration and asks to be locked, Channel 0 asks
    too, then one write of CONFIG_CONTROL commits all of it.  The selecting writes also apply, which
    sets RUNTIME_CONFIG_DISABLE of Channel 0 and of every channel to ``runtime_config_disable``
    (Errata 1: only an apply sets it).
    The lock may be permanent on a Device that persists it, which is why the tests that call this
    require ``manufacturing_mode``, and why they are bench runs.
    """
    write_default_configuration(link)
    channel_disable = CONTROL_RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    for channel in read_channel_headers(link):
        address = channel.base + ERRATA1_HEADER.control
        selection = CONTROL_ENABLE | CONTROL_APPLY | CONTROL_LOCK_REQUEST | channel_disable
        write_register(link, address, bytes([selection]))
    disable = RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    for action, bits in (
        ("select Channel 0", MANUF_CONFIG_LOCK_REQUEST | disable | APPLY_CONFIGURATION),
        ("commit", MANUF_CONFIG_LOCK_COMMIT),
    ):
        status = write_config_control(link, bits)
        if status != 0:
            raise ObmfError(f"CONFIG_CONTROL write to {action}: Status {status:#04x}")
    if not read_config_status(link) & MANUF_CONFIG_LOCKED:
        raise ObmfError(
            "MANUF_CONFIG_LOCKED reads 0 after every channel asked to be locked and committed"
        )


def send_request_amid_traffic(link: WireInterface, request: bytes, busy: list[bytes]) -> Message:
    """Send ``request`` while the requests in ``busy`` are outstanding; return its response.

    Every request in ``busy`` goes out first and none is answered when ``request`` is sent. The
    responses may come back in any order, so each is told apart by its channel number: the one
    on ``request``'s channel is returned and the others are dropped.  A channel that got several
    requests must send that many responses; the answer is the last of them.

    Only messages with RqResp 1 count as responses.  A request that the Device starts (a GPIO
    Interrupt Notify on the requested channel, for example) is kept in ``link.passed_over`` and
    does not take the place of a response.  Fails when a response does not arrive within
    ``RESPONSE_BOUND_S`` for each request sent.
    """
    all_requests = [*busy, request]
    for outstanding_request in all_requests:
        link.send_message(outstanding_request)
    wanted_channel, answer = request[0], None
    responses_owed = Counter(outstanding[0] for outstanding in all_requests)
    deadline = time.monotonic() + RESPONSE_BOUND_S * len(all_requests)
    while sum(responses_owed.values()):
        try:
            reply = link.read_message(max(deadline - time.monotonic(), 0.0))
        except UsbTimeout:
            owed = {channel: count for channel, count in responses_owed.items() if count}
            raise ObmfError(
                f"{len(all_requests)} requests were held outstanding; no response arrived for "
                f"(channel: responses owed) {owed}"
            )
        message = parse_message(reply.data)
        if message.rq_resp == 0:
            link.passed_over.append(reply)  # a request of the Device, not an answer
        elif responses_owed[message.channel] > 0:
            responses_owed[message.channel] -= 1
            if message.channel == wanted_channel:
                answer = message
    return answer
