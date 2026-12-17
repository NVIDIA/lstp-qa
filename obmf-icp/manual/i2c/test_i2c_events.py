# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: events that a target starts (Host Notify, SMBALERT#).

Test spec: TS-WIRE-I2CC-042, 044.

A Host Notify is a request from the Device (RqResp 0, command 4) that needs a response.
SMBALERT# is not an I2C message at all: the Device wires it to a GPIO input, and the Host learns
of it through a GPIO Interrupt Notify, then finds the alerting target by reading the Alert
Response Address (0x0C).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cSettings
from utils.obmf.configuration import device_requests_within
from utils.obmf.gpio import (
    GPIO_INTERRUPT_NOTIFY,
    GPIO_INTERRUPT_NOTIFY_DATAGRAM,
    InterruptMode,
    find_gpio_channel,
    set_interrupts,
)
from utils.obmf.gpio_commands import notified_pins, notify_requests, pin_level, send_get_values
from utils.obmf.i2c import I2C_HOST_NOTIFY, I2cControllerChannel, answer_host_notify, i2c_read
from utils.obmf.messages import Status
from utils.obmf.notifications import answer_request
from utils.params import IDLE_WINDOW_S, SILENCE_WINDOW_S
from utils.stimulus import I2cFixture, I2cInjector
from utils.usb.usb import UsbCapture, WireInterface

ALERT_RESPONSE_ADDRESS = 0x0C
ALERTING_ADDRESS = 0x1A
HOST_NOTIFY_ADDRESS = 0x2C
HOST_NOTIFY_STATUS = 0xBEEF


# TS-WIRE-I2CC-042  Host Notify arrives on Bulk IN  [Mandatory when present]
# Covers: I2CC-018
# Run: manual
# Needs: usb-host, i2c-injector
@pytest.mark.requires("host_notify")
@pytest.mark.usefixtures("i2c")
def test_host_notify_arrives_on_bulk_in(
    link: WireInterface, i2c_injector: I2cInjector, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).
    #   The i2c-injector is a target at 0x2C that sends a Host Notify with device status 0xBEEF.

    # Steps
    # 1. Make the i2c-injector send the Host Notify.
    i2c_injector.send_host_notify(HOST_NOTIFY_ADDRESS, HOST_NOTIFY_STATUS)

    # 2. Read the request from Bulk IN. Answer it with a response of command 4 and Read Length 0.
    requests = device_requests_within(link, IDLE_WINDOW_S)
    for request in requests:
        answer_host_notify(link, request)
    later_requests = device_requests_within(link, SILENCE_WINDOW_S)

    # Checks
    check.equal("I2CC-018", len(requests), 1, "Host Notify requests on Bulk IN")
    if requests:
        expected = bytes([I2C_HOST_NOTIFY, HOST_NOTIFY_ADDRESS, 0x00, 0x00, 0xEF, 0xBE])
        check.equal("I2CC-018", requests[0].payload[:6], expected, "payload bytes 0 to 5")
    check.equal("I2CC-018", later_requests, [], "requests after the response")


# TS-WIRE-I2CC-044  SMBALERT# raises a GPIO interrupt, the ARA read releases it  [Mandatory when present]  # noqa: E501
# Covers: I2CC-019
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("smbalert")
@pytest.mark.usefixtures("memory")
def test_smbalert_raises_a_gpio_interrupt_and_the_ara_read_releases_it(
    link: WireInterface,
    i2c: I2cControllerChannel,
    i2c_settings: I2cSettings,
    i2c_fixture: I2cFixture,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixtures `i2c`,
    #   `memory`).  The i2c-fixture is connected to the bus and its target at 0x1A can alert.
    #   The GPIO input wired to SMBALERT# (`alert_pin` of the device config) has a level-low
    #   interrupt (mode 1) armed.
    alert_pin = i2c_settings.alert_pin
    i2c_fixture.add_target(ALERTING_ADDRESS, alert=True)
    gpio = find_gpio_channel(link)
    try:
        with usb_capture as capture:
            set_interrupts(link, gpio, [alert_pin], InterruptMode.LEVEL_LOW)

            # Steps
            # 1. Make the fixture's target at 0x1A pull SMBALERT# low and keep it low.
            i2c_fixture.raise_alert(ALERTING_ADDRESS)

            # 2. Read the Interrupt Notify from the GPIO channel.
            link.bulk_in_messages(IDLE_WINDOW_S)
        notifies = notify_requests(capture, link, gpio)
        for notify in notifies:
            if notify.command == GPIO_INTERRUPT_NOTIFY:  # a datagram needs no response
                answer_request(link, notify)

        # 3. Send I2C command 0 to 0x0C with Read Length 1. Read the input.
        alert_response = i2c_read(link, i2c, ALERT_RESPONSE_ADDRESS, 1)
        input_level = pin_level(send_get_values(link, gpio, [alert_pin]))
    finally:
        set_interrupts(link, gpio, [alert_pin], InterruptMode.DISABLED)

    # Checks
    commands = {GPIO_INTERRUPT_NOTIFY, GPIO_INTERRUPT_NOTIFY_DATAGRAM}
    check.true("I2CC-019", bool(notifies), "a GPIO Interrupt Notify (command 4 or 5) arrived")
    check.true("I2CC-019", alert_pin in notified_pins(notifies), "the notify names the alert pin")
    check.true("I2CC-019", all(n.command in commands for n in notifies), "commands of the notifies")
    check.equal("I2CC-019", alert_response.status, Status.SUCCESS, "status of the ARA read")
    check.equal(
        "I2CC-019", alert_response.data, bytes([ALERTING_ADDRESS << 1]), "data of the ARA read"
    )
    check.equal("I2CC-019", input_level, 1, "level of the SMBALERT# input after the read")
