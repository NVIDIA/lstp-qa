# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The GPIO utilities the wire prototypes call (``gpio_config.py`` and ``gpio_commands.py``),
run against the simulator.

Each test shows that a utility does what its name says, on the simulator, with no test of the
suite in between.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from simulator.bench import SimulatorBench
from utils.obmf.gpio import (
    SET_VALUES,
    GpioChannel,
    InterruptMode,
    find_gpio_channel,
    first_output_pin,
)
from utils.obmf.gpio_commands import (
    GET_INTERRUPT_CONFIG,
    STATUS_INDEX_ERROR,
    GpioStatus,
    clear_gpio_status,
    entries_of,
    interrupt_mode,
    read_gpio_status,
    send_command,
    send_get_interrupt_config,
    send_get_values,
    send_set_interrupt_config,
    send_set_values,
    set_values_request_of_size,
)
from utils.obmf.gpio_config import (
    DIRECTION_DISABLED,
    GPIO_DEFAULT_OUTPUT,
    GPIO_DIRECTION,
    GPIO_INDEX,
    GPIO_NAME,
    GpioConfiguration,
    config_size,
)
from utils.obmf.channel0 import write_default_configuration
from utils.obmf.messages import Status, send_request
from utils.usb.usb import WireInterface


@pytest.fixture
def link() -> Iterator[WireInterface]:
    with SimulatorBench().open() as wire_interface:
        yield wire_interface


@pytest.fixture
def gpio(link: WireInterface) -> GpioChannel:
    return find_gpio_channel(link)


@pytest.fixture
def configuration(link: WireInterface, gpio: GpioChannel) -> GpioConfiguration:
    return GpioConfiguration(link, gpio)


def test_a_field_written_to_an_entry_takes_effect_at_the_apply(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    pin = first_output_pin(link, gpio)
    shipped_name = configuration.get_bytes(pin, GPIO_NAME)

    configuration.set(pin, GPIO_NAME, b"Renamed")
    before_apply = configuration.get_bytes(pin, GPIO_NAME)
    configuration.apply()
    after_apply = configuration.get_bytes(pin, GPIO_NAME)

    assert before_apply == shipped_name  # a read shows what the channel uses (Errata 1 issue 8)
    assert after_apply.rstrip(b"\x00") == b"Renamed"
    assert configuration.configuration_valid()


def test_an_enumerated_field_outside_table_77_fails_the_apply(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    pin = first_output_pin(link, gpio)

    configuration.set(pin, GPIO_DEFAULT_OUTPUT, 0x03)
    configuration.apply()

    assert not configuration.configuration_valid()


def test_restore_puts_the_shipped_configuration_back(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    pin = first_output_pin(link, gpio)
    shipped_direction = configuration.get(pin, GPIO_DIRECTION)

    configuration.set(pin, GPIO_DIRECTION, DIRECTION_DISABLED)
    configuration.apply()
    configuration.restore()

    assert configuration.get(pin, GPIO_DIRECTION) == shipped_direction
    assert configuration.configuration_valid()


def test_config_size_is_the_length_of_the_data(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    assert config_size(link, gpio) == len(configuration.shipped)


def test_a_duplicate_index_sets_index_error_and_clear_status_clears_it(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    first_index = int.from_bytes(configuration.entry(0)[:2], "little") & 0x0FFF
    configuration.set_at(1, GPIO_INDEX, first_index)
    configuration.apply()
    after_duplicate = read_gpio_status(link, gpio)

    configuration.restore()
    clear_gpio_status(link, gpio)
    after_clear = read_gpio_status(link, gpio)

    assert after_duplicate & STATUS_INDEX_ERROR
    assert not after_clear & STATUS_INDEX_ERROR


def test_get_values_returns_one_entry_per_requested_pin_in_order(
    link: WireInterface, gpio: GpioChannel
) -> None:
    first, second = gpio.input_pins[:2]

    response = send_get_values(link, gpio, [second, first, second])

    assert response.status == Status.SUCCESS
    assert [pin for pin, _ in entries_of(response)] == [second, first, second]


def test_set_values_on_an_input_returns_wrong_direction(
    link: WireInterface, gpio: GpioChannel
) -> None:
    response = send_set_values(link, gpio, [(gpio.input_pins[0], 1)])

    assert response.status == GpioStatus.WRONG_DIRECTION


def test_an_unconfigured_index_returns_0x40(link: WireInterface, gpio: GpioChannel) -> None:
    response = send_get_values(link, gpio, [0x0FFF])

    assert response.status == GpioStatus.INDEX_NOT_CONFIGURED


def test_the_interrupt_mode_reads_back(link: WireInterface, gpio: GpioChannel) -> None:
    pin = gpio.interrupt_pins[0]

    send_set_interrupt_config(link, gpio, pin, InterruptMode.FALLING_EDGE)
    response = send_get_interrupt_config(link, gpio, [pin])

    assert interrupt_mode(response, pin) == InterruptMode.FALLING_EDGE
    assert response.payload[0] == GET_INTERRUPT_CONFIG


def test_a_reserved_interrupt_mode_is_refused(link: WireInterface, gpio: GpioChannel) -> None:
    response = send_set_interrupt_config(link, gpio, gpio.interrupt_pins[0], 6)

    assert response.status == Status.INVALID


def test_a_reserved_command_is_refused(link: WireInterface, gpio: GpioChannel) -> None:
    response = send_command(link, gpio, 6, [(gpio.input_pins[0], 0)])

    assert response.status == Status.INVALID


@pytest.mark.parametrize("size", [2, 4])
def test_a_set_values_request_of_an_odd_size_is_refused(
    link: WireInterface, gpio: GpioChannel, size: int
) -> None:
    pin = first_output_pin(link, gpio)
    request = set_values_request_of_size(gpio, size, (pin, 1))

    response = send_request(link, request)

    assert request[2:4] == size.to_bytes(2, "little")
    assert request[4] == SET_VALUES
    assert response.status == Status.INVALID


def test_two_fields_written_to_one_entry_before_the_apply_both_take_effect(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    # A read shows the applied configuration, so the second ``set`` must not start from it.
    pin = first_output_pin(link, gpio)
    configuration.set(pin, GPIO_DEFAULT_OUTPUT, 1)
    configuration.set(pin, GPIO_DIRECTION, DIRECTION_DISABLED)
    configuration.apply()
    assert configuration.get(pin, GPIO_DEFAULT_OUTPUT) == 1
    assert configuration.get(pin, GPIO_DIRECTION) == DIRECTION_DISABLED


def test_the_default_configuration_clears_the_error_a_rejected_one_left(
    link: WireInterface, gpio: GpioChannel, configuration: GpioConfiguration
) -> None:
    index_of_first_entry = configuration.get(0, GPIO_INDEX)  # pin 0 is the first entry
    configuration.set_at(1, GPIO_INDEX, index_of_first_entry)
    configuration.apply()
    assert not configuration.configuration_valid()
    configuration.restore()
    write_default_configuration(link)  # fails the test if a channel still shows an error
