# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: what a channel still does when runtime configuration is not supported.

Test spec: TS-WIRE-CFG-046 to 049.  Errata 1 issue 7, runtime step 5:

* reset, clear error and CHANNEL_SPECIFIC_CONTROL are available at any time while the channel is
  enabled, whatever RUNTIME_CONFIG_SUPPORTED says;
* enable and disable (CHANNEL_ENABLE) and a change of CONFIGURATION_DATA need
  RUNTIME_CONFIG_SUPPORTED = 1.

The second line is the program's reading (2026-12-02, OQ-41).  The step 5 text lists enable and
disable with the first group, so the editors are to confirm it.  `test_enable_and_disable_...`
is the one test that follows the program and not the text.

**These tests lock the Device, and a lock cannot be undone.**  They carry the same gates as the
other commit tests (`wire/cfg/test_manufacturing_commit.py`): they run on the simulator or with
`--allow-manufacturing-lock`, and skip on a unit that an earlier test has locked.  Nothing is put
back: the simulator builds a new Device for every test.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    CONTROL_APPLY,
    CONTROL_CLEAR_ERROR,
    CONTROL_ENABLE,
    channel_is_enabled,
    ChannelInfo,
    ERRATA1_HEADER,
    read_channel_list,
    read_register,
    write_register,
)
from utils.obmf.configuration import (
    HEALTH_DISABLED,
    HEALTH_READY,
    SERIAL_19200,
    commit_every_channel,
    read_channel_control,
    read_channel_state,
    read_configuration,
    request_error_clear,
    reset_channel_and_time,
    write_and_apply_configuration,
    write_channel_control,
)
from utils.obmf.discovery import power_cycle
from utils.obmf.registers import disable_channel
from utils.obmf.serial import find_serial_channel
from utils.params import APPLY_DEADLINE_S
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

COMMIT_REQUIREMENTS = ("serial_channel", "manufacturing_lock_allowed", "unlocked_device")

# SERIAL_CONTROL (CHANNEL_SPECIFIC_CONTROL of the Serial channel), Table 68
RX_STATE, TX_STATE, RX_OVERRIDE = 0x01, 0x02, 0x04
IDLE_LINES = RX_STATE | TX_STATE


@dataclass
class FrozenDevice:
    """A Device whose channels are committed with RUNTIME_CONFIG_DISABLE, then power-cycled.

    ``serial`` is enabled and holds 19200 baud, ``other`` (``None`` on a one-channel Device) is
    disabled.  CHANNEL_STATUS bit 8 reads 0 on every channel.
    """

    serial: ChannelInfo
    other: ChannelInfo | None
    committed_serial_bytes: bytes


@pytest.fixture
def frozen_device(link: WireInterface, power_switch: PowerSwitch) -> FrozenDevice:
    """Setup shared by the tests below: the Device is locked and cannot take runtime changes."""
    serial = find_serial_channel(link)  # enables the Serial channel
    other = next((c for c in read_channel_list(link) if c.number != serial.number), None)
    if other is not None:
        disable_channel(link, other)
    write_and_apply_configuration(link, serial, SERIAL_19200)
    commit_every_channel(link, runtime_config_disable=True)
    power_cycle(link, power_switch)

    serial = find_serial_channel(link)
    other = next((c for c in read_channel_list(link) if c.number != serial.number), None)
    return FrozenDevice(serial, other, read_configuration(link, serial))


# TS-WIRE-CFG-046  Enable and disable need runtime configuration  [Mandatory when present]
# Covers: CFG-073
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS, "several_channels")
def test_enable_and_disable_need_runtime_configuration(
    link: WireInterface, frozen_device: FrozenDevice, check: Checks
) -> None:
    # Setup
    #   Channel 0 and every channel are committed with RUNTIME_CONFIG_DISABLE 1: the Serial
    #   channel enabled, a second channel disabled.  The Device was power-cycled (frozen_device).
    serial, other = frozen_device.serial, frozen_device.other

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x04 on the Serial channel (an apply that disables it) and 0x05
    #    on the second channel (an apply that enables it).
    write_channel_control(link, serial, CONTROL_APPLY)
    write_channel_control(link, other, CONTROL_ENABLE | CONTROL_APPLY)

    # 2. Read CHANNEL_STATUS of both channels.
    serial_state = read_channel_state(link, serial)
    other_state = read_channel_state(link, other)

    # Checks
    check.equal(
        "CFG-073", channel_is_enabled(link, serial), True, "Serial enabled after the disable"
    )
    check.equal("CFG-073", serial_state.health, HEALTH_READY, "Serial HEALTH_STATUS")
    check.equal(
        "CFG-073", channel_is_enabled(link, other), False, "second enabled after the enable"
    )
    check.equal("CFG-073", other_state.health, HEALTH_DISABLED, "second channel HEALTH_STATUS")


