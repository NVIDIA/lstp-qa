# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: interrupt configuration and Interrupt Notify.

Test spec: TS-WIRE-GPIO-013, 014, 025, 029, 030, 031, 036, 037, 044, 046, 047.

A notification is a request from the Device (RqResp 0).  Command 4 needs a response, command 5
is a datagram.  Which one a channel sends is declared in the device config (`datagram_notify`),
because there is no capability bit for it (OQ-31).

The cases that need equipment are in ``manual/gpio/test_gpio_interrupts.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.gpio import (
    GPIO_INTERRUPT_NOTIFY,
    GPIO_INTERRUPT_NOTIFY_DATAGRAM,
    SET_INTERRUPT_CONFIG,
    GpioChannel,
    InterruptMode,
    set_interrupts,
)
from utils.obmf.gpio_commands import (
    STATUS_INTERRUPT_PENDING,
    GpioStatus,
    answer_notify,
    clear_gpio_status,
    entries_of,
    interrupt_mode,
    notifications_on_bulk_in,
    notifications_on_interrupt_in,
    notified_pins,
    notify_requests,
    read_gpio_status,
    send_get_interrupt_config,
    send_get_values,
    send_set_interrupt_config,
)
from utils.obmf.gpio_pins import PinRoles
from utils.obmf.messages import Status
from utils.obmf.notifications import device_requests
from utils.params import IDLE_WINDOW_S, SILENCE_WINDOW_S
from utils.stimulus import PinDriver
from utils.usb.descriptors import FunctionalDescriptor
from utils.usb.usb import UsbCapture, WireInterface


