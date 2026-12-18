# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the host's USB requests flush in the simulated Device (OBMF-ICP USB class §8.2).

``SET_CONFIGURATION`` drops every request the Device was waiting for an answer to.
``CLEAR_FEATURE(ENDPOINT_HALT)`` flushes one endpoint: the requests that went out on that
endpoint are forgotten, the ones on the other IN endpoint are not, and a response that a fault
kept back or delayed on Bulk IN is dropped.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from simulator import registers as reg
from utils.obmf.gpio import InterruptMode, enable_channel, find_gpio_channel, set_interrupts
from utils.obmf.gpio_commands import GET_VALUES
from utils.obmf.messages import frame
from simulator.bench import SimulatorBench
from utils.usb.usb import DeviceSimulator, WireInterface

from unit.test_simulator_interrupts import Lab

BULK_IN, INTERRUPT_IN = 0x81, 0x82
LOOK_S = 0.05  # long enough to see that nothing comes


DEVICES = Path(__file__).parent.parent / "devices" / "simulator"


@pytest.fixture
def bench() -> SimulatorBench:
    """A hub with Interrupt IN: its GPIO notifications go there and wait for an answer."""
    return SimulatorBench(DEVICES / "simulator_interrupt_in_out.yaml")


@pytest.fixture
def lab(bench: SimulatorBench, link: WireInterface) -> Lab:
    return Lab(link, bench.pin_driver())


def toggle_until_a_notification_waits(lab: Lab):
    """Arm one interrupt pin and toggle it twice.

    The first notification goes out on Interrupt IN and waits for the host's answer; the second
    cannot go out before it.  Returns the pin and the GPIO channel.
    """
    link, pin_driver = lab.link, lab.pin_driver
    gpio = find_gpio_channel(link)
    enable_channel(link, gpio)
    pin = gpio.interrupt_pins[0]
    set_interrupts(link, gpio, [pin], InterruptMode.BOTH_EDGES)
    pin_driver.toggle([pin])
    pin_driver.toggle([pin])
    assert len(link.interrupt_in_transfers(LOOK_S)) == 1
    return pin, gpio


def a_toggle_is_announced(lab: Lab, pin: int) -> bool:
    lab.pin_driver.toggle([pin])
    return len(lab.link.interrupt_in_transfers(LOOK_S)) == 1


def test_a_notification_waits_for_its_answer_before_the_next_one_goes_out(lab: Lab) -> None:
    pin, _ = toggle_until_a_notification_waits(lab)

    assert not a_toggle_is_announced(lab, pin)  # the control for the tests below


def test_clearing_the_halt_of_interrupt_in_forgets_the_requests_that_waited_there(lab: Lab) -> None:
    pin, _ = toggle_until_a_notification_waits(lab)

    lab.link.transport.clear_halt(INTERRUPT_IN)

    assert a_toggle_is_announced(lab, pin)


def test_clearing_the_halt_of_bulk_in_leaves_the_requests_waiting_on_interrupt_in(lab: Lab) -> None:
    pin, _ = toggle_until_a_notification_waits(lab)

    lab.link.transport.clear_halt(BULK_IN)

    assert not a_toggle_is_announced(lab, pin)


def test_set_configuration_forgets_every_request_that_waited_for_an_answer(
    bench: SimulatorBench, lab: Lab
) -> None:
    pin, _ = toggle_until_a_notification_waits(lab)

    bench.current.function.set_configuration(1)  # what the host's SET_CONFIGURATION does

    assert a_toggle_is_announced(lab, pin)


# ---- a response that a fault kept back or delayed does not survive a flush of Bulk IN
@pytest.fixture
def get_values_request(lab: Lab) -> bytes:
    """A GPIO request that the Device answers; made before a test arms a fault on that answer."""
    gpio = find_gpio_channel(lab.link)
    return frame(gpio.number, bytes([GET_VALUES]) + gpio.input_pins[0].to_bytes(2, "little"))


def test_clearing_the_halt_of_bulk_in_drops_a_response_a_fault_kept_back(
    lab: Lab, faults: DeviceSimulator, get_values_request: bytes
) -> None:
    faults.hold_response(reg.TYPE_GPIO)
    lab.link.send_message(get_values_request)

    lab.link.transport.clear_halt(BULK_IN)
    faults.release_responses()

    assert lab.link.bulk_in_messages(LOOK_S) == []


def test_clearing_the_halt_of_bulk_in_drops_a_response_a_fault_delayed(
    lab: Lab, faults: DeviceSimulator, get_values_request: bytes
) -> None:
    delay_s = 0.15
    faults.delay_channel(reg.TYPE_GPIO, delay_s)
    lab.link.send_message(get_values_request)

    lab.link.transport.clear_halt(BULK_IN)
    time.sleep(delay_s * 2)  # past the moment the response was due

    assert lab.link.bulk_in_messages(LOOK_S) == []


def test_a_link_that_flushes_its_endpoints_frees_a_channel_from_an_unanswered_notification(
    lab: Lab,
) -> None:
    pin, _ = toggle_until_a_notification_waits(lab)

    lab.link.flush_endpoints()

    assert a_toggle_is_announced(lab, pin)
