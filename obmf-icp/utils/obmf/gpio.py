# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""GPIO channel, OBMF-ICP 1.0.0 §5.4."""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

from utils.usb.usb import Packet, WireInterface

from .channel0 import ChannelType, ERRATA1_HEADER, enable_channel, read_channel_list, read_register
from .errors import ObmfError
from .messages import Message, Status, frame, parse_message, send_request

# GPIO channel commands (Table 18)
GET_VALUES = 0
SET_VALUES = 1
SET_INTERRUPT_CONFIG = 3
GPIO_INTERRUPT_NOTIFY = 4  # command, sent by the Device (Producer)
GPIO_INTERRUPT_NOTIFY_DATAGRAM = 5  # the same, no acknowledgement
NOTIFY_COMMANDS = (GPIO_INTERRUPT_NOTIFY, GPIO_INTERRUPT_NOTIFY_DATAGRAM)

# Configuration entry (Table 77): 50 bytes after the 2-byte GPIO_COUNT (Table 76)
ENTRY_SIZE = 50
ENTRY_DIRECTION = 0x22
DIRECTION_OUTPUT = 0x00
DIRECTION_INPUT = 0x01
DIRECTION_DISABLED = 0x02  # Errata 1: a pin that is neither an input nor an output
INDEX_MASK = 0x0FFF  # GPIO_INDEX is bits 11:0 of the 2-byte value; data is bits 15:12
DATA_SHIFT = 12


class InterruptMode(IntEnum):
    """Set Interrupt Config values (Core §5.4.1, Table 18)."""

    DISABLED = 0
    LEVEL_LOW = 1
    LEVEL_HIGH = 2
    RISING_EDGE = 3
    FALLING_EDGE = 4
    BOTH_EDGES = 5


@dataclass(frozen=True)
class GpioChannel:
    number: int
    pin_count: int
    interrupt_pins: tuple[int, ...]  # pins that can raise an interrupt
    base: int  # offset of the channel's configuration space in Channel 0
    input_pins: tuple[int, ...]  # every pin the configuration makes an input
    max_request: int  # MAX_REQUEST_PAYLOAD_SIZE
    max_response: int  # MAX_RESPONSE_PAYLOAD_SIZE


def _request(link: WireInterface, number: int, command: int, words: Sequence[int]):
    payload = bytes([command]) + b"".join(struct.pack("<H", word) for word in words)
    return send_request(link, frame(number, payload))


@dataclass(frozen=True)
class PinConfiguration:
    """The GPIO_INDEX of the pins in the GPIO configuration data, by direction."""

    listed: list[int]  # every entry, whatever its direction (a Disabled pin is listed too)
    inputs: list[int]
    outputs: list[int]  # direction Output only: not a Disabled pin


def _read_pin_configuration(link: WireInterface, base: int) -> PinConfiguration:
    data = base + ERRATA1_HEADER.configuration_data
    count = struct.unpack("<H", read_register(link, data, 2))[0]
    entries = read_register(link, data + 2, count * ENTRY_SIZE)
    configuration = PinConfiguration([], [], [])
    for position in range(count):
        entry = entries[position * ENTRY_SIZE : (position + 1) * ENTRY_SIZE]
        index = struct.unpack_from("<H", entry)[0] & INDEX_MASK
        configuration.listed.append(index)
        if entry[ENTRY_DIRECTION] == DIRECTION_INPUT:
            configuration.inputs.append(index)
        elif entry[ENTRY_DIRECTION] == DIRECTION_OUTPUT:
            configuration.outputs.append(index)
    return configuration


def _configured_pins(link: WireInterface, base: int) -> tuple[list[int], list[int]]:
    """GPIO_INDEX of every configured pin, and of those that are inputs."""
    configuration = _read_pin_configuration(link, base)
    return configuration.listed, configuration.inputs


def configured_pins(link: WireInterface, gpio: GpioChannel) -> tuple[list[int], list[int]]:
    """GPIO_INDEX of every pin the GPIO configuration lists, and of those that are inputs."""
    return _configured_pins(link, gpio.base)


def configured_output_pins(link: WireInterface, gpio: GpioChannel) -> list[int]:
    """GPIO_INDEX of every pin the configuration makes an output.

    Not "every pin that is not an input": a Disabled pin (Errata 1) is neither, and a request
    that drives it gets an error from the Device.
    """
    return _read_pin_configuration(link, gpio.base).outputs


