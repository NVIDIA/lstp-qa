# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The registers of an I2C Controller channel: configuration, control, status, bus recovery.

OBMF-ICP 1.0.0 §5.6, Tables 69 and 79 with Errata 1 issue 9.  ``configure_i2c`` changes some
fields of the configuration and leaves the rest as the channel holds them, so a test names only
the field it is about:

    configure_i2c(link, i2c, sda_timeout_ms=10)
    configure_i2c(link, i2c, arbitration_retries=2)

The control byte holds both state bits and requests; ``set_control_bits`` keeps the bits it does
not name.  TRIGGER_BUS_RECOVERY is a write-1 request that reads 0 once it has run.
"""

from __future__ import annotations

import math
import struct
import time
from dataclasses import dataclass, replace

from utils.device_i2c import I2C_SPEED_CODES
from utils.params import APPLY_DEADLINE_S
from utils.usb.usb import WireInterface

from .channel0 import ERRATA1_HEADER, read_register, write_register
from .configuration import read_configuration, write_and_apply_configuration
from .i2c import I2cControllerChannel

# CONFIGURATION_DATA (Table 79): speed, options, glitch filter width (ns), SCL and SDA low timeout
# (ms), arbitration retries.  The last four fields are Errata 1 issue 9.
CONFIGURATION = struct.Struct("<BBHBBB")
CONFIG_OFFSET_SPEED, CONFIG_OFFSET_OPTIONS, CONFIG_OFFSET_GLITCH_FILTER = (0x00, 0x01, 0x02)
CONFIG_OFFSET_SCL_TIMEOUT, CONFIG_OFFSET_SDA_TIMEOUT, CONFIG_OFFSET_RETRIES = (0x04, 0x05, 0x06)
CONFIG_SIZE = CONFIGURATION.size
SPEED_KHZ = {code: khz for khz, code in I2C_SPEED_CODES.items()}  # I2C_CONTROLLER_SPEED -> kHz

# I2C_CONTROLLER_OPTIONS bits (Table 79)
OPTION_BUS_RECOVERY, OPTION_AUTO_BUS_RECOVERY = 1 << 0, 1 << 1
OPTION_BUS_OVERRIDE, OPTION_HOST_NOTIFY = 1 << 2, 1 << 3

# I2C_CONTROLLER_CONTROL bits (Table 69)
CONTROL_SDA_STATE, CONTROL_SCL_STATE = 1 << 0, 1 << 1
CONTROL_TRIGGER_BUS_RECOVERY, CONTROL_CLEAR_STATUS = 1 << 2, 1 << 3
CONTROL_AUTO_BUS_RECOVERY_ENABLE = 1 << 4
CONTROL_SDA_OVERRIDE_ENABLE, CONTROL_SCL_OVERRIDE_ENABLE = 1 << 5, 1 << 6
CONTROL_RESERVED = 1 << 7

# I2C_CONTROLLER_STATUS bits (Table 69)
STATUS_SDA_LOW_TIMEOUT, STATUS_SCL_LOW_TIMEOUT = 1 << 0, 1 << 1
STATUS_BUS_RECOVERY_FAILED, STATUS_BUS_RECOVERY_SUCCESS = 1 << 2, 1 << 3
STATUS_RESERVED = 0xF0  # bits 7:4

RECOVERY_POLL_INTERVAL_S = 0.01


@dataclass(frozen=True)
class I2cConfiguration:
    """CONFIGURATION_DATA of an I2C Controller channel, field by field."""

    speed_code: int
    options: int  # read-only: the capability bits
    glitch_filter_ns: int
    scl_timeout_ms: int
    sda_timeout_ms: int
    arbitration_retries: int

    @classmethod
    def parse(cls, data: bytes) -> I2cConfiguration:
        """Decode exactly one Table 79 configuration (Errata 1 issue 9)."""
        if len(data) != CONFIG_SIZE:
            raise ValueError(f"I2C configuration must be {CONFIG_SIZE} bytes, got {len(data)}")
        return cls(*CONFIGURATION.unpack(data))

    def pack(self) -> bytes:
        """Encode all seven bytes, including any fields the test leaves unchanged."""
        return CONFIGURATION.pack(
            self.speed_code,
            self.options,
            self.glitch_filter_ns,
            self.scl_timeout_ms,
            self.sda_timeout_ms,
            self.arbitration_retries,
        )


def read_i2c_configuration(link: WireInterface, i2c: I2cControllerChannel) -> I2cConfiguration:
    """What the channel uses now (the applied configuration, Errata 1 issue 8)."""
    return I2cConfiguration.parse(read_configuration(link, i2c))


def configure_i2c(link: WireInterface, i2c: I2cControllerChannel, **changes: int) -> None:
    """Write the configuration with ``changes`` (field names of ``I2cConfiguration``) and apply it.

    A field that is not named keeps its value.  Whether the channel accepted the configuration is
    for the test to read: CHANNEL_STATUS (``read_channel_state``).
    """
    wanted = replace(read_i2c_configuration(link, i2c), **changes)
    write_and_apply_configuration(link, i2c, wanted.pack())


def read_options(link: WireInterface, i2c: I2cControllerChannel) -> int:
    """I2C_CONTROLLER_OPTIONS: the capability bits of the controller."""
    return read_i2c_configuration(link, i2c).options


# ------------------------------------------------------------------ control and status


def read_i2c_control(link: WireInterface, i2c: I2cControllerChannel) -> int:
    """I2C_CONTROLLER_CONTROL (CHANNEL_SPECIFIC_CONTROL at 0x19)."""
    return read_register(link, i2c.base + ERRATA1_HEADER.specific_control, 1)[0]


def write_i2c_control(link: WireInterface, i2c: I2cControllerChannel, value: int) -> None:
    """Write I2C_CONTROLLER_CONTROL as it is."""
    write_register(link, i2c.base + ERRATA1_HEADER.specific_control, bytes([value]))


# Writing 1 to either of these asks the Device to do something, and TRIGGER_BUS_RECOVERY reads 1
# while the attempt runs.  A read-modify-write that wrote back what it read would ask again.
REQUEST_BITS = CONTROL_TRIGGER_BUS_RECOVERY | CONTROL_CLEAR_STATUS


def _control_without_requests(link: WireInterface, i2c: I2cControllerChannel) -> int:
    """I2C_CONTROLLER_CONTROL as it is now, with the two request bits at 0."""
    return read_i2c_control(link, i2c) & ~REQUEST_BITS


def set_control_bits(link: WireInterface, i2c: I2cControllerChannel, bits: int) -> None:
    """Set ``bits`` of I2C_CONTROLLER_CONTROL and keep the others.

    TRIGGER_BUS_RECOVERY and CLEAR_STATUS are written 1 only when ``bits`` names them.
    """
    write_i2c_control(link, i2c, _control_without_requests(link, i2c) | bits)


def clear_control_bits(link: WireInterface, i2c: I2cControllerChannel, bits: int) -> None:
    """Write 0 to ``bits`` of I2C_CONTROLLER_CONTROL and keep the others.

    TRIGGER_BUS_RECOVERY and CLEAR_STATUS are never written 1 here: a request that is still
    running is not asked for again.
    """
    write_i2c_control(link, i2c, _control_without_requests(link, i2c) & ~bits)


def read_i2c_status(link: WireInterface, i2c: I2cControllerChannel) -> int:
    """I2C_CONTROLLER_STATUS (CHANNEL_SPECIFIC_STATUS at 0x18)."""
    return read_register(link, i2c.base + ERRATA1_HEADER.specific_status, 1)[0]


def clear_i2c_status(link: WireInterface, i2c: I2cControllerChannel) -> None:
    """Write 1 to CLEAR_STATUS: the timeout and recovery bits go back to 0."""
    set_control_bits(link, i2c, CONTROL_CLEAR_STATUS)


def trigger_bus_recovery(link: WireInterface, i2c: I2cControllerChannel) -> None:
    """Write 1 to TRIGGER_BUS_RECOVERY."""
    set_control_bits(link, i2c, CONTROL_TRIGGER_BUS_RECOVERY)


def wait_for_recovery_result(link: WireInterface, i2c: I2cControllerChannel) -> float:
    """Read I2C_CONTROLLER_STATUS until BUS_RECOVERY_SUCCESS or BUS_RECOVERY_FAILED is set.

    Returns the seconds it took, or ``math.inf`` when ``APPLY_DEADLINE_S`` passes, so that a test
    checks it with ``check.at_most`` and a Device that never reports fails with a readable message.
    """
    started = time.monotonic()
    result_bits = STATUS_BUS_RECOVERY_SUCCESS | STATUS_BUS_RECOVERY_FAILED
    while time.monotonic() - started < APPLY_DEADLINE_S:
        if read_i2c_status(link, i2c) & result_bits:
            return time.monotonic() - started
        time.sleep(RECOVERY_POLL_INTERVAL_S)
    return math.inf


def wait_for_recovery_to_end(link: WireInterface, i2c: I2cControllerChannel) -> float:
    """Read I2C_CONTROLLER_CONTROL until TRIGGER_BUS_RECOVERY reads 0: the attempt has ended.

    For a test that runs several attempts in a row, in which the result bits of the attempt
    before are still set.  Returns the seconds it took, or ``math.inf`` after ``APPLY_DEADLINE_S``.
    """
    started = time.monotonic()
    while time.monotonic() - started < APPLY_DEADLINE_S:
        if not read_i2c_control(link, i2c) & CONTROL_TRIGGER_BUS_RECOVERY:
            return time.monotonic() - started
        time.sleep(RECOVERY_POLL_INTERVAL_S)
    return math.inf
