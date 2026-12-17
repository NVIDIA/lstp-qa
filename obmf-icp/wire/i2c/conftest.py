# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, I2C Controller channel: the Setup that every I2C test case shares.

The test cases start from one Setup: "An I2C Controller channel is enabled with a valid
configuration at one of the speeds the device config lists.  The bus carries the memory target at
0x50 and no other controller.  The test restores the byte pattern before each case and, after every
write, waits until the write cycle ends."  The fixtures give a test that:

    i2c_settings    what the device config says about the controller and its bus
    i2c             the enabled I2C Controller channel; control and status are put back at teardown
    memory          the memory target at 0x50 (an I2cDevice), holding byte n = n

A test that needs a tool on the bus (a fixture that holds a line, a logic analyser, a spike
injector) is in ``manual/i2c``.

The device config keys that decide which cases run (``options:``, ``max_arbitration_retries:``,
``alert_pin:``) are the requirements ``bus_recovery`` to ``smbalert`` in ``requires.py``.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from utils.device_i2c import I2cDevice, I2cSettings
from utils.obmf.configuration import request_error_clear
from utils.obmf.i2c import BUS_TIMEOUT, I2cControllerChannel, find_i2c_controller_channel
from utils.obmf.i2c_memory import MEMORY_ADDRESS, restore_pattern
from utils.obmf.i2c_registers import (
    CONTROL_SCL_STATE,
    CONTROL_SDA_STATE,
    clear_i2c_status,
    configure_i2c,
    write_i2c_control,
)
from utils.obmf.messages import Status
from utils.usb.usb import WireInterface

SHORT_TIMEOUT_MS = 10  # the SCL and SDA low timeout of the cases that need a timeout to be short


@pytest.fixture
def i2c(
    link: WireInterface, default_configuration: None, i2c_settings: I2cSettings
) -> Iterator[I2cControllerChannel]:
    """The I2C Controller channel, enabled with its default configuration (see Setup).

    At teardown both lines are released again (override enables off), the status bits are
    cleared and a refused configuration is forgiven, so the next test starts from a quiet channel.
    """
    try:
        channel = find_i2c_controller_channel(link)
    except LookupError:
        pytest.skip("the Device lists no I2C Controller channel")
    yield channel
    write_i2c_control(link, channel, CONTROL_SDA_STATE | CONTROL_SCL_STATE)
    clear_i2c_status(link, channel)
    request_error_clear(link, channel)


@pytest.fixture
def memory(link: WireInterface, i2c: I2cControllerChannel, i2c_settings: I2cSettings) -> I2cDevice:
    """The memory target at 0x50, with byte n holding n.  Skips when the bus has no EEPROM there."""
    target = i2c_settings.device(MEMORY_ADDRESS)
    if target is None or not target.is_eeprom:
        pytest.skip(f"the device config lists no EEPROM at {MEMORY_ADDRESS:#04x}")
    restore_pattern(link, i2c, target)
    return target


@pytest.fixture
def bus_timeouts_set(
    link: WireInterface, i2c: I2cControllerChannel, i2c_settings: I2cSettings
) -> int:
    """Give both timeouts ``SHORT_TIMEOUT_MS`` when the controller has them; return the status
    that a held line then gets: 0x40 with timeouts, the generic Timeout 0x02 without."""
    if not i2c_settings.bus_timeouts:
        return Status.TIMEOUT
    configure_i2c(link, i2c, scl_timeout_ms=SHORT_TIMEOUT_MS, sda_timeout_ms=SHORT_TIMEOUT_MS)
    return BUS_TIMEOUT


# --------------------------------------------------------------- equipment