# TS-WIRE-CFG-047  Channel reset needs no runtime configuration  [Mandatory when present]
# Covers: CFG-074
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_channel_reset_needs_no_runtime_configuration(
    link: WireInterface, frozen_device: FrozenDevice, check: Checks
) -> None:
    # Setup
    #   Channel 0 and every channel are committed with RUNTIME_CONFIG_DISABLE 1, the Serial
    #   channel at 19200 baud.  The Device was power-cycled (frozen_device).
    serial = frozen_device.serial

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x03 on the Serial channel.  Read CHANNEL_STATUS until bit 4
    #    is 1.
    seconds_until_done = reset_channel_and_time(link, serial)

    # 2. Read CHANNEL_STATUS and the configuration bytes of the Serial channel.
    enabled_after_reset = channel_is_enabled(link, serial)
    bytes_after_reset = read_configuration(link, serial)

    # Checks
    check.at_most("CFG-074", seconds_until_done, APPLY_DEADLINE_S, "seconds until RESET_DONE")
    check.equal("CFG-074", enabled_after_reset, True, "channel enabled after the reset")
    check.equal("CFG-074", bytes_after_reset, frozen_device.committed_serial_bytes, "bytes")


# TS-WIRE-CFG-048  Clear error needs no runtime configuration  [Mandatory when present]
# Covers: CFG-075
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS)
def test_clear_error_needs_no_runtime_configuration(
    link: WireInterface, frozen_device: FrozenDevice, check: Checks
) -> None:
    # Setup
    #   Channel 0 and every channel are committed with RUNTIME_CONFIG_DISABLE 1.  The Device was
    #   power-cycled (frozen_device).  Without runtime configuration no bad configuration can be
    #   applied, so the channel holds no error: the test shows that the request does no harm.
    serial = frozen_device.serial

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x11 on the Serial channel.
    request_error_clear(link, serial)

    # 2. Read CHANNEL_CONTROL and CHANNEL_STATUS.
    control = read_channel_control(link, serial)
    state = read_channel_state(link, serial)

    # Checks
    check.equal("CFG-075", control & CONTROL_CLEAR_ERROR, 0, "CHANNEL_CONTROL bit 4")
    check.equal("CFG-075", channel_is_enabled(link, serial), True, "channel still enabled")
    check.equal("CFG-075", state.error, False, "CHANNEL_ERROR_INDICATOR")
    check.equal("CFG-075", state.health, HEALTH_READY, "HEALTH_STATUS")


# TS-WIRE-CFG-049  Channel specific control needs no runtime configuration  [Mandatory when present]
# Covers: CFG-076
# Needs: usb-host, power-cycle
@pytest.mark.requires(*COMMIT_REQUIREMENTS, "serial_line_override")
def test_channel_specific_control_needs_no_runtime_configuration(
    link: WireInterface, frozen_device: FrozenDevice, check: Checks
) -> None:
    # Setup
    #   Channel 0 and every channel are committed with RUNTIME_CONFIG_DISABLE 1.  The Device was
    #   power-cycled (frozen_device).  The Serial channel offers line override.
    serial = frozen_device.serial
    control_address = serial.base + ERRATA1_HEADER.specific_control

    # Steps
    # 1. Write SERIAL_CONTROL = 0x07 (RX override enabled, both lines at the idle level).  Read it.
    write_register(link, control_address, bytes([IDLE_LINES | RX_OVERRIDE]))
    override_after_enable = read_register(link, control_address, 1)[0] & RX_OVERRIDE

    # 2. Write SERIAL_CONTROL = 0x03 and read it.
    write_register(link, control_address, bytes([IDLE_LINES]))
    override_after_disable = read_register(link, control_address, 1)[0] & RX_OVERRIDE

    # Checks
    check.equal("CFG-076", override_after_enable, RX_OVERRIDE, "SERIAL_CONTROL bit 2 after step 1")
    check.equal("CFG-076", override_after_disable, 0, "SERIAL_CONTROL bit 2 after step 2")
