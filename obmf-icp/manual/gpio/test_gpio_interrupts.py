# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, GPIO channel: interrupt configuration and Interrupt Notify.

Test spec: TS-WIRE-GPIO-013, 014, 025, 029, 030, 031, 036, 037, 044, 046, 047.

A notification is a request from the Device (RqResp 0).  Command 4 needs a response, command 5
is a datagram.  Which one a channel sends is declared in the device config (`datagram_notify`),
because there is no capability bit for it (OQ-31).

Only the cases that need equipment are here.
The others are in ``wire/gpio/test_gpio_interrupts.py``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.channel0 import write_default_configuration
from utils.obmf.gpio import (
    GPIO_INTERRUPT_NOTIFY,
    GpioChannel,
    InterruptMode,
    find_gpio_channel,
    get_values_request,
    set_interrupts,
)
from utils.obmf.gpio_commands import notified_pins, notify_requests
from utils.obmf.gpio_config import GPIO_INPUT_DEBOUNCE_TIME, GpioConfiguration
from utils.obmf.gpio_pins import PinRoles, pin_roles
from utils.obmf.messages import RESPONSE_WAIT_S, Message, Status, parse_message, short_read
from utils.obmf.notifications import answer_request
from utils.obmf.serial import accepted_character_count, find_serial_channel, transmit_request
from utils.params import IDLE_WINDOW_S
from utils.stimulus import PinDriver, UartPeer
from utils.usb.capture import LinkCapture
from utils.usb.usb import Speed, SpeedControl, UsbCapture, WireInterface

CHANNEL_0_READ_LENGTH = 64


def request_in_order(
    link: WireInterface,
    requests: list[bytes],
    raise_edge_after: int | None,
    raise_edge: Callable[[], None],
) -> list[Message]:
    """Send ``requests`` one after the other without waiting, and read one response each.

    ``raise_edge`` is called after ``raise_edge_after`` requests have been sent (0 is before the
    first one); ``None`` means never.  The Interrupt Notify that the edge causes can arrive among
    the responses: it is not one of them, and the capture on the link has recorded it.
    """
    for sent, request in enumerate(requests):
        if sent == raise_edge_after:
            raise_edge()
        link.send_message(request)
    if raise_edge_after == len(requests):
        raise_edge()
    responses = []
    while len(responses) < len(requests):
        message = parse_message(link.read_message(RESPONSE_WAIT_S).data)
        if message.rq_resp == 1:
            responses.append(message)
    return responses


