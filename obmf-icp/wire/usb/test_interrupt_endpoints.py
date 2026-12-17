# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: what the Device sends on Interrupt IN.

Test spec: TS-WIRE-USB-011, 012, 013.

All three need a Device with an Interrupt IN endpoint, and the last two need to make the Device
raise a GPIO interrupt. The spec lists no tool that drives the Device's input pins; the tests use
the fixture `pin_driver` for it (README, review point 8).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import read_channel_list, write_default_configuration
from utils.device_config import DeviceConfig
from utils.obmf.gpio import (
    InterruptMode,
    count_interrupt_notifies,
    enable_channel,
    find_gpio_channel,
    set_interrupts,
)
from utils.obmf.gpio_commands import answer_new_notifications
from utils.obmf.messages import parse_message
from utils.obmf.notifications import is_producer_initiated, raise_every_notification
from utils.params import IDLE_WINDOW_S
from utils.stimulus import PinDriver
from utils.usb.usb import UsbCapture, WireInterface

TOGGLES = 10
ANSWER_ROUNDS = 3  # USB-017 needs two messages; one round more in case one arrives late


# TS-WIRE-USB-011  Interrupt IN carries notifications only  [Mandatory when present]
# Covers: USB-035, 036
# Needs: usb-host, usb-capture, pin driver
# Gate: the Device has an Interrupt IN endpoint.
@pytest.mark.requires("interrupt_in")
def test_interrupt_in_carries_notifications_only(
    link: WireInterface, usb_capture: UsbCapture, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   The Device has an Interrupt IN endpoint (gate `interrupt_in`).

    # Steps
    # 1. Capture Interrupt IN during enumeration, discovery, configuration writes and a reset
    #    of the Device.
    with usb_capture as capture:
        link.reset_port()  # enumeration
        channels = read_channel_list(link)  # discovery
        write_default_configuration(link)  # configuration writes
        link.reset_port()  # reset of the Device
    during_setup = capture.interrupt_in()

    # 2. Raise every notification the Device supports, for example GPIO Interrupt Notify.
    #    Capture Interrupt IN.
    gpio = find_gpio_channel(link)
    with usb_capture as capture:
        raise_every_notification(link, gpio, pin_driver)
    during_notifications = capture.interrupt_in()

    # Checks
    # Without a notification the loop below checks nothing about step 2 (USB-036).
    check.at_least(
        "USB-036", len(during_notifications), 1, "messages seen on Interrupt IN in step 2"
    )
    channel_types = {channel.number: channel.type for channel in channels}
    for transfer in during_setup + during_notifications:
        message = parse_message(transfer.data)
        where = f"Interrupt IN message {transfer.data[:4].hex()}"
        check.true("USB-035", message.channel != 0, f"{where} is not on Channel 0")
        check.equal("USB-036", message.rq_resp, 0, f"{where}: RqResp")
        check.true("USB-036", message.channel in channel_types, f"{where}: channel is listed")
        check.true(
            "USB-036",
            message.channel in channel_types
            and is_producer_initiated(channel_types[message.channel], message.command),
            f"{where}: command is Producer-initiated",
        )


# TS-WIRE-USB-012  Interrupt message fits one transfer  [Mandatory when present]
# Covers: USB-017
# Needs: usb-host, usb-capture, pin driver
# Gate: the Device has an Interrupt IN endpoint and a GPIO channel with more interrupt pins than
#       one transfer can name.
@pytest.mark.requires("more_interrupt_pins_than_one_transfer")
def test_interrupt_message_fits_one_transfer(
    link: WireInterface,
    device: DeviceConfig,
    usb_capture: UsbCapture,
    pin_driver: PinDriver,
    check: Checks,
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   A GPIO channel with more interrupt pins than one transfer can name.
    limit = link.functional().w_max_rd_interrupt_size
    gpio = find_gpio_channel(link)
    pins_per_transfer = (limit - 5) // 2

    # Steps
    # 1. Enable interrupts on more pins than (wMaxRdInterruptSize - 5) / 2.
    pins = device.lab_interrupt_pins(gpio.interrupt_pins)[: pins_per_transfer + 1]
    enable_channel(link, gpio)
    set_interrupts(link, gpio, pins, InterruptMode.BOTH_EDGES)

    # 2. Toggle all the inputs at once. Capture Interrupt IN.
    #    A Device that acknowledges its notifications sends the next message only after the host
    #    answered the last (see test 013), so the answer is sent after each wait, a few rounds
    #    at most: two messages are needed.
    with usb_capture as capture:
        pin_driver.toggle(pins)
        if not device.sends_datagram_notify:
            answered = 0
            for _ in range(ANSWER_ROUNDS):
                link.bulk_in_messages(IDLE_WINDOW_S)  # time for a notification to arrive
                answered = answer_new_notifications(link, capture, gpio, answered)
    transfers = capture.interrupt_in()

    # Checks
    for transfer in transfers:
        size = parse_message(transfer.data).size
        check.at_most("USB-017", len(transfer.data), limit, "length of an Interrupt IN message")
        check.equal("USB-017", size + 4, len(transfer.data), "header Size + 4 = transfer length")
    check.at_least("USB-017", len(transfers), 2, "the pins are reported in more than one message")


# TS-WIRE-USB-013  GPIO notifications use Interrupt IN  [Mandatory when present]
# Covers: USB-037
# Needs: usb-host, usb-capture, pin driver
# Gate: the Device has an Interrupt IN endpoint and a GPIO channel with an input that can raise
#       interrupts.
@pytest.mark.requires("gpio_interrupts")
def test_gpio_notifications_use_interrupt_in(
    link: WireInterface,
    device: DeviceConfig,
    usb_capture: UsbCapture,
    pin_driver: PinDriver,
    check: Checks,
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   A GPIO channel with an input that can raise interrupts.
    gpio = find_gpio_channel(link)
    lab_pins = device.lab_interrupt_pins(gpio.interrupt_pins)  # SMBALERT# is not the lab's
    if not lab_pins:
        pytest.skip("every input that can raise an interrupt is the SMBALERT# pin")
    pin = lab_pins[0]

    # Steps
    # 1. Enable the GPIO channel. Set a rising-edge interrupt on one input.
    enable_channel(link, gpio)
    set_interrupts(link, gpio, [pin], InterruptMode.RISING_EDGE)

    # 2. Toggle the input 10 times. Capture Interrupt IN and Bulk IN.
    #    A Device that acknowledges its notifications sends the next one only after the host
    #    answered the last, so the answer goes on Interrupt OUT (Bulk OUT without one) after each
    #    pulse.
    with usb_capture as capture:
        answered = 0
        for _ in range(TOGGLES):
            pin_driver.pulse(pin)
            if not device.sends_datagram_notify:
                link.bulk_in_messages(IDLE_WINDOW_S)  # time for the notification to arrive
                answered = answer_new_notifications(link, capture, gpio, answered)
    on_interrupt_in = count_interrupt_notifies(capture.interrupt_in(), gpio)
    on_bulk_in = count_interrupt_notifies(capture.bulk_in(), gpio)

    # Checks
    check.equal("USB-037", on_interrupt_in, TOGGLES, "GPIO Interrupt Notify on Interrupt IN")
    check.equal("USB-037", on_bulk_in, 0, "GPIO Interrupt Notify on Bulk IN")
