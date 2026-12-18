# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, multi-channel: one channel is stuck, the others must keep answering.

Test spec: TS-WIRE-MLTI-006, 007, 008.
"""

from __future__ import annotations

import struct

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.gpio import (
    GPIO_INTERRUPT_NOTIFY,
    GPIO_INTERRUPT_NOTIFY_DATAGRAM,
    InterruptMode,
    count_interrupt_notifies,
    set_interrupts,
)
from utils.obmf.gpio_commands import answer_notifications_on_interrupt_in
from utils.obmf.i2c_registers import CONTROL_SDA_OVERRIDE_ENABLE
from utils.obmf.messages import frame, read_responses
from utils.obmf.multichannel import (
    VALID_REQUEST_PATTERN,
    DataChannel,
    DataChannels,
    answer_problems,
    send_valid_requests,
)
from utils.params import IDLE_WINDOW_S, ROUND_COUNT, SILENCE_WINDOW_S
from utils.stimulus import PinDriver
from utils.usb.usb import Packet, WireInterface

FLOOD_LIMIT = 1000  # Serial requests before the case gives up filling the buffer
EDGES_IN_THE_RUN = 10
BUS_HELD = CONTROL_SDA_OVERRIDE_ENABLE  # SDA_STATE=0, auto recovery off: I2C control byte 0x20
BUS_STALLED_STATUSES = (0x42, 0x40)  # Bus Busy, or timeout (Table 60)


# TS-WIRE-MLTI-008  Interrupt traffic during bulk traffic  [Mandatory when present]
# Covers: MLTI-004
# Needs: usb-host, pin-driver
# Gate: the Device has an Interrupt IN endpoint and a GPIO input that can raise interrupts.
@pytest.mark.requires("interrupt_in", "gpio_interrupts")
def test_interrupt_traffic_during_bulk_traffic(
    link: WireInterface,
    channels: DataChannels,
    device: DeviceConfig,
    pin_driver: PinDriver,
    check: Checks,
) -> None:
    # Setup
    #   An input pin that can raise interrupts is controlled by the pin driver.
    pin = channels.gpio.interrupt_pins[0]
    datagram = device.sends_datagram_notify
    command = GPIO_INTERRUPT_NOTIFY_DATAGRAM if datagram else GPIO_INTERRUPT_NOTIFY
    expected = frame(channels.gpio.number, struct.pack("<BH", command, pin))
    requested = {channels.number_of(which): which for which in DataChannel}
    bulk_problems: list[str] = []

    # Steps
    # 1. Configure the pin with Set Interrupt Config 3 (Rising Edge).
    set_interrupts(link, channels.gpio, [pin], InterruptMode.RISING_EDGE)

    # 2. Keep all three requests outstanding until Interrupt IN delivers the edge
    #    (USB §6.1 item 4, Core §5.4.1). Only command 4 needs an answer (MSG-029).
    notifications: list[Packet] = []
    for round_number in range(ROUND_COUNT):
        send_valid_requests(link, channels, read_responses=False, channel0=False)
        if round_number % (ROUND_COUNT // EDGES_IN_THE_RUN) == 0:
            pin_driver.pulse(pin)
            if datagram:
                transfers = link.interrupt_in_transfers(IDLE_WINDOW_S)
            else:
                transfers = answer_notifications_on_interrupt_in(link, channels.gpio, IDLE_WINDOW_S)
            check.equal(
                "MLTI-004",
                [packet.data for packet in transfers],
                [expected],
                f"round {round_number + 1}: Interrupt Notify before reading Bulk IN",
            )
            notifications.extend(transfers)

        responses = read_responses(link, count=len(requested))
        received = sorted(response.channel for response in responses)
        if received != sorted(requested):
            bulk_problems.append(
                f"round {round_number + 1}: responses on {received}, expected {sorted(requested)}"
            )
            break  # Never send another request on a channel still awaiting its response.
        for response in responses:
            which = requested[response.channel]
            problems = answer_problems(channels, which, response, VALID_REQUEST_PATTERN)
            bulk_problems.extend(f"round {round_number + 1}: {problem}" for problem in problems)

    # 3. Read Interrupt IN until the silence window ends.
    notifications += link.interrupt_in_transfers(SILENCE_WINDOW_S)

    # Checks
    check.equal(
        "MLTI-004",
        count_interrupt_notifies(notifications, channels.gpio),
        EDGES_IN_THE_RUN,
        "notifications on Interrupt IN",
    )
    check.true(
        "MLTI-004",
        all(
            len(packet.data) <= link.functional().w_max_rd_interrupt_size
            for packet in notifications
        ),
        "each notification fits wMaxRdInterruptSize",
    )
    check.equal("MLTI-004", bulk_problems, [], "bulk requests that failed during the edges")
