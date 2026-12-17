# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Traffic on several channels at once, for the multi-channel, reliability and stress cases.

The three data channels of the hub (GPIO, I2C Controller, Serial) and its EEPROM are bundled as
``DataChannels`` so a test names what it does ("send one request on each") and not how.

OBMF-ICP 1.0.0 section 3.2 Table 1 #14 and #15: a channel has one outstanding request, channels are
independent.

"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field
from enum import Enum

from utils.device_config import DeviceConfig
from utils.device_i2c import I2cDevice
from utils.params import APPLY_DEADLINE_S
from utils.usb.usb import BulkMessage, UsbTimeout, WireInterface

from .channel0 import (
    CHANNEL0_MIN_DATA,
    OBMF_VER,
    STATUS_ERROR,
    ChannelInfo,
    ERRATA1_HEADER,
    channel_is_enabled,
    enable_channel,
    read_channel_list,
    read_register,
)
from .configuration import read_configuration
from .discovery import DEVICE_ID, VENDOR_ID
from .errors import ObmfError, ObmfUnavailable
from .gpio import (
    GET_VALUES,
    GPIO_INTERRUPT_NOTIFY,
    GpioChannel,
    find_gpio_channel,
    response_pin_indexes,
)
from .i2c import I2C_WRITE_READ, I2cControllerChannel, I2cResponse, find_i2c_controller_channel
from .i2c import i2c_request
from .i2c_memory import EEPROM_PATTERN, MEMORY_ADDRESS, pointer, restore_pattern
from .i2c_memory import read_memory as read_eeprom
from .i2c_memory import write_memory as write_eeprom
from .i2c_registers import configure_i2c, read_i2c_configuration
from .messages import (
    RESPONSE_WAIT_S,
    SHORT_READ_RESPONSE_OVERHEAD,
    Message,
    Status,
    byte_pattern,
    frame,
    parse_message,
    read_responses,
    send_back_to_back,
    short_read,
)
from .registers import HEALTH_MASK, ChannelLimits, disable_channel, read_channel_limits
from .serial import (
    SerialChannel,
    accepted_character_count,
    find_serial_channel,
    is_ack,
    transmit_request,
    transmit_request_of_size,
)

HEALTHY = 1  # HEALTH_STATUS of a channel that works
IDENTITY_SIZE = 0x27  # Channel 0 from OBMF_VER up to and including NUM_OF_CHANNELS
SERIAL_TYPICAL_CHARACTERS = 8
# The request of send_one_on_each and send_valid_requests: 16 bytes, so a shifted copy shows.
VALID_REQUEST_PATTERN = byte_pattern(16)


class DataChannel(Enum):
    """One of the three channels that carry hub traffic."""

    GPIO = "gpio"
    I2C = "i2c"
    SERIAL = "serial"


@dataclass(frozen=True)
class DataChannels:
    """The enabled GPIO, I2C Controller and Serial channels and the EEPROM on the I2C bus."""

    gpio: GpioChannel
    i2c: I2cControllerChannel
    serial: SerialChannel
    memory: I2cDevice
    i2c_limits: ChannelLimits
    shadow: bytearray = field(default_factory=bytearray)  # what the EEPROM must hold

    def channel(self, which: DataChannel):
        """The channel object of ``which`` (it has ``number`` and ``base``), for the helpers that
        read or write its registers."""
        return {
            DataChannel.GPIO: self.gpio,
            DataChannel.I2C: self.i2c,
            DataChannel.SERIAL: self.serial,
        }[which]

    def number_of(self, which: DataChannel) -> int:
        """The channel number the Device lists for ``which``."""
        return self.channel(which).number

    def enable(self, link: WireInterface, which: DataChannel) -> None:
        """Enable the channel (CHANNEL_ENABLE=1 with an apply) and wait until it reads enabled."""
        channel = self.channel(which)
        enable_channel(link, channel)
        deadline = time.monotonic() + APPLY_DEADLINE_S
        while not channel_is_enabled(link, channel):
            if time.monotonic() > deadline:
                raise ObmfError(
                    f"the {which.value} channel is not enabled {APPLY_DEADLINE_S} s later"
                )

    def disable(self, link: WireInterface, which: DataChannel) -> None:
        """Disable the channel (CHANNEL_ENABLE=0 with an apply)."""
        disable_channel(link, self.channel(which))

    def write_memory(self, link: WireInterface, offset: int, data: bytes) -> None:
        """Write ``data`` to the EEPROM through the I2C channel and keep it in the shadow."""
        write_eeprom(link, self.i2c, self.memory, offset, data)
        self.shadow[offset : offset + len(data)] = data

    def read_memory(self, link: WireInterface, offset: int, length: int) -> bytes:
        """Read ``length`` bytes of the EEPROM through the I2C channel."""
        return read_eeprom(link, self.i2c, self.memory, offset, length)

    def memory_shadow(self) -> bytes:
        """What the EEPROM must hold: the pattern restored at set-up, then each ``write_memory``."""
        return bytes(self.shadow)