# TS-WIRE-GPIO-013  Interrupt configuration reads back the mode that was set  [Mandatory when present]  # noqa: E501
# Covers: GPIO-013
# Needs: usb-host
def test_interrupt_configuration_reads_back_the_mode_that_was_set(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Every interrupt is disabled again after the test (fixture `gpio`).

    for mode in InterruptMode:  # 0 to 5
        # Steps
        # 1. For each mode 0 to 5 send Set Interrupt Config for C.
        set_response = send_set_interrupt_config(link, gpio, pins.c, mode)

        # 2. After each, send Get Interrupt Config for [D, C].
        get_response = send_get_interrupt_config(link, gpio, [pins.d, pins.c])

        # Checks
        check.equal("GPIO-013", set_response.status, Status.SUCCESS, f"Set, mode {mode}: Status")
        check.equal(
            "GPIO-013", set_response.payload, bytes([SET_INTERRUPT_CONFIG]), f"Set, mode {mode}"
        )
        pins_in_response = [index for index, _ in entries_of(get_response)]
        check.equal("GPIO-013", pins_in_response, [pins.d, pins.c], f"Get, mode {mode}: entries")
        check.equal("GPIO-013", interrupt_mode(get_response, pins.c), mode, f"Get, mode {mode}")


# TS-WIRE-GPIO-025  Notification entries carry zero data  [Mandatory when present]
# Covers: GPIO-048
# Needs: usb-host, usb-capture, pin-driver
def test_notification_entries_carry_zero_data(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    pin_driver: PinDriver,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Rising-edge interrupts are enabled on C and D.
    set_interrupts(link, gpio, [pins.c, pins.d], InterruptMode.RISING_EDGE)
    pin_driver.set_level(pins.c, 0)
    pin_driver.set_level(pins.d, 0)

    with usb_capture as capture:
        # Steps
        # 1. Raise a rising edge on C and D together, and then on each alone, 2 times in all.
        for _ in range(2):
            for group in ([pins.c, pins.d], [pins.c], [pins.d]):
                pin_driver.toggle(group)  # low to high: the rising edge
                link.bulk_in_messages(IDLE_WINDOW_S)
                pin_driver.toggle(group)  # back to low: no event, rising edges only

    # 2. Capture every notification request the Device sends.
    notifications = notify_requests(capture, link, gpio)

    # Checks
    check.at_least("GPIO-048", len(notifications), 1, "notifications captured")
    for notification in notifications:
        data_bits = [data for _, data in entries_of(notification)]
        check.equal("GPIO-048", data_bits, [0] * len(data_bits), "bits 15:12 of every entry")


# TS-WIRE-GPIO-029  Interrupt commands on a pin without interrupts  [Mandatory when present]
# Covers: GPIO-044
# Needs: usb-host
# Gate: input pin E has no interrupt capability (Option: a pin without interrupt capability).
@pytest.mark.requires("input_without_interrupts")
def test_interrupt_commands_on_a_pin_without_interrupts(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Input pin E has no interrupt capability.

    # Steps
    # 1. Send Set Interrupt Config (mode 3) for E, then Get Interrupt Config for E.
    set_e = send_set_interrupt_config(link, gpio, pins.e, InterruptMode.RISING_EDGE)
    get_e = send_get_interrupt_config(link, gpio, [pins.e])

    # 2. Send Set Interrupt Config (mode 3) for C.
    set_c = send_set_interrupt_config(link, gpio, pins.c, InterruptMode.RISING_EDGE)

    # Checks
    check.equal("GPIO-044", set_e.status, GpioStatus.NO_INTERRUPT_ON_PIN, "Set Interrupt Config, E")
    check.equal("GPIO-044", get_e.status, GpioStatus.NO_INTERRUPT_ON_PIN, "Get Interrupt Config, E")
    check.equal("GPIO-044", set_c.status, Status.SUCCESS, "Set Interrupt Config, C")


# TS-WIRE-GPIO-030  Datagram used for every notification  [Mandatory when present]
# Covers: GPIO-046
# Needs: usb-host, usb-capture, pin-driver
# Gate: the device config sets datagram_notify for the channel (Option: datagram notifications).
@pytest.mark.requires("datagram_notify")
def test_datagram_used_for_every_notification(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    pin_driver: PinDriver,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The device config sets datagram_notify for the channel.

    with usb_capture as capture:
        # Steps
        # 1. Set a rising-edge interrupt on C and D.
        set_interrupts(link, gpio, [pins.c, pins.d], InterruptMode.RISING_EDGE)

        # 2. Raise 10 interrupt events across both pins and capture every notification.
        for event in range(10):
            pin_driver.pulse(pins.c if event % 2 == 0 else pins.d)
            link.bulk_in_messages(IDLE_WINDOW_S)
    commands = [request.command for request in notify_requests(capture, link, gpio)]

    # Checks
    check.at_least("GPIO-046", len(commands), 1, "notifications captured")
    check.equal(
        "GPIO-046", commands, [GPIO_INTERRUPT_NOTIFY_DATAGRAM] * len(commands), "command bytes"
    )


# TS-WIRE-GPIO-031  Notifications over Interrupt IN  [Mandatory when present]
# Covers: GPIO-047
# Needs: usb-host, usb-capture, pin-driver
# Gate: the Device has an Interrupt IN endpoint and more interrupt pins than one transfer names
# (Option: Interrupt endpoints).  Core says a split notification goes over several transfers; USB
# section 6 says one message fits one transfer.
@pytest.mark.requires("more_interrupt_pins_than_one_transfer")
def test_notifications_over_interrupt_in(
    link: WireInterface,
    device: DeviceConfig,
    gpio: GpioChannel,
    pin_driver: PinDriver,
    usb_capture: UsbCapture,
    functional_descriptor: FunctionalDescriptor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The Device has an Interrupt IN endpoint with wMaxRdInterruptSize non-zero, and enough
    #   input pins that one notification exceeds it (gate).
    largest_transfer = functional_descriptor.w_max_rd_interrupt_size
    driven_pins = device.lab_interrupt_pins(gpio.interrupt_pins)  # SMBALERT# is not the lab's
    #   Every driven pin is Low, so that the toggle in step 2 is a rising edge whatever level an
    #   earlier test left.
    for pin in driven_pins:
        pin_driver.set_level(pin, 0)

    with usb_capture as capture:
        # Steps
        # 1. Enable interrupts on enough input pins that one notification exceeds
        #    wMaxRdInterruptSize.
        set_interrupts(link, gpio, driven_pins, InterruptMode.RISING_EDGE)

        # 2. Raise one interrupt event on all of them. Capture Bulk IN and Interrupt IN.
        pin_driver.toggle(driven_pins)
        link.bulk_in_messages(IDLE_WINDOW_S)
    on_interrupt_in = notifications_on_interrupt_in(capture, gpio)
    on_bulk_in = notifications_on_bulk_in(capture, link, gpio)
    pins_named = notified_pins(on_interrupt_in)

    # Checks
    check.at_least("GPIO-047", len(on_interrupt_in), 1, "notifications on Interrupt IN")
    for transfer in capture.interrupt_in():
        check.at_most("GPIO-047", len(transfer.data), largest_transfer, "transfer length")
    check.equal("GPIO-047", len(on_bulk_in), 0, "notifications on Bulk IN")
    check.equal("GPIO-047", sorted(pins_named), sorted(driven_pins), "each pin named exactly once")


# TS-WIRE-GPIO-036  Reserved interrupt modes are refused  [Recommended]
# Covers: GPIO-045
# Needs: usb-host
def test_reserved_interrupt_modes_are_refused(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Input pin C has interrupt mode 3.
    send_set_interrupt_config(link, gpio, pins.c, InterruptMode.RISING_EDGE)

    # Steps
    # 1. Send Set Interrupt Config for C with mode 6, 7, 8 and 15, one request each.
    statuses = [
        send_set_interrupt_config(link, gpio, pins.c, mode).status for mode in (6, 7, 8, 15)
    ]

    # 2. Send Get Interrupt Config for C.
    get_c = send_get_interrupt_config(link, gpio, [pins.c])

    # Checks
    check.equal("GPIO-045", statuses, [Status.INVALID] * 4, "Status of each Set response")
    check.equal(
        "GPIO-045",
        interrupt_mode(get_c, pins.c),
        InterruptMode.RISING_EDGE,
        "mode after the refusals",
    )


# TS-WIRE-GPIO-037  Interrupt-pending status  [Recommended]
# Covers: GPIO-049
# Needs: usb-host, pin-driver
# Table 67 gives no rule for when the bit clears.  The program assumes it is live state and
# CLEAR_STATUS does not touch it; the clearing condition is TBD.
def test_interrupt_pending_status(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A rising-edge interrupt is enabled on C, and C is Low.
    pin_driver.set_level(pins.c, 0)
    set_interrupts(link, gpio, [pins.c], InterruptMode.RISING_EDGE)

    # Steps
    # 1. Raise C from 0 to 1. Before sending any other GPIO request, read GPIO_STATUS.
    pin_driver.set_level(pins.c, 1)
    first_read = read_gpio_status(link, gpio)

    # 2. Write GPIO_CONTROL = 0x01 and read GPIO_STATUS.
    clear_gpio_status(link, gpio)
    second_read = read_gpio_status(link, gpio)

    # Checks
    check.equal("GPIO-049", bool(first_read & STATUS_INTERRUPT_PENDING), True, "bit 1, first read")
    check.equal(
        "GPIO-049", bool(second_read & STATUS_INTERRUPT_PENDING), True, "bit 1, second read"
    )


# TS-WIRE-GPIO-046  Interrupt notify with acknowledgement  [Optional]
# Covers: GPIO-014
# Needs: usb-host, usb-capture, pin-driver
# Gate: the Device has an Interrupt IN endpoint and the device config does not set
# datagram_notify.  Datagram is the primary notification (answer 2026-11-20 for Q31).
# The answer goes on Interrupt OUT, or on Bulk OUT if the Device has no Interrupt OUT endpoint.
@pytest.mark.requires("interrupt_in", "acknowledged_notify")
def test_interrupt_notify_with_acknowledgement(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    pin_driver: PinDriver,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    pin_driver.set_level(pins.c, 0)

    with usb_capture as capture:
        # Steps
        # 1. Set rising-edge interrupt (mode 3) on C.
        set_interrupts(link, gpio, [pins.c], InterruptMode.RISING_EDGE)

        # 2. Drive C through 0, 1, 1, 0, 1 while capturing Interrupt IN. Answer each notify
        #    with a response (RqResp 1, Status 0x00, command 4) on Interrupt OUT, or on Bulk OUT
        #    when the Device has no Interrupt OUT.
        answered = 0
        for level in (0, 1, 1, 0, 1):
            pin_driver.set_level(pins.c, level)
            link.bulk_in_messages(IDLE_WINDOW_S)
            for request in notifications_on_interrupt_in(capture, gpio)[answered:]:
                answer_notify(link, request)
                answered += 1

        # 3. Wait SILENCE_WINDOW. Send Get Values for C.
        link.bulk_in_messages(SILENCE_WINDOW_S)
        get_c = send_get_values(link, gpio, [pins.c])
    requests = notifications_on_interrupt_in(capture, gpio)

    # Checks
    check.equal(
        "GPIO-014", len(requests), 2, "notify requests on Interrupt IN: one per rising edge"
    )
    for request in requests:
        check.equal("GPIO-014", request.rq_resp, 0, "RqResp of a notify")
        check.equal("GPIO-014", request.command, GPIO_INTERRUPT_NOTIFY, "command of a notify")
        check.equal("GPIO-014", [index for index, _ in entries_of(request)], [pins.c], "entry")
    check.equal("GPIO-014", get_c.status, Status.SUCCESS, "Get Values after the silence")


# TS-WIRE-GPIO-047  Interrupt notify datagram  [Optional]
# Covers: GPIO-015
# Needs: usb-host, usb-capture, pin-driver
# Gate: the device config sets datagram_notify for the channel (Option: datagram notifications).
# No capability bit exists (OQ-31), so the device config file declares it.
@pytest.mark.requires("datagram_notify")
def test_interrupt_notify_datagram(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    pin_driver: PinDriver,
    usb_capture: UsbCapture,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The device config sets datagram_notify for the channel.
    pin_driver.set_level(pins.c, 0)

    with usb_capture as capture:
        # Steps
        # 1. Set both-edge interrupt (mode 5) on C.
        set_interrupts(link, gpio, [pins.c], InterruptMode.BOTH_EDGES)

        # 2. Drive C through 1 and 0 while capturing Bulk IN. Send no response.
        pin_driver.set_level(pins.c, 1)
        pin_driver.set_level(pins.c, 0)

        # 3. Wait SILENCE_WINDOW. Send Get Values for C.
        link.bulk_in_messages(SILENCE_WINDOW_S)
        get_c = send_get_values(link, gpio, [pins.c])
    from_device = [r for r in device_requests(capture, link) if r.channel == gpio.number]
    notifications = notify_requests(capture, link, gpio)

    # Checks
    check.equal("GPIO-015", len(notifications), 2, "notification requests")
    check.equal(
        "GPIO-015",
        [request.command for request in notifications],
        [GPIO_INTERRUPT_NOTIFY_DATAGRAM] * 2,
        "command of each",
    )
    check.equal("GPIO-015", [request.rq_resp for request in notifications], [0, 0], "RqResp")
    check.equal(
        "GPIO-015", notified_pins(notifications), [pins.c, pins.c], "the entry of each notification"
    )
    check.equal("GPIO-015", len(from_device), 2, "requests of the Device on the channel in all")
    check.equal("GPIO-015", get_c.status, Status.SUCCESS, "Get Values after the silence")
