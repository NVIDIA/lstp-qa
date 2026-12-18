# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Resets a bench can do, and how many input pins one GPIO Get Values can name."""

from __future__ import annotations

import pytest
from utils.obmf.errors import ObmfUnavailable
from utils.obmf.faults import Reset
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_inputs import pins_one_get_values_can_name, require_input_pins
from utils.obmf.reset_kinds import resets_available, skip_when_power_cycle_was_left_out


def test_without_a_switch_the_power_cycle_is_left_out() -> None:
    assert Reset.POWER_CYCLE not in resets_available(None)
    assert Reset.PORT in resets_available(None)
    assert Reset.BUS in resets_available(None)


def test_with_a_switch_every_reset_is_available() -> None:
    assert resets_available(object()) == tuple(Reset)


def test_the_skip_reason_names_the_missing_switch() -> None:
    with pytest.raises(ObmfUnavailable, match="no switch"):
        skip_when_power_cycle_was_left_out(None)
    skip_when_power_cycle_was_left_out(object())  # a switch: nothing is skipped


def gpio(input_pins: tuple[int, ...], max_request: int, max_response: int) -> GpioChannel:
    return GpioChannel(
        number=1,
        pin_count=12,
        interrupt_pins=(),
        base=0,
        input_pins=input_pins,
        max_request=max_request,
        max_response=max_response,
    )


def test_pins_are_limited_by_the_inputs_there_are() -> None:
    assert pins_one_get_values_can_name(gpio((1, 2, 3), 64, 64)) == 3


def test_pins_are_limited_by_the_smaller_size_limit() -> None:
    assert pins_one_get_values_can_name(gpio(tuple(range(20)), 9, 64)) == 4
    assert pins_one_get_values_can_name(gpio(tuple(range(20)), 64, 7)) == 3


def test_a_channel_without_input_pins_skips() -> None:
    with pytest.raises(ObmfUnavailable, match="no input pin"):
        require_input_pins(gpio((), 64, 64))


def test_limits_too_small_to_name_a_pin_skip() -> None:
    with pytest.raises(ObmfUnavailable, match="no input pin"):
        require_input_pins(gpio((1, 2), 2, 64))


def test_require_input_pins_returns_how_many_one_request_names() -> None:
    assert require_input_pins(gpio((1, 2, 3), 64, 64)) == 3