def find_data_channels(link: WireInterface, device: DeviceConfig) -> DataChannels:
    """Find the three channels, enable them with their default configuration and restore the
    EEPROM pattern.  Skips the test when the Device lists a channel fewer than the three."""
    try:
        gpio = find_gpio_channel(link)
        i2c = find_i2c_controller_channel(link)
        serial = find_serial_channel(link)
    except LookupError as missing:
        raise ObmfUnavailable(f"{missing}: the case needs GPIO, I2C Controller and Serial")
    if not gpio.input_pins:
        raise ObmfUnavailable(
            "the GPIO channel has no input the cases can read (Get Values needs one)"
        )
    settings = next((c.i2c for c in device.channels if c.i2c is not None), None)
    memory = settings.device(MEMORY_ADDRESS) if settings else None
    if memory is None or not memory.is_eeprom:
        raise ObmfUnavailable(f"the device config lists no EEPROM at {MEMORY_ADDRESS:#04x}")
    restore_pattern(link, i2c, memory)
    return DataChannels(
        gpio=gpio,
        i2c=i2c,
        serial=serial,
        memory=memory,
        i2c_limits=read_channel_limits(link, i2c),
        shadow=bytearray(EEPROM_PATTERN[: memory.size]),
    )


# ------------------------------------------------------------------ requests and answers


def typical_request(link: WireInterface, channels: DataChannels, which: DataChannel) -> bytes:
    """A valid request of ordinary size on ``which``: a GPIO Get Values of one pin, an I2C
    write-then-read of one EEPROM cell, or a Serial transmit of 8 characters."""
    return _request_of(channels, which, byte_pattern(SERIAL_TYPICAL_CHARACTERS), cells=1)


def _request_of(channels: DataChannels, which: DataChannel, pattern: bytes, cells: int) -> bytes:
    """The request of ``which`` that answers with ``pattern``-sized data (see ``answer_problems``).

    GPIO reads the first input pin.  I2C sets the EEPROM pointer to 0 and reads ``cells`` bytes (a
    write of the EEPROM would need a write cycle before the next request).  Serial transmits
    ``pattern``."""
    if which is DataChannel.GPIO:
        pin = channels.gpio.input_pins[0]
        return frame(channels.gpio.number, bytes([GET_VALUES]) + struct.pack("<H", pin))
    if which is DataChannel.I2C:
        return i2c_request(
            channels.i2c,
            I2C_WRITE_READ,
            channels.memory.address,
            pointer(channels.memory, 0),
            read_length=cells,
        )
    return transmit_request(channels.serial, pattern)


def _valid_request(channels: DataChannels, which: DataChannel) -> bytes:
    pattern = VALID_REQUEST_PATTERN
    return _request_of(channels, which, pattern, cells=len(pattern))


def _by_channel(
    channels: DataChannels, responses: list[Message]
) -> dict[DataChannel | None, Message]:
    """The responses under the data channel that sent them; Channel 0 under ``None``."""
    names: dict[int, DataChannel | None] = {0: None}
    names.update({channels.number_of(which): which for which in DataChannel})
    return {
        names[response.channel]: response for response in responses if response.channel in names
    }


