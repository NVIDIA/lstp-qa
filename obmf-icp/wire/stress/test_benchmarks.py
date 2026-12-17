# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, stress: latency, bandwidth and notification benchmarks.

Test spec: TS-WIRE-STRS-006, 007, 010, 011.  The latency benchmark at each speed
(TS-WIRE-STRS-005) is ``manual/usb/test_latency_by_speed.py``: it needs the port that limits the
link speed.

**The limits are placeholders.**  OBMF-ICP 1.0.0 gives no latency or bandwidth figure, so the
numbers below come from the program's requirement rows (Program origin, open question OQ-17) and
are meant to catch a Device that is far off, not to certify one.  Every test records what it
measured with ``record_property``, so a run builds the table the program needs to replace them.
The rates are limited by the USB round trip and the host, not only by the Device; the same bench
and host are used for every run that is compared.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.gpio import (
    GPIO_INTERRUPT_NOTIFY,
    InterruptMode,
    count_interrupt_notifies,
    set_interrupts,
)
from utils.obmf.gpio_commands import answer_notifications_on_interrupt_in
from utils.obmf.multichannel import (
    DataChannel,
    DataChannels,
    largest_channel0_read,
    largest_request,
    expected_interrupt_notify,
    typical_request,
)
from utils.obmf.traffic import percentile, round_trip_times, throughput
from utils.params import (
    EDGE_COUNT,
    EDGE_RATE_HZ,
    MEASUREMENT_TIME_S,
    SAMPLE_COUNT,
    SILENCE_WINDOW_S,
)
from utils.stimulus import PinDriver
from utils.usb.usb import Packet, WireInterface

CHANNEL_LATENCY_P95_S = 0.150  # STRS-011
MIN_REQUESTS_PER_SECOND = 20
MIN_PAYLOAD_BYTES_PER_SECOND = 1024
ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")


