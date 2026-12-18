# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated Interrupt IN and OUT endpoints (``usb.interrupt_in``, ``usb.interrupt_out``).

What the wire tests need from them: the descriptors say what the Device has, the GPIO
notifications go out on Interrupt IN and nowhere else, one message fits one transfer, and the
host answers an acknowledged notification on Interrupt OUT.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest
from simulator.bench import SimulatorBench
from utils.obmf.gpio import InterruptMode, enable_channel, find_gpio_channel, set_interrupts
from utils.obmf.gpio_commands import answer_notify, answer_notify_on_interrupt_out
from utils.obmf.messages import parse_message
from utils.stimulus import PinDriver
from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import UsbError, UsbStall, WireInterface

DEVICES = Path(__file__).parent.parent / "devices" / "simulator"


class Lab(NamedTuple):
    """A connection to a simulated hub, and the pin driver that goes with it."""

    link: WireInterface
    pin_driver: PinDriver


def open_lab(device: str) -> Iterator[Lab]:
    bench = SimulatorBench(DEVICES / f"{device}.yaml")
    with bench.open() as link:
        yield Lab(link, bench.pin_driver())


@pytest.fixture
def default_lab() -> Iterator[Lab]:
    yield from open_lab("simulator_usb_hub")  # a USB hub: bulk endpoints only


@pytest.fixture
def in_out_lab() -> Iterator[Lab]:
    yield from open_lab("simulator_interrupt_in_out")


@pytest.fixture
def datagram_lab() -> Iterator[Lab]:
    yield from open_lab("simulator_datagram")


@pytest.fixture
def in_only_lab() -> Iterator[Lab]:
    yield from open_lab("simulator_interrupt_in")


def interrupt_endpoints(link: WireInterface, direction: Direction) -> list:
    return link.obmf_interface().endpoints(TransferType.INTERRUPT, direction)


def test_the_default_hub_has_no_interrupt_endpoint(default_lab: Lab) -> None:
    link = default_lab.link
    assert interrupt_endpoints(link, Direction.IN) == []
    assert interrupt_endpoints(link, Direction.OUT) == []
    assert link.functional().w_max_rd_interrupt_size == 0


def test_the_descriptors_name_the_interrupt_endpoints_the_config_gives(
    in_out_lab: Lab, datagram_lab: Lab
) -> None:
    for link, in_size in ((in_out_lab.link, 64), (datagram_lab.link, 11)):
        assert len(interrupt_endpoints(link, Direction.IN)) == 1
        assert len(interrupt_endpoints(link, Direction.OUT)) == 1
        assert link.functional().w_max_rd_interrupt_size == in_size
        assert link.functional().w_max_wr_interrupt_size == 64


def test_a_notification_goes_out_on_interrupt_in_and_not_on_bulk_in(datagram_lab: Lab) -> None:
    link, pin_driver = datagram_lab
    gpio = find_gpio_channel(link)
    enable_channel(link, gpio)
    set_interrupts(link, gpio, [gpio.interrupt_pins[0]], InterruptMode.BOTH_EDGES)

    pin_driver.toggle([gpio.interrupt_pins[0]])

    assert len(link.interrupt_in_transfers(0.05)) == 1
    assert link.bulk_in_messages(0.05) == []


def test_a_notification_that_names_too_many_pins_is_split_to_fit_one_transfer(
    datagram_lab: Lab,
) -> None:
    link, pin_driver = datagram_lab
    gpio = find_gpio_channel(link)
    enable_channel(link, gpio)
    pins = gpio.interrupt_pins[:7]
    set_interrupts(link, gpio, pins, InterruptMode.BOTH_EDGES)

    pin_driver.toggle(pins)

    header_and_count = 4 + 1
    bytes_per_pin = 2
    transfers = link.interrupt_in_transfers(0.05)
    assert [len(t.data) for t in transfers] == [  # 11 bytes at most: three pins per transfer
        header_and_count + 3 * bytes_per_pin,
        header_and_count + 3 * bytes_per_pin,
        header_and_count + 1 * bytes_per_pin,
    ]


def test_an_acknowledged_notification_waits_for_the_answer_on_interrupt_out(
    in_out_lab: Lab,
) -> None:
    link, pin_driver = in_out_lab
    gpio = find_gpio_channel(link)
    enable_channel(link, gpio)
    pin = gpio.interrupt_pins[0]
    set_interrupts(link, gpio, [pin], InterruptMode.BOTH_EDGES)
    pin_driver.toggle([pin])
    pin_driver.toggle([pin])
    first = link.interrupt_in_transfers(0.05)
    assert len(first) == 1  # the second waits for the answer to the first

    answer_notify_on_interrupt_out(link, parse_message(first[0].data))

    assert len(link.interrupt_in_transfers(0.05)) == 1


def test_a_transfer_longer_than_the_interrupt_out_size_is_refused(in_out_lab: Lab) -> None:
    with pytest.raises((UsbStall, UsbError)):
        in_out_lab.link.send_interrupt_message(bytes(65))


def test_the_default_hub_has_no_interrupt_out_endpoint(default_lab: Lab) -> None:
    with pytest.raises(UsbError):
        default_lab.link.send_interrupt_message(bytes(5))


def test_a_hub_with_interrupt_in_only_takes_the_answer_on_bulk_out(in_only_lab: Lab) -> None:
    link, pin_driver = in_only_lab
    assert len(interrupt_endpoints(link, Direction.IN)) == 1
    assert interrupt_endpoints(link, Direction.OUT) == []
    assert link.functional().w_max_wr_interrupt_size == 0
    gpio = find_gpio_channel(link)
    enable_channel(link, gpio)
    pin = gpio.interrupt_pins[0]
    set_interrupts(link, gpio, [pin], InterruptMode.BOTH_EDGES)
    pin_driver.toggle([pin])
    pin_driver.toggle([pin])
    first = link.interrupt_in_transfers(0.05)
    assert len(first) == 1  # the second waits for the answer to the first

    answer_notify(link, parse_message(first[0].data))

    assert len(link.interrupt_in_transfers(0.05)) == 1