def send_one_on_each(
    link: WireInterface, channels: DataChannels, pattern: bytes
) -> dict[DataChannel, Message]:
    """Send, before reading any response, one GPIO Get Values, one I2C write-then-read of the
    EEPROM cell at offset 0 (sets the pointer, reads ``len(pattern)`` bytes) and one Serial
    transmit of ``pattern``.  Then read the three responses.  Returns each response under its
    channel."""
    requests = [_request_of(channels, which, pattern, len(pattern)) for which in DataChannel]
    responses = send_back_to_back(link, *requests)
    return {
        which: response for which, response in _by_channel(channels, responses).items() if which
    }


def send_valid_requests(
    link: WireInterface,
    channels: DataChannels,
    *,
    only: DataChannel | None = None,
    skipping: DataChannel | None = None,
    together: bool = False,
    read_responses: bool = True,
    channel0: bool = True,
) -> dict[DataChannel | None, Message]:
    """Send one valid request on each data channel (``only`` the one named, or all but
    ``skipping``) and a Channel 0 Short Read of OBMF_VER (left out when ``only`` is given or
    ``channel0`` is false).
    With ``together`` the requests go out in one pipeline before any response is read.  Returns
    the responses by channel (Channel 0 under ``None``); empty when ``read_responses`` is false
    and the test reads Bulk IN itself."""
    chosen = [only] if only else [which for which in DataChannel if which is not skipping]
    requests = [_valid_request(channels, which) for which in chosen]
    if only is None and channel0:
        requests.append(short_read(OBMF_VER, 2))
    if not read_responses:
        for request in requests:
            link.send_message(request)
        return {}
    if together:
        return _by_channel(channels, send_back_to_back(link, *requests))
    responses = [send_back_to_back(link, request)[0] for request in requests]
    return _by_channel(channels, responses)


def answer_problems(
    channels: DataChannels, which: DataChannel, response: Message, pattern: bytes
) -> list[str]:
    """Why ``response`` is not the correct answer of ``which`` to the request of
    ``send_one_on_each(..., pattern)`` or ``send_valid_requests``: channel number, RqResp,
    status 0x00 and data.  An empty list means the response is correct."""
    problems = []
    if response.channel != channels.number_of(which):
        problems.append(f"{which.value}: answered on channel {response.channel}")
    if response.rq_resp != 1:
        problems.append(f"{which.value}: RqResp is {response.rq_resp}")
    if response.status != Status.SUCCESS:
        return problems + [f"{which.value}: status {response.status:#04x}"]
    wrong = _data_problem(channels, which, response, pattern)
    return problems + ([f"{which.value}: {wrong}"] if wrong else [])


def _data_problem(
    channels: DataChannels, which: DataChannel, response: Message, pattern: bytes
) -> str:
    """What is wrong with the data of a successful response, or an empty string."""
    if which is DataChannel.GPIO:
        wanted = [channels.gpio.input_pins[0]]
        found = response_pin_indexes(response)
        return "" if found == wanted else f"pins {found}, expected {wanted}"
    if which is DataChannel.I2C:
        found = I2cResponse(response.status, response.payload).data
        wanted = channels.memory_shadow()[: len(pattern)]
        return "" if found == wanted else f"EEPROM data {found.hex()}, expected {wanted.hex()}"
    if not is_ack(response):
        return "the transmit was not acknowledged"
    count = accepted_character_count(response)
    return "" if count == len(pattern) else f"accepted {count} characters of {len(pattern)}"


# ----------------------------------------------------------------------- stalls and load


def fill_serial_buffer(link: WireInterface, channels: DataChannels, flood_limit: int) -> bool:
    """Send Serial transmit requests of maximum size until a response has Packet ACK/NACK=1 with
    Accepted Character Count 0, or ``flood_limit`` requests have been sent.  True when the buffer
    filled.  The test skips when it never does: the case does not apply to the Device."""
    request = transmit_request_of_size(channels.serial, channels.serial.max_request)
    for _ in range(flood_limit):
        response = send_back_to_back(link, request)[0]
        if not is_ack(response) and accepted_character_count(response) == 0:
            return True
    return False


