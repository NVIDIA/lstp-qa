# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fault injection on the responses: keep one back, delay a channel, send one that answers
nothing, and stay off the bus.  The same commands the driver tests send over the control channel."""

from __future__ import annotations

import time

import pytest
from simulator import registers as reg
from simulator.bench import SimulatorBench
from simulator.control import Disconnected, ControlError
from utils.obmf.gpio import GpioChannel, find_gpio_channel
from utils.obmf.gpio_commands import GET_VALUES
from utils.obmf.messages import frame, parse_message, short_read
from utils.usb.usb import DeviceSimulator, WireInterface

IDLE_S = 0.05  # long enough to see that nothing comes (a negative check)
PATIENCE_S = 2.0  # how long to wait for something that must come


@pytest.fixture
def gpio(link: WireInterface) -> GpioChannel:
    return find_gpio_channel(link)


def get_values_request(gpio: GpioChannel) -> bytes:
    return frame(gpio.number, bytes([GET_VALUES]) + (gpio.input_pins[0]).to_bytes(2, "little"))


def test_a_held_response_is_sent_when_it_is_released(
    link: WireInterface, gpio: GpioChannel, faults: DeviceSimulator
) -> None:
    faults.hold_response(reg.TYPE_GPIO)
    link.send_message(get_values_request(gpio))
    assert link.bulk_in_messages(IDLE_S) == []

    faults.release_responses()

    released = link.read_message(timeout_s=PATIENCE_S)
    assert parse_message(released.data).status == 0


def test_a_held_response_keeps_only_its_channel_busy(
    link: WireInterface, gpio: GpioChannel, faults: DeviceSimulator
) -> None:
    faults.hold_response(reg.TYPE_GPIO)
    link.send_message(get_values_request(gpio))  # this one is held
    assert link.bulk_in_messages(IDLE_S) == []

    link.send_message(get_values_request(gpio))
    link.send_message(short_read(reg.OBMF_VER, 2))
    assert parse_message(link.read_message(timeout_s=PATIENCE_S).data).channel == 0
    assert link.bulk_in_messages(IDLE_S) == []

    faults.release_responses()
    first = parse_message(link.read_message(timeout_s=PATIENCE_S).data)
    assert (first.channel, first.status) == (gpio.number, 0)
    assert link.bulk_in_messages(IDLE_S) == []
    assert link.exchange(get_values_request(gpio), PATIENCE_S) is not None


def test_a_delayed_channel_answers_late_and_the_others_at_once(
    link: WireInterface, gpio: GpioChannel, faults: DeviceSimulator
) -> None:
    faults.delay_channel(reg.TYPE_GPIO, 0.3)
    started = time.monotonic()
    link.send_message(get_values_request(gpio))  # the delayed channel
    link.send_message(short_read(reg.OBMF_VER, 2))  # Channel 0 is not delayed

    first = parse_message(link.read_message(timeout_s=PATIENCE_S).data)
    second = parse_message(link.read_message(timeout_s=PATIENCE_S).data)

    assert (first.channel, second.channel) == (0, gpio.number)  # in the order the answers are due
    assert time.monotonic() - started >= 0.3


def test_clear_faults_ends_a_delay_and_releases_what_was_held(
    link: WireInterface, gpio: GpioChannel, faults: DeviceSimulator
) -> None:
    faults.delay_channel(reg.TYPE_GPIO, 5.0)
    faults.hold_response(reg.TYPE_GPIO)
    faults.clear_faults()
    started = time.monotonic()
    assert link.exchange(get_values_request(gpio), 2.0) is not None
    assert time.monotonic() - started < 1.0


@pytest.mark.parametrize("kind", ["wrong-size", "unlisted-channel", "unsolicited"])
def test_a_malformed_response_reaches_the_host_once(
    link: WireInterface, faults: DeviceSimulator, kind: str
) -> None:
    faults.send_malformed_response(kind)

    link.read_message(timeout_s=PATIENCE_S)

    assert link.bulk_in_messages(IDLE_S) == []


def test_an_unknown_kind_of_malformed_response_is_refused(faults: DeviceSimulator) -> None:
    with pytest.raises(ControlError):
        faults.send_malformed_response("sideways")


def test_a_device_that_stays_off_the_bus_refuses_imports_until_connect(
    bench: SimulatorBench, link: WireInterface, faults: DeviceSimulator
) -> None:
    function = bench.current.function
    faults.disconnect(stay=True)
    with pytest.raises(Disconnected):
        function.faults.check_connected()
    function.faults.replug()  # what the USB/IP server does when it drops the connection
    assert function.faults.off_bus

    faults.connect()
    assert not function.faults.off_bus


def test_a_plain_disconnect_comes_back_at_once(
    bench: SimulatorBench, faults: DeviceSimulator
) -> None:
    faults.disconnect()
    bench.current.function.faults.replug()
    assert not bench.current.function.faults.off_bus