def find_gpio_channel(link: WireInterface, number: int | None = None) -> GpioChannel:
    """The GPIO channel in the channel list.  Raises ``LookupError`` when there is none.

    ``number`` picks the channel with that number; without it the first GPIO channel is taken.
    The channel is enabled.  Each input is probed with Get Values (a refused pin is left out of
    ``input_pins``) and with Set Interrupt Config: a pin that is refused cannot raise interrupts
    (status 0x41).  The probe leaves every interrupt disabled, also when it stops half way.
    """
    info = next(
        (
            c
            for c in read_channel_list(link)
            if c.type == ChannelType.GPIO and number in (None, c.number)
        ),
        None,
    )
    if info is None:
        raise LookupError(
            "the channel list has no GPIO channel"
            if number is None
            else f"the channel list has no GPIO channel {number}"
        )
    enable_channel(link, info)
    pins, configured_inputs = _configured_pins(link, info.base)
    # An input that Get Values refuses is in use by another channel (a pad of a GPIO-serial
    # channel, for example), so the tests must not ask for it.
    inputs = [
        pin
        for pin in configured_inputs
        if _request(link, info.number, GET_VALUES, [pin]).status == Status.SUCCESS
    ]
    header = ERRATA1_HEADER
    sizes = read_register(link, info.base + header.max_request_payload_size, 2) + read_register(
        link, info.base + header.max_response_payload_size, 2
    )
    max_request, max_response = struct.unpack("<HH", sizes)
    capable = _probe_interrupt_capable_pins(link, info.number, inputs)
    gpio = GpioChannel(
        number=info.number,
        pin_count=len(pins),
        interrupt_pins=capable,
        base=info.base,
        input_pins=tuple(inputs),
        max_request=max_request,
        max_response=max_response,
    )
    if capable:
        set_interrupts(link, gpio, capable, InterruptMode.DISABLED)
    return gpio


def _probe_interrupt_capable_pins(
    link: WireInterface, number: int, inputs: Sequence[int]
) -> tuple[int, ...]:
    """The inputs that accept Set Interrupt Config (both edges); every interrupt is disabled again.

    A pin is enabled by the probe the moment the Device answers with success.  If a later probe
    fails the test (no answer, for example), the pins enabled so far are disabled before the
    failure goes on, so no pin notifies during a later test.  A pin that cannot be disabled is
    not allowed to stop the others from being disabled.
    """
    capable: list[int] = []
    try:
        for pin in inputs:
            mode_word = pin | InterruptMode.BOTH_EDGES << DATA_SHIFT
            if _request(link, number, SET_INTERRUPT_CONFIG, [mode_word]).status == Status.SUCCESS:
                capable.append(pin)
    except BaseException:
        for pin in capable:
            disable_word = pin | InterruptMode.DISABLED << DATA_SHIFT
            try:
                _request(link, number, SET_INTERRUPT_CONFIG, [disable_word])
            except ObmfError:
                continue  # the failure being raised is the one to report
        raise
    return tuple(capable)


def set_interrupts(
    link: WireInterface, gpio: GpioChannel, pins: Sequence[int], mode: InterruptMode
) -> None:
    """Set Interrupt Config on each pin, in as few requests as MAX_REQUEST_PAYLOAD_SIZE allows."""
    per_request = max(1, (gpio.max_request - 1) // 2)
    for start in range(0, len(pins), per_request):
        words = [pin | mode << 12 for pin in pins[start : start + per_request]]
        response = _request(link, gpio.number, SET_INTERRUPT_CONFIG, words)
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"Set Interrupt Config {mode.name} on pins {pins[start:][:per_request]}: "
                f"Status {response.status:#04x}"
            )


def count_interrupt_notifies(transfers: Sequence[Packet], gpio: GpioChannel) -> int:
    """Number of GPIO Interrupt Notify messages of this channel among the transfers."""
    count = 0
    for transfer in transfers:
        try:
            message = parse_message(transfer.data)
        except ValueError:
            continue  # a zero-length packet, or the middle of a longer message
        if (
            message.channel == gpio.number
            and message.rq_resp == 0  # a request of the Device; a response is not a notification
            and message.payload
            and message.command in NOTIFY_COMMANDS
        ):
            count += 1
    return count


def get_values_request(gpio: GpioChannel, pins: Sequence[int]) -> bytes:
    """A Get Values request that names ``pins`` (Table 18, command 0)."""
    entries = b"".join(struct.pack("<H", pin) for pin in pins)  # data nibble 0: reserved
    return frame(gpio.number, bytes([GET_VALUES]) + entries)


def get_values(link: WireInterface, gpio: GpioChannel, pins: Sequence[int]) -> Message:
    """Send Get Values for ``pins`` and return the response."""
    return send_request(link, get_values_request(gpio, pins))


def set_values(link: WireInterface, gpio: GpioChannel, pin: int, level: int) -> Message:
    """Send Set Values that drives the output ``pin`` to ``level`` (command 1)."""
    word = pin | level << DATA_SHIFT
    return send_request(link, frame(gpio.number, bytes([SET_VALUES]) + struct.pack("<H", word)))


def first_output_pin(link: WireInterface, gpio: GpioChannel) -> int:
    """GPIO_INDEX of an output pin the channel configures. Raises ``LookupError`` if none."""
    outputs = configured_output_pins(link, gpio)
    if not outputs:
        raise LookupError("the GPIO channel configures no output pin")
    return outputs[0]


def response_pin_indexes(response: Message) -> list[int]:
    """GPIO_INDEX of each entry of a Get Values response, in order."""
    entries = response.payload[1:]  # the first byte is the command
    return [word & INDEX_MASK for (word,) in struct.iter_unpack("<H", entries)]
