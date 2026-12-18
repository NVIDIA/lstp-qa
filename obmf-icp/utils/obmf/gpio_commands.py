# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""GPIO channel requests, status registers and notifications, named as the GPIO test cases name
them (Core §5.4, Tables 17 to 19, Table 67).

``gpio.py`` holds what discovery needs (``find_gpio_channel``, ``get_values``).  This file adds
the commands a GPIO test sends on purpose, including the ones that are meant to be refused, and
returns the whole ``Message`` so that the test can look at the Status.  Run against
the simulator, not yet against a Device.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from enum import IntEnum

from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import Packet, UsbCapture, WireInterface, iter_messages

from .channel0 import ERRATA1_HEADER, read_register, write_register
from .gpio import (
    DATA_SHIFT,
    GET_VALUES,
    INDEX_MASK,
    NOTIFY_COMMANDS,
    SET_INTERRUPT_CONFIG,
    SET_VALUES,
    GpioChannel,
    InterruptMode,
)
from .messages import Message, frame, parse_message, send_request
from .notifications import device_requests, response_to

GET_INTERRUPT_CONFIG = 2  # Table 18, command 2


class GpioStatus(IntEnum):
    """GPIO status codes (Table 17; 0x43 is Errata 1 issue 2)."""

    INDEX_NOT_CONFIGURED = 0x40
    NO_INTERRUPT_ON_PIN = 0x41
    WRONG_DIRECTION = 0x42  # an input written, an output read, or a Disabled pin
    SOME_ENTRIES_FAILED = 0x43


# GPIO_STATUS (CHANNEL_SPECIFIC_STATUS, Table 67)
STATUS_INDEX_ERROR = 1 << 0
STATUS_INTERRUPT_PENDING = 1 << 1
STATUS_OUTPUT_PERSIST_ACTIVE = 1 << 2
# GPIO_CONTROL (CHANNEL_SPECIFIC_CONTROL)
CONTROL_CLEAR_STATUS = 1 << 0


# ---------------------------------------------------------------- requests


def send_command(
    link: WireInterface, gpio: GpioChannel, command: int, entries: Sequence[tuple[int, int]]
) -> Message:
    """Send one GPIO request of ``command`` and return the response.

    Each entry is ``(GPIO_INDEX, data)``: the index goes to bits 11:0 and the data to bits 15:12
    of a 2-byte word (Table 19).  Nothing is checked, so a test can send what it wants refused.
    """
    words = [(index & INDEX_MASK) | data << DATA_SHIFT for index, data in entries]
    payload = bytes([command]) + b"".join(struct.pack("<H", word) for word in words)
    return send_request(link, frame(gpio.number, payload))


def send_get_values(link: WireInterface, gpio: GpioChannel, pins: Sequence[int]) -> Message:
    """Get Values for ``pins``, in that order (a pin may repeat)."""
    return send_command(link, gpio, GET_VALUES, [(pin, 0) for pin in pins])


def send_set_values(
    link: WireInterface, gpio: GpioChannel, entries: Sequence[tuple[int, int]]
) -> Message:
    """Set Values for ``(pin, data)`` entries in one request.  ``data`` may be more than 1."""
    return send_command(link, gpio, SET_VALUES, entries)


def set_values_request_of_size(gpio: GpioChannel, size: int, entry: tuple[int, int]) -> bytes:
    """A Set Values request whose Size is ``size``, starting with ``entry`` (``(pin, data)``).

    A Size that is not 1 + 2 x k cuts the entry short or pads it with zero bytes: the request
    for the cases that send a size which violates the multiple rule.
    """
    index, data = entry
    word = struct.pack("<H", (index & INDEX_MASK) | data << DATA_SHIFT)
    payload = (bytes([SET_VALUES]) + word).ljust(size, b"\x00")[:size]
    return frame(gpio.number, payload)


def send_get_interrupt_config(
    link: WireInterface, gpio: GpioChannel, pins: Sequence[int]
) -> Message:
    """Get Interrupt Config for ``pins``; the mode of each pin is in the data of its entry."""
    return send_command(link, gpio, GET_INTERRUPT_CONFIG, [(pin, 0) for pin in pins])


def send_set_interrupt_config(
    link: WireInterface, gpio: GpioChannel, pin: int, mode: int | InterruptMode
) -> Message:
    """Set Interrupt Config of one pin.  ``mode`` may be a reserved value (6 to 15)."""
    return send_command(link, gpio, SET_INTERRUPT_CONFIG, [(pin, int(mode))])


def entries_of(message: Message) -> list[tuple[int, int]]:
    """``(GPIO_INDEX, data)`` of each entry of a response or notification, in order."""
    words = [word for (word,) in struct.iter_unpack("<H", message.payload[1:])]
    return [(word & INDEX_MASK, word >> DATA_SHIFT) for word in words]


