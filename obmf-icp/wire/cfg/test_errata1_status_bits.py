# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: status bits that Errata 1 (issues 7 and 8) adds to Channel 0 and channels.

Test spec: TS-WIRE-CFG-041 to 045. None of these tests locks the Device. A test that changes
the Device puts it back at the end, also when it fails.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import (
    CONFIGURATION_LOCKED,
    CONFIGURATION_VALID,
    CONTROL_ENABLE,
    CONTROL_RUNTIME_CONFIG_DISABLE,
    RUNTIME_CONFIG_APPLIED,
)
from utils.obmf.configuration import (
    SERIAL_9600,
    SERIAL_19200,
    read_channel_control,
    read_channel_state,
    read_configuration,
    request_persist_on_apply,
    set_channel_runtime_config_disable,
    write_and_apply_configuration,
    write_channel_control,
)
from utils.obmf.discovery import (
    apply_channel0_configuration,
    pad_device_name,
    power_cycle,
    read_config_status,
    read_device_name,
    write_device_name,
)
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

OBMF_QA_NAME = pad_device_name(b"OBMF-QA-NAME")


def restore_device_name(link: WireInterface, name: bytes) -> None:
    write_device_name(link, name)
    apply_channel0_configuration(link)


# TS-WIRE-CFG-041  Channel 0 configuration valid after apply  [Mandatory]
# Covers: CFG-068
# Needs: usb-host
def test_channel0_configuration_valid_after_apply(link: WireInterface, check: Checks) -> None:
    # Setup
    #   Channel 0 is not locked: a locked Channel 0 ignores the name write, so the test would
    #   report a state the Device never reached.  The `unlocked_device` requirement is not used,
    #   because it also asks for manufacturing mode, which this Mandatory case does not.
    if read_config_status(link) & CONFIGURATION_LOCKED:
        pytest.skip("CONFIG_STATUS bit 6 reads 1: Channel 0 is locked and cannot be written")
    original_name = read_device_name(link)

    try:
        # Steps
        # 1. Write OBMF-QA-NAME (NUL-padded to 32 bytes) at 0x06 and write CONFIG_CONTROL
        #    bit 2 = 1.  Read CONFIG_STATUS.
        write_device_name(link, OBMF_QA_NAME)
        apply_channel0_configuration(link)
        status = read_config_status(link)
    finally:
        restore_device_name(link, original_name)

    # Checks
    check.equal("CFG-068", status & CONFIGURATION_VALID, CONFIGURATION_VALID, "bit 5")