def largest_request(channels: DataChannels, which: DataChannel) -> bytes:
    """A valid request of ``which`` with the largest payload the Device takes.

    GPIO names pins until MAX_REQUEST_PAYLOAD_SIZE or MAX_RESPONSE_PAYLOAD_SIZE is reached.
    Serial transmits MAX_REQUEST_PAYLOAD_SIZE less its header.  I2C reads the most the response
    holds, capped at the EEPROM size: a write of the request limit would change the EEPROM.
    """
    if which is DataChannel.GPIO:
        gpio = channels.gpio
        entries = min((gpio.max_request - 1) // 2, (gpio.max_response - 1) // 2)
        pins = [gpio.input_pins[n % len(gpio.input_pins)] for n in range(max(entries, 1))]
        payload = bytes([GET_VALUES]) + b"".join(struct.pack("<H", pin) for pin in pins)
        return frame(gpio.number, payload)
    if which is DataChannel.I2C:
        length = min(channels.i2c_limits.max_response - 4, channels.memory.size)
        return _request_of(channels, which, b"", cells=length)
    return transmit_request_of_size(channels.serial, channels.serial.max_request)


def send_loaded_round(link: WireInterface, channels: DataChannels) -> list[Message]:
    """Send one maximum-size request on each data channel and, behind them, a Channel 0 Short
    Read of VENDOR_ID and DEVICE_ID.  Read the four responses."""
    requests = [largest_request(channels, which) for which in DataChannel]
    requests.append(short_read(VENDOR_ID, DEVICE_ID - VENDOR_ID + 2))
    return send_back_to_back(link, *requests)


def saturated_round(
    link: WireInterface, channels: DataChannels, busy: DataChannel, other: DataChannel
) -> dict[DataChannel, Message | None]:
    """Send one maximum-size request on ``busy`` and one valid request on ``other``, each the only
    outstanding request of its channel.  Read both responses; ``None`` for a channel that gave
    none within the response bound."""
    link.send_message(largest_request(channels, busy))
    link.send_message(_valid_request(channels, other))
    arrived = _by_channel(channels, read_responses(link, count=2))
    return {busy: arrived.get(busy), other: arrived.get(other)}


def read_bulk_messages(link: WireInterface, count: int) -> list[BulkMessage]:
    """Messages from Bulk IN, each read packet by packet to its ending, until ``count`` of them
    are responses (RqResp 1).  A request that the Device starts (a Serial character) is returned
    too and does not count.  Stops at the first silence, so fewer come back when the Device sent
    fewer."""
    messages: list[BulkMessage] = []
    responses = 0
    while responses < count:
        try:
            message = link.read_message(RESPONSE_WAIT_S, allow_unfinished=True)
        except UsbTimeout:
            break
        messages.append(message)
        responses += _is_response(message)
    return messages


def _is_response(message: BulkMessage) -> bool:
    return len(message.data) >= 4 and bool(message.data[1] & 0x80)


def interleaving_problems(
    messages: list[BulkMessage], expected_channels: list[int], max_packet_size: int
) -> list[str]:
    """Why the Bulk IN messages are not the one-message-per-response that the Device must send:
    a message whose length differs from its header Size, one that does not end with a short or a
    zero-length packet, a channel number that was not asked for, or a count other than
    ``len(expected_channels)``.  A message with RqResp 0 is the Device's own request (a Serial
    character, an interrupt) and is not counted.  An empty list means the responses arrived whole.
    """
    problems = []
    channels_seen = []
    for message in messages:
        raw = message.data
        if not _is_response(message):
            continue  # a Device-started request, or too short to say anything
        channels_seen.append(raw[0])
        size = int.from_bytes(raw[2:4], "little")
        if len(raw) != 4 + size:
            problems.append(f"channel {raw[0]}: {len(raw)} bytes, header Size says {4 + size}")
        last = message.packets[-1]
        if message.unfinished or (len(last.data) >= max_packet_size and not last.is_zlp):
            problems.append(
                f"channel {raw[0]}: the message does not end with a short packet or ZLP"
            )
    if sorted(channels_seen) != sorted(expected_channels):
        problems.append(
            f"responses on channels {sorted(channels_seen)}, asked {sorted(expected_channels)}"
        )
    return problems


# ------------------------------------------------------------------------------- state


@dataclass(frozen=True)
class DeviceState:
    """Everything a test compares before and after traffic: the Channel 0 identity registers,
    the channel table, CHANNEL_STATUS and CONFIGURATION_DATA of every channel, and the EEPROM."""

    registers: dict[str, bytes]
    channel_table: tuple[ChannelInfo, ...]
    configurations: dict[int, bytes]
    channel_status: dict[int, bytes]
    eeprom: bytes

    def unhealthy_channels(self) -> list[int]:
        """Channel numbers whose HEALTH_STATUS is not 1 or whose CHANNEL_ERROR_INDICATOR is set."""
        return [
            number
            for number, status in self.channel_status.items()
            if status[0] & HEALTH_MASK != HEALTHY or status[0] & STATUS_ERROR
        ]

    def differences_from(self, earlier: DeviceState, *, ignoring: int | None = None) -> list[str]:
        """What changed since ``earlier``, one line each.  Empty when identical.  ``ignoring`` is
        a channel number whose status and configuration are left out of the comparison."""
        found = []
        if self.registers != earlier.registers:
            found += [
                f"register block {name} changed"
                for name in self.registers
                if self.registers[name] != earlier.registers.get(name)
            ]
        if self.channel_table != earlier.channel_table:
            found.append("the channel table changed")
        for label, now, before in (
            ("CONFIGURATION_DATA", self.configurations, earlier.configurations),
            ("CHANNEL_STATUS", self.channel_status, earlier.channel_status),
        ):
            found += [
                f"{label} of channel {number} changed"
                for number in now
                if number != ignoring and now[number] != before.get(number)
            ]
        if self.eeprom != earlier.eeprom:
            found.append("the EEPROM changed")
        return found


def read_state(link: WireInterface, channels: DataChannels) -> DeviceState:
    """Read the ``DeviceState``.  Reading CHANNEL_STATUS clears CHANNEL_RESET_DONE, so a test
    that watches that bit does not call this between the reset and its own read."""
    table = tuple(read_channel_list(link))
    header = ERRATA1_HEADER
    return DeviceState(
        registers={"Channel 0 identity": read_register(link, 0x00, IDENTITY_SIZE)},
        channel_table=table,
        configurations={c.number: read_configuration(link, c) for c in table},
        channel_status={
            c.number: read_register(link, c.base + header.status, header.status_size) for c in table
        },
        eeprom=read_eeprom(link, channels.i2c, channels.memory, 0, channels.memory.size),
    )


def largest_channel0_read(link: WireInterface) -> bytes:
    """A Channel 0 Short Read of the largest length that MAX_MMIO_READ_SIZE and wMaxRdTransferSize
    allow, at an address that can be read.  The length is tried from the transfer limit down, and
    ends at ``CHANNEL0_MIN_DATA``, which every Device takes (Core Table 1 #30)."""
    room = link.functional().w_max_rd_transfer_size - SHORT_READ_RESPONSE_OVERHEAD
    for length in sorted({room, 512, 256, 128}, reverse=True):
        if not CHANNEL0_MIN_DATA < length <= room:
            continue
        reply = link.exchange(short_read(OBMF_VER, length))
        if reply and parse_message(reply.data).status == Status.SUCCESS:
            return short_read(OBMF_VER, length)
    return short_read(OBMF_VER, CHANNEL0_MIN_DATA)


def apply_uncommitted_change(
    link: WireInterface, channels: DataChannels, which: DataChannel
) -> None:
    """Write a valid configuration for ``which`` that differs from the one it has, and apply it at
    runtime without committing it.  Only the I2C Controller is supported: it changes the
    arbitration retries by one (the lowest bit, so the value stays one byte wide)."""
    if which is not DataChannel.I2C:
        raise NotImplementedError("only the I2C Controller takes an uncommitted change")
    current = read_i2c_configuration(link, channels.i2c)
    configure_i2c(link, channels.i2c, arbitration_retries=current.arbitration_retries ^ 1)


def expected_interrupt_notify(channels: DataChannels, pin: int) -> bytes:
    """The GPIO Interrupt Notify message for a rising edge on ``pin``, as the Device sends it on
    Interrupt IN: header, command 4 and the pin with its data nibble 0 (GPIO-048).  A Device that
    sends the datagram form (command 5) differs in that one byte."""
    return frame(channels.gpio.number, bytes([GPIO_INTERRUPT_NOTIFY]) + struct.pack("<H", pin))