def pin_level(response: Message, position: int = 0) -> int:
    """The level (data bits) of entry ``position`` of a Get Values response."""
    return entries_of(response)[position][1]


def interrupt_mode(response: Message, pin: int) -> int:
    """The mode that a Get Interrupt Config response gives for ``pin``."""
    return dict(entries_of(response))[pin]


# ---------------------------------------------------------------- status registers


def read_gpio_status(link: WireInterface, gpio: GpioChannel) -> int:
    """GPIO_STATUS: CHANNEL_SPECIFIC_STATUS of the GPIO channel."""
    return read_register(link, gpio.base + ERRATA1_HEADER.specific_status, 1)[0]


def read_gpio_control(link: WireInterface, gpio: GpioChannel) -> int:
    """GPIO_CONTROL: CHANNEL_SPECIFIC_CONTROL of the GPIO channel."""
    return read_register(link, gpio.base + ERRATA1_HEADER.specific_control, 1)[0]


def write_gpio_control(link: WireInterface, gpio: GpioChannel, value: int) -> None:
    """Write GPIO_CONTROL as it is."""
    write_register(link, gpio.base + ERRATA1_HEADER.specific_control, bytes([value]))


def clear_gpio_status(link: WireInterface, gpio: GpioChannel) -> None:
    """Write GPIO_CONTROL = CLEAR_STATUS."""
    write_gpio_control(link, gpio, CONTROL_CLEAR_STATUS)


# ---------------------------------------------------------------- notifications


def notify_requests(capture: UsbCapture, link: WireInterface, gpio: GpioChannel) -> list[Message]:
    """The GPIO Interrupt Notify requests (command 4 or 5) of this channel in the capture."""
    return [
        request
        for request in device_requests(capture, link)
        if request.channel == gpio.number and request.command in NOTIFY_COMMANDS
    ]


def notifications_on_interrupt_in(capture: UsbCapture, gpio: GpioChannel) -> list[Message]:
    """The Interrupt Notify requests (command 4 or 5) that arrived on Interrupt IN."""
    messages = [parse_message(transfer.data) for transfer in capture.interrupt_in()]
    return [m for m in messages if m.channel == gpio.number and m.command in NOTIFY_COMMANDS]


def notifications_on_bulk_in(
    capture: UsbCapture, link: WireInterface, gpio: GpioChannel
) -> list[Message]:
    """The Interrupt Notify requests (command 4 or 5) that arrived on Bulk IN."""
    raw = [bulk.data for bulk in iter_messages(capture.bulk_in(), link.max_packet_size)]
    messages = [parse_message(data) for data in raw if data]
    return [
        m
        for m in messages
        if m.rq_resp == 0 and m.channel == gpio.number and m.command in NOTIFY_COMMANDS
    ]


def notified_pins(requests: Sequence[Message]) -> list[int]:
    """GPIO_INDEX of every entry of the notifications, in the order they arrived."""
    return [index for request in requests for index, _ in entries_of(request)]


def answer_new_notifications(
    link: WireInterface, capture: UsbCapture, gpio: GpioChannel, already_answered: int
) -> int:
    """Answer the notifications on Interrupt IN that are not answered yet (see `answer_notify`).

    A Device waits for the answer to a notification before it sends the next one for the channel
    (MSG-029).  Returns how many notifications are answered now.
    """
    notifications = notifications_on_interrupt_in(capture, gpio)
    for request in notifications[already_answered:]:
        answer_notify(link, request)
    return len(notifications)


def answer_notifications_on_interrupt_in(
    link: WireInterface, gpio: GpioChannel, window_s: float
) -> list[Packet]:
    """Read Interrupt IN for ``window_s`` and answer every Interrupt Notify of the channel that
    arrives, as a Host does (the Device sends the next one only after the answer, MSG-029).
    Returns the transfers read."""
    transfers = link.interrupt_in_transfers(window_s)
    for transfer in transfers:
        try:
            message = parse_message(transfer.data)
        except ValueError:
            continue  # a zero-length packet
        if message.channel == gpio.number and message.command in NOTIFY_COMMANDS:
            answer_notify(link, message)
    return transfers


def answer_notify(link: WireInterface, request: Message) -> None:
    """Answer an Interrupt Notify: RqResp 1, Status 0x00, command 4.

    The answer goes on Interrupt OUT when the Device has that endpoint, on Bulk OUT when it has
    not (OBMF-ICP over USB 1.0, 5.3.3: Interrupt OUT is optional).
    """
    has_interrupt_out = bool(link.obmf_interface().endpoints(TransferType.INTERRUPT, Direction.OUT))
    if has_interrupt_out:
        answer_notify_on_interrupt_out(link, request)
    else:
        link.send_message(response_to(request))


def answer_notify_on_interrupt_out(link: WireInterface, request: Message) -> None:
    """Answer an Interrupt Notify on Interrupt OUT: RqResp 1, Status 0x00, command 4."""
    link.send_interrupt_message(response_to(request))
