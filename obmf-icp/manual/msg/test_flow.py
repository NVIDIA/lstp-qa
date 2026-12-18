# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run: how requests flow when several are in flight, and when a channel is in trouble.

Test spec: TS-WIRE-MSG-010, 011, 012, 022.

`send_back_to_back` sends every request at once and then reads
one response each, so these tests can see what the Device does with a second request before it
has answered the first.

Only the cases that need equipment are here.
The others are in ``wire/msg/test_flow.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.gpio import find_gpio_channel, get_values
from utils.obmf.i2c import find_i2c_controller_channel, read_request
from utils.obmf.messages import Status, parse_message
from utils.params import RESPONSE_BOUND_S
from utils.stimulus import I2cFixture
from utils.usb.usb import WireInterface


# TS-WIRE-MSG-022  Channel timeout reports Status 0x02  [Optional]
# Covers: MSG-034
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("i2c_controller_channel", "gpio_channel")
@pytest.mark.usefixtures("default_configuration")
def test_channel_timeout_reports_status_0x02(
    link: WireInterface, i2c_fixture: I2cFixture, check: Checks, record_property
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   An I2C Controller channel is enabled. The test holds SCL of its bus low.
    i2c = find_i2c_controller_channel(link)
    gpio = find_gpio_channel(link)
    i2c_fixture.hold_scl_low()

    try:
        # Steps
        # 1. Send an I2C read on the channel whose SCL is held low.
        link.send_message(read_request(i2c, address=0x50, length=1))

        # 2. Read Bulk IN for {RESPONSE_BOUND}.
        answers = link.bulk_in_messages(RESPONSE_BOUND_S)

        # 3. Send a GPIO Get Values on another channel. Release SCL.
        gpio_response = get_values(link, gpio, gpio.input_pins[:1])
    finally:
        i2c_fixture.release_scl()

    # Checks
    # The Device may also stay silent: a timeout is optional, and a response is not required.
    # A silent Device is not evidence about MSG-034, so the test skips after the GPIO check.
    record_property("i2c_timeout_responses", len(answers))
    for answer in answers:
        check.equal("MSG-034", parse_message(answer.data).status, Status.TIMEOUT, "I2C response")
    check.equal("MSG-034", gpio_response.status, Status.SUCCESS, "GPIO request: Status")
    if not answers:
        pytest.skip("the Device sent no timeout response: MSG-034 was not observed")
