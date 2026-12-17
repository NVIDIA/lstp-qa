# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Messages that the Device starts itself (Producer-initiated)."""

from __future__ import annotations

from utils.stimulus import PinDriver
from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import UsbCapture, WireInterface, iter_messages

from .channel0 import ChannelType
from .errors import ObmfUnavailable
from .i2c import I2C_HOST_NOTIFY
from .gpio import NOTIFY_COMMANDS, GpioChannel, InterruptMode, set_interrupts
from .messages import HEADER, RESPONSE_BIT, Message, Status, parse_message

# Channel types whose Producer sends requests of any command: received characters, a write that
# a bus controller made to the Device, an MMIO access the Device started (Core §5.3, §5.5, §5.7).
_PRODUCER_MAY_SEND_ANY = (ChannelType.MMIO, ChannelType.SERIAL, ChannelType.I2C_TARGET)


def raise_every_notification(link: WireInterface, gpio: GpioChannel, pin_driver: PinDriver) -> None:
    """Make the Device send every notification it supports, for example GPIO Interrupt Notify.

    Only GPIO interrupts so far: every input that can raise one is armed for both edges and
    then inverted.  Other notification sources need a stimulus the pin driver cannot give.
    """
    set_interrupts(link, gpio, gpio.interrupt_pins, InterruptMode.BOTH_EDGES)
    pin_driver.toggle(gpio.interrupt_pins)


def is_producer_initiated(channel_type: int, command: int) -> bool:
    """True when the channel table marks the command as sent by the Producer."""
    if channel_type == ChannelType.GPIO:
        return command in NOTIFY_COMMANDS
    if channel_type == ChannelType.I2C_CONTROLLER:
        return command & 0x7F == I2C_HOST_NOTIFY
    return channel_type in _PRODUCER_MAY_SEND_ANY


def device_requests(capture: UsbCapture, link: WireInterface) -> list[Message]:
    """Every message with RqResp 0 that the Device sent, on Bulk IN and Interrupt IN.

    The link tells how long a Bulk IN packet is, so that packets group into messages.
    """
    raw_messages = [
        bulk.data for bulk in iter_messages(capture.bulk_in(), link.max_packet_size)
    ] + [transfer.data for transfer in capture.interrupt_in()]
    messages = []
    for raw in raw_messages:
        try:
            message = parse_message(raw)
        except ValueError:  # a zero-length packet
            continue
        if message.rq_resp == 0:
            messages.append(message)
    return messages


def start_two_acknowledged_requests(
    link: WireInterface, gpio: GpioChannel, pin_driver: PinDriver
) -> None:
    """Make the Device start two requests on one channel that each need a response.

    Two GPIO Interrupt Notify messages from one input that raises an interrupt on both edges:
    the input is inverted twice and the Device is not answered. Skips the test when no input
    can raise an interrupt.
    """
    if not gpio.interrupt_pins:
        raise ObmfUnavailable("no GPIO input can raise an interrupt")
    pin = gpio.interrupt_pins[0]
    set_interrupts(link, gpio, [pin], InterruptMode.BOTH_EDGES)
    pin_driver.toggle([pin])
    pin_driver.toggle([pin])


def response_to(request: Message) -> bytes:
    """The response that a Device request needs (for a GPIO notify, the acknowledgement).

    The response keeps the channel and carries the command byte of the request, like the
    responses to GPIO requests do (Table 19).
    """
    payload = bytes([request.command])
    return HEADER.pack(request.channel, RESPONSE_BIT | Status.SUCCESS, len(payload)) + payload


def answer_request(link: WireInterface, request: Message) -> None:
    """Send the response to a Device request on Bulk OUT, whatever endpoints the Device has.

    A test that answers a notification as a Host does uses ``answer_device_request``.
    """
    link.send_message(response_to(request))


def answer_device_request(link: WireInterface, request: Message) -> None:
    """Answer a Device request (a notification) the way a Host does: on Interrupt OUT when the
    Device has that endpoint, on Bulk OUT when it has not (OBMF-ICP over USB 1.0, 5.3.3:
    Interrupt OUT is optional)."""
    has_interrupt_out = bool(link.obmf_interface().endpoints(TransferType.INTERRUPT, Direction.OUT))
    if has_interrupt_out:
        link.send_interrupt_message(response_to(request))
    else:
        answer_request(link, request)