# TS-WIRE-CFG-042  Channel runtime configuration disable  [Mandatory when present]
# Covers: CFG-069
# Needs: usb-host
@pytest.mark.requires(
    "serial_channel", "manufacturing_mode", "unlocked_device", "runtime_config_supported"
)
def test_channel_runtime_configuration_disable(
    link: WireInterface, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and the Serial channel is not locked.
    serial = default_serial
    if not read_channel_state(link, serial).runtime_config_supported:
        pytest.skip("CHANNEL_STATUS bit 8 of the Serial channel reads 0")

    # Steps
    # 1. Write CHANNEL_CONTROL = 0x0021 (enable, disable runtime configuration) on the
    #    Serial channel without the apply.  Read CHANNEL_CONTROL and CHANNEL_STATUS.
    write_channel_control(link, serial, CONTROL_ENABLE | CONTROL_RUNTIME_CONFIG_DISABLE)
    bit_before_apply = read_channel_control(link, serial) & CONTROL_RUNTIME_CONFIG_DISABLE
    supported_before_apply = read_channel_state(link, serial).runtime_config_supported

    # 2. Write CHANNEL_CONTROL = 0x0025 (the same with the apply).  Read CHANNEL_CONTROL and
    #    CHANNEL_STATUS.
    set_channel_runtime_config_disable(link, serial, True)
    bit_after_apply = read_channel_control(link, serial) & CONTROL_RUNTIME_CONFIG_DISABLE
    supported_when_disabled = read_channel_state(link, serial).runtime_config_supported

    # 3. Write CHANNEL_CONTROL = 0x0005 (enable and apply, bit 5 = 0).  Read CHANNEL_STATUS.
    set_channel_runtime_config_disable(link, serial, False)
    supported_when_enabled = read_channel_state(link, serial).runtime_config_supported

    # Checks
    check.equal(
        "CFG-069", bit_before_apply, CONTROL_RUNTIME_CONFIG_DISABLE, "bit 5 read before the apply"
    )
    check.equal("CFG-069", supported_before_apply, True, "CHANNEL_STATUS bit 8 before the apply")
    check.equal("CFG-069", bit_after_apply, 0, "bit 5 after the apply (self-clearing)")
    check.equal("CFG-069", supported_when_disabled, False, "CHANNEL_STATUS bit 8 after step 2")
    check.equal("CFG-069", supported_when_enabled, True, "CHANNEL_STATUS bit 8 after step 3")


# TS-WIRE-CFG-043  Apply to an unlocked channel leaves APPLIED at 0  [Mandatory when present]
# Covers: CFG-070
# Needs: usb-host, power-cycle
@pytest.mark.requires("serial_channel", "manufacturing_mode", "unlocked_device")
def test_apply_to_an_unlocked_channel_leaves_applied_at_zero(
    link: WireInterface, power_switch: PowerSwitch, runtime_configuration: None, check: Checks
) -> None:
    # Setup
    #   The Device supports manufacturing mode and is not locked.

    # Steps
    # 1. Power-cycle the Device and wait for enumeration.  Apply 9600 baud on the Serial
    #    channel.  Read CONFIG_STATUS.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    write_and_apply_configuration(link, serial, SERIAL_9600)
    applied_after_channel_apply = read_config_status(link) & RUNTIME_CONFIG_APPLIED

    # Checks
    check.equal("CFG-070", applied_after_channel_apply, 0, "bit 4 after the channel apply")


# TS-WIRE-CFG-044  Channel 0 apply sets APPLIED  [Mandatory when present]
# Covers: CFG-071
# Needs: usb-host, power-cycle
@pytest.mark.requires("manufacturing_mode", "unlocked_device")
def test_channel0_apply_sets_applied(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    original_name = read_device_name(link)

    try:
        # Steps
        # 1. Power-cycle the Device and wait for enumeration.  Read CONFIG_STATUS.
        power_cycle(link, power_switch)
        applied_after_boot = read_config_status(link) & RUNTIME_CONFIG_APPLIED

        # 2. Write OBMF-QA-NAME (NUL-padded to 32 bytes) at 0x06 and write CONFIG_CONTROL
        #    bit 2 = 1.  Read CONFIG_STATUS.
        write_device_name(link, OBMF_QA_NAME)
        apply_channel0_configuration(link)
        applied_after_apply = read_config_status(link) & RUNTIME_CONFIG_APPLIED
    finally:
        restore_device_name(link, original_name)

    # Checks
    check.equal("CFG-071", applied_after_boot, 0, "bit 4 after boot")
    check.equal("CFG-071", applied_after_apply, RUNTIME_CONFIG_APPLIED, "bit 4 after the apply")


# TS-WIRE-CFG-045  Configuration valid after boot  [Mandatory when present]
# Covers: CFG-072
# Needs: usb-host, power-cycle
# Errata 1 issue 7, boot step 2b: a stored image is enough, the test does not commit.
@pytest.mark.requires("serial_channel", "manufacturing_lock_allowed", "unlocked_device")
def test_configuration_valid_after_boot(
    link: WireInterface,
    power_switch: PowerSwitch,
    persistent_serial: tuple[SerialChannel, bytes],
    check: Checks,
) -> None:
    # Setup
    serial, _ = persistent_serial

    # Steps
    # 1. Write CONFIG_CONTROL bit 1 = 1.  Apply 19200 baud on the Serial channel.
    request_persist_on_apply(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)

    # 2. Power-cycle the Device and wait for enumeration.  Read CONFIG_STATUS, then
    #    CHANNEL_STATUS and the configuration bytes of the Serial channel.
    power_cycle(link, power_switch)
    config_status = read_config_status(link)
    serial = find_serial_channel(link, serial.number)
    channel_valid = read_channel_state(link, serial).configuration_valid
    bytes_after_boot = read_configuration(link, serial)

    # Checks
    check.equal(
        "CFG-072", config_status & CONFIGURATION_VALID, CONFIGURATION_VALID, "CONFIG_STATUS bit 5"
    )
    check.equal("CFG-072", channel_valid, True, "Serial CHANNEL_STATUS bit 5")
    check.equal("CFG-072", bytes_after_boot, SERIAL_19200, "Serial configuration bytes")