# TS-WIRE-STRS-006  Bandwidth benchmark  [Mandatory]
# Covers: STRS-006
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_bandwidth_benchmark(
    link: WireInterface, channels: DataChannels, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.
    requests = {which.value: largest_request(channels, which) for which in DataChannel}
    requests["channel 0"] = largest_channel0_read(link)

    # Steps
    # 1. For each of GPIO, I2C Controller, Serial and a large Channel 0 Short Read in turn, send
    #    maximum-size requests one after another for MEASUREMENT_TIME and count the requests and
    #    the payload bytes. For Serial count only characters the Device accepted.
    rates = {
        name: throughput(
            link, [request], serial_channel=channels.serial.number, seconds=MEASUREMENT_TIME_S
        )
        for name, request in requests.items()
    }
    for name, rate in rates.items():
        record_property(f"{name}_requests_per_second", rate.requests_per_second)
        record_property(f"{name}_payload_bytes_per_second", rate.payload_bytes_per_second)

    # Checks
    for name, rate in rates.items():
        check.at_least(
            "STRS-006", rate.requests_per_second, MIN_REQUESTS_PER_SECOND, f"{name} requests/s"
        )
        check.at_least(
            "STRS-006",
            rate.payload_bytes_per_second,
            MIN_PAYLOAD_BYTES_PER_SECOND,
            f"{name} payload bytes/s",
        )


# TS-WIRE-STRS-007  Aggregate bandwidth benchmark  [Mandatory]
# Covers: STRS-008
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_aggregate_bandwidth_benchmark(
    link: WireInterface, channels: DataChannels, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.
    one_round = [largest_request(channels, which) for which in DataChannel]
    one_round.append(largest_channel0_read(link))

    # Steps
    # 1. For MEASUREMENT_TIME, send in each round one maximum-size request on each of GPIO, I2C
    #    Controller and Serial and one large Channel 0 Short Read.
    # 2. Read all responses before the next round. Count the requests and the payload bytes.
    rate = throughput(
        link, one_round, serial_channel=channels.serial.number, seconds=MEASUREMENT_TIME_S
    )
    record_property("requests_per_second", rate.requests_per_second)
    record_property("payload_bytes_per_second", rate.payload_bytes_per_second)

    # Checks
    check.at_least(
        "STRS-008", rate.requests_per_second, MIN_REQUESTS_PER_SECOND, "requests/s in total"
    )
    check.at_least(
        "STRS-008",
        rate.payload_bytes_per_second,
        MIN_PAYLOAD_BYTES_PER_SECOND,
        "payload bytes/s in total",
    )


# TS-WIRE-STRS-010  Per-channel latency  [Recommended]
# Covers: STRS-011
# Needs: usb-host
# Run: nightly
@pytest.mark.slow
@pytest.mark.requires(*ALL_THREE)
def test_per_channel_latency(
    link: WireInterface, channels: DataChannels, check: Checks, record_property
):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and the UART is looped back or has a peer.
    requests = {which: typical_request(link, channels, which) for which in DataChannel}

    # Steps
    # 1. At the highest speed, send SAMPLE_COUNT requests on each of GPIO (Get Values), I2C
    #    Controller (write-then-read of an EEPROM cell) and Serial (transmit of 8 characters),
    #    each after the previous response.
    # 2. Time each round trip and compute P95 per channel.
    p95 = {
        which: percentile(round_trip_times(link, request, SAMPLE_COUNT), 95)
        for which, request in requests.items()
    }
    for which, seconds in p95.items():
        record_property(f"p95_{which.value}_s", seconds)

    # Checks
    for which, seconds in p95.items():
        check.at_most(
            "STRS-011", seconds, CHANNEL_LATENCY_P95_S, f"P95 of the {which.value} round trip, s"
        )


# TS-WIRE-STRS-011  Notification burst  [Recommended]
# Covers: STRS-012
# Needs: usb-host, pin-driver
# Run: nightly
# Gate: the Device has an Interrupt IN endpoint and a GPIO input that can raise interrupts.
@pytest.mark.slow
@pytest.mark.requires("interrupt_in", "gpio_interrupts")
def test_notification_burst(
    link: WireInterface, channels: DataChannels, pin_driver: PinDriver, check: Checks
):
    # Setup
    #   The Device has an Interrupt IN endpoint. A GPIO input pin can raise interrupts and the
    #   pin driver controls it.
    pin = channels.gpio.interrupt_pins[0]

    # Steps
    # 1. Configure the pin with Set Interrupt Config 3 (Rising Edge).
    set_interrupts(link, channels.gpio, [pin], InterruptMode.RISING_EDGE)

    # 2. With the pin driver apply EDGE_COUNT rising edges at EDGE_RATE, answering each
    #    notification as it arrives (the Device sends the next one only after the answer, MSG-029).
    transfers: list[Packet] = []
    for _ in range(EDGE_COUNT):
        pin_driver.pulse(pin)
        transfers += answer_notifications_on_interrupt_in(link, channels.gpio, 1 / EDGE_RATE_HZ)

    # 3. Read Interrupt IN until the silence window ends.
    transfers += link.interrupt_in_transfers(SILENCE_WINDOW_S)

    # Checks
    notifications = [bytes(transfer.data) for transfer in transfers if transfer.data]
    # command 4 or 5 (datagram) is the Device's choice, so each message is compared with command 4
    notifications = [
        message[:4] + bytes([GPIO_INTERRUPT_NOTIFY]) + message[5:] for message in notifications
    ]
    check.equal(
        "STRS-012",
        count_interrupt_notifies(transfers, channels.gpio),
        EDGE_COUNT,
        "GPIO Interrupt Notify messages on Interrupt IN",
    )
    check.equal(
        "STRS-012",
        notifications,
        [expected_interrupt_notify(channels, pin)] * len(notifications),
        "each notification against the expected message, byte for byte",
    )