# TS-WIRE-GPIO-014  Interrupt during commands on other channels  [Mandatory when present]
# Covers: GPIO-016
# Run: manual
# Needs: usb-host, pin-driver, uart-peer, usb-speed
# Each channel allows one outstanding request, so the case uses three channels.  It opens the
# Device itself at each speed, so it does not use the `link` fixture.  That also means
# the pin driver cannot be the board's wires, which are requests on the same link: it is the
# lab's pin driver (fixture `lab_pin_driver`).
def test_interrupt_during_commands_on_other_channels(
    speed_control: SpeedControl,
    claimed_speeds: list[Speed],
    device: DeviceConfig,
    lab_pin_driver: PinDriver,
    uart_peer: UartPeer,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration, and so is a Serial channel with a
    #   UART peer on its pins (fixture `uart_peer`).  The pin driver sets C and D.
    runs = {  # name -> requests sent before D rises (None: D does not rise)
        "no edge": None,
        "edge before the first request": 0,
        "edge between the first and the second request": 1,
    }

    # Steps
    # 3. Do all runs at full speed and at high speed.
    speeds_run = []
    for speed in (Speed.FULL, Speed.HIGH):
        if speed not in claimed_speeds:
            continue
        speeds_run.append(speed)
        with speed_control.connect_at(speed) as link:
            write_default_configuration(link)
            try:
                gpio = find_gpio_channel(link)
                serial = find_serial_channel(link)
            except LookupError:
                pytest.skip("the Device lists no GPIO channel or no Serial channel")
            pins = pin_roles(link, gpio, device)
            baseline_channel_0_data: bytes | None = None

            for name, edge_after in runs.items():
                where = f"{speed.value} speed, {name}"
                lab_pin_driver.set_level(pins.d, 0)
                set_interrupts(link, gpio, [pins.d], InterruptMode.RISING_EDGE)
                uart_peer.clear()

                # 1. Send a 64-byte Channel 0 read, a Serial transmit of 4 bytes and a GPIO Get
                #    Values for C. Record the responses.
                requests = [
                    short_read(0, CHANNEL_0_READ_LENGTH),
                    transmit_request(serial, b"ABCD"),
                    get_values_request(gpio, [pins.c]),
                ]

                # 2. Enable a rising-edge interrupt on D (above). Repeat the three requests with
                #    D rising before the first request, and between the first and the second.
                with LinkCapture(link) as capture:
                    responses = request_in_order(
                        link, requests, edge_after, lambda: lab_pin_driver.set_level(pins.d, 1)
                    )
                    link.bulk_in_messages(IDLE_WINDOW_S)
                notifications = notify_requests(capture, link, gpio)
                for notification in notifications:  # the next run must start with none outstanding
                    if notification.command == GPIO_INTERRUPT_NOTIFY:
                        answer_request(link, notification)
                channel_0_data = responses[0].data
                if baseline_channel_0_data is None:
                    baseline_channel_0_data = channel_0_data  # the first run is the reference

                # Checks
                channels_in_order = [response.channel for response in responses]
                check.equal("GPIO-016", channels_in_order, [0, serial.number, gpio.number], where)
                check.equal(
                    "GPIO-016",
                    [response.status for response in responses],
                    [Status.SUCCESS] * 3,
                    f"Status of the three responses, {where}",
                )
                check.equal(
                    "GPIO-016", channel_0_data, baseline_channel_0_data, f"Channel 0 data, {where}"
                )
                check.equal(
                    "GPIO-016", accepted_character_count(responses[1]), 4, f"count, {where}"
                )
                check.equal("GPIO-016", uart_peer.received(), b"ABCD", f"UART line, {where}")
                expected_pins = [] if edge_after is None else [pins.d]
                check.equal(
                    "GPIO-016", notified_pins(notifications), expected_pins, f"notified, {where}"
                )

    # A Device that claims neither speed would otherwise pass with no check made.
    check.true("GPIO-016", bool(speeds_run), "the Device claims full speed or high speed")


# TS-WIRE-GPIO-044  Input debounce  [Optional]
# Covers: GPIO-011
# Run: manual
# Needs: usb-host, usb-capture, pin-driver
# The pulse widths stay away from the debounce time because the specification does not say
# whether a pulse of exactly that width passes.  The lab's pin driver can make
# pulses of 10 microseconds and longer; a request on the link cannot, so the case needs it.
@pytest.mark.requires("pulse_generator")
def test_input_debounce(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    lab_pin_driver: PinDriver,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    debounce_us = 100
    pulses_us = {10: 0, 50: 0, 200: 1, 5000: 1}  # width -> notifications expected

    with usb_capture as capture:
        # Steps
        # 1. Write GPIO_INPUT_DEBOUNCE_TIME = 100 (microseconds) for C, apply, and set a
        #    rising-edge interrupt (mode 3) on C.
        configuration.set(pins.c, GPIO_INPUT_DEBOUNCE_TIME, debounce_us)
        configuration.apply()
        set_interrupts(link, gpio, [pins.c], InterruptMode.RISING_EDGE)

        # 2. Inject high pulses of 10, 50, 200 and 5000 microseconds on C, one at a time, and
        #    count the Interrupt Notify requests after each.
        notified: dict[int, list[int]] = {}
        for width_us in pulses_us:
            before = len(notify_requests(capture, link, gpio))
            lab_pin_driver.pulse_high(pins.c, width_us)
            link.bulk_in_messages(IDLE_WINDOW_S)
            new = notify_requests(capture, link, gpio)[before:]
            # A Device may hold the next notification until this one is answered.
            for notification in new:
                if notification.command == GPIO_INTERRUPT_NOTIFY:  # command 5 needs no answer
                    answer_request(link, notification)
            notified[width_us] = notified_pins(new)

    # Checks
    for width_us, expected_count in pulses_us.items():
        expected_pins = [pins.c] * expected_count
        check.equal(
            "GPIO-011", notified[width_us], expected_pins, f"notifications for {width_us} us"
        )
