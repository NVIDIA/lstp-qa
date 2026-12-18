# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Input pins that a GPIO Get Values request can name (OBMF-ICP 1.0.0 Table 18, command 0).

A GPIO channel may list no input pin, or limits too small to name one.  A test that builds a Get
Values request skips in that case, with a reason, and does not fail on an empty request or on a
division by zero.
"""

from __future__ import annotations

from utils.obmf.errors import ObmfUnavailable
from utils.obmf.gpio import GpioChannel

GET_VALUES_OVERHEAD = 1  # the command byte
BYTES_PER_PIN = 2


def pins_one_get_values_can_name(gpio: GpioChannel) -> int:
    """How many input pins one Get Values names: the inputs there are, as far as both the request
    and the response size limit allow (1 command byte, 2 bytes per pin)."""
    request_room = (gpio.max_request - GET_VALUES_OVERHEAD) // BYTES_PER_PIN
    response_room = (gpio.max_response - GET_VALUES_OVERHEAD) // BYTES_PER_PIN
    return min(len(gpio.input_pins), request_room, response_room)


def require_input_pins(gpio: GpioChannel) -> int:
    """Skip the test when no Get Values request can name an input pin of ``gpio``; otherwise
    return how many pins one request can name."""
    count = pins_one_get_values_can_name(gpio)
    if count < 1:
        raise ObmfUnavailable(
            "the GPIO channel has no input pin that a Get Values request can name"
        )
    return count
