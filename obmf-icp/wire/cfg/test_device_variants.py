# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: configuration rules that depend on what kind of Device this is.

Test spec: TS-WIRE-CFG-017 to 022.  Each test runs only on the Device that the gate in its
decorator describes: producer-only channels, a Consumer channel, no manufacturing mode, or
runtime configuration supported or not.

A test that locks the Device carries `manufacturing_lock_allowed` and
`unlocked_device`, because a commit cannot be undone (see `test_manufacturing_commit.py`).
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import RUNTIME_CONFIG_DISABLE, enable_channel, read_channel_list
from utils.obmf.configuration import (
    HEALTH_READY,
    MANUF_CONFIG_VALID,
    RUNTIME_CONFIG_APPLIED,
    RUNTIME_CONFIG_SUPPORTED,
    SERIAL_9600,
    SERIAL_19200,
    commit_every_channel,
    device_requests_within,
    is_set,
    read_channel_state,
    read_configuration,
    read_runtime_config_applied,
    request_persist_on_apply,
    restore_default_configuration,
    send_valid_request,
    set_runtime_config_disable,
    write_and_apply_configuration,
)
from utils.obmf.discovery import (
    power_cycle,
    read_channel_headers,
    read_config_control,
    read_config_status,
    write_config_control,
)
from utils.obmf.messages import Status
from utils.obmf.registers import disable_channel, read_channel_status
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

CONSUMER_ROLES = (1, 2)  # Consumer and Symmetric (Errata 1 issue 8)
CONSUMER_QUIET_WINDOW_S = 0.3  # the program's choice (CFG-019)


# TS-WIRE-CFG-017  Producer-only channels are on after boot  [Recommended]
# Covers: CFG-018
# Needs: usb-host, power-cycle
@pytest.mark.requires("producer_only_layout")
@pytest.mark.usefixtures("committed_device")
def test_producer_only_channels_are_on_after_boot(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   Every listed channel has DEVICE_ROLE 0 and was committed with CHANNEL_ENABLE 1.  A unit
    #   that already holds a committed channel is used as it is.  Otherwise `committed_device`
    #   commits this one, when the run may lock the Device, and skips when it may not.

    # Steps
    # 1. Power-cycle the Device and wait for enumeration.
    power_cycle(link, power_switch)

    # 2. Read the header of every channel without writing to Channel 0.
    headers = read_channel_list(link)

    # 3. Send one valid request to each channel.
    statuses = {header.number: send_valid_request(link, header).status for header in headers}

    # Checks
    for header in headers:
        who = f"channel {header.number}"
        check.equal("CFG-018", read_channel_status(link, header).health, HEALTH_READY, who)
        check.true(
            "CFG-018",
            statuses[header.number] not in (Status.NOT_READY, Status.UNKNOWN_CHANNEL),
            who,
        )


# TS-WIRE-CFG-018  Consumer channels stay quiet until enabled  [Mandatory when present]
# Covers: CFG-019
# Needs: usb-host, power-cycle
@pytest.mark.requires("consumer_channel")
def test_consumer_channels_stay_quiet_until_enabled(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   At least one channel has DEVICE_ROLE 1 or 2.
    consumers = [h for h in read_channel_headers(link) if h.role in CONSUMER_ROLES]

    try:
        # Steps
        # 1. Power-cycle the Device and wait for enumeration. Keep every Consumer or Symmetric
        #    channel disabled.
        power_cycle(link, power_switch)
        for consumer in consumers:
            disable_channel(link, consumer)

        # 2. Read Bulk IN for 300 ms.
        requests_while_disabled = device_requests_within(link, CONSUMER_QUIET_WINDOW_S)

        # 3. Write CHANNEL_ENABLE 1 with the apply (0x05) on one of these channels and send a
        #    request on it.
        enable_channel(link, consumers[0])
        status_when_enabled = send_valid_request(link, consumers[0]).status
    finally:
        restore_default_configuration(link)

    # Checks
    check.equal(
        "CFG-019", len(requests_while_disabled), 0, "requests from the Device while disabled"
    )
    check.equal(
        "CFG-019", status_when_enabled, Status.SUCCESS, "status of the request when enabled"
    )


# TS-WIRE-CFG-019  Device without manufacturing mode boots unvalidated  [Mandatory when present]
# Covers: CFG-040, CFG-047
# Needs: usb-host, power-cycle
@pytest.mark.requires("serial_channel", "no_manufacturing_mode")
def test_device_without_manufacturing_mode_boots_unvalidated(
    link: WireInterface, power_switch: PowerSwitch, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   CONFIG_STATUS bit 0 reads 0.
    serial = default_serial

    # Steps
    # 1. Read CONFIG_STATUS.
    status_before = read_config_status(link)

    # 2. Apply 19200 baud on the Serial channel. Power-cycle the Device and wait for
    #    enumeration. Read CONFIG_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_19200)
    power_cycle(link, power_switch)
    status_after_boot = read_config_status(link)

    # Checks
    check.equal(
        "CFG-047", bool(status_before & RUNTIME_CONFIG_SUPPORTED), True, "RUNTIME_CONFIG_SUPPORTED"
    )
    check.equal(
        "CFG-040", status_after_boot & MANUF_CONFIG_VALID, 0, "MANUF_CONFIG_VALID after boot"
    )
    check.true(
        "CFG-040", not is_set(status_after_boot, RUNTIME_CONFIG_APPLIED), "RUNTIME_CONFIG_APPLIED"
    )


# TS-WIRE-CFG-020  Persist on apply ignored without manufacturing mode  [Mandatory when present]
# Covers: CFG-056
# Needs: usb-host, power-cycle
@pytest.mark.requires("serial_channel", "no_manufacturing_mode")
def test_persist_on_apply_ignored_without_manufacturing_mode(
    link: WireInterface, power_switch: PowerSwitch, default_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   CONFIG_STATUS bit 0 reads 0.
    serial = default_serial

    # Steps
    # 1. Record the Serial configuration bytes as A.
    original = read_configuration(link, serial)

    # 2. Write CONFIG_CONTROL bit 1 = 1. Apply 19200 baud.
    request_persist_on_apply(link)
    write_and_apply_configuration(link, serial, SERIAL_19200)

    # 3. Power-cycle the Device and wait for enumeration. Read the Serial configuration
    #    bytes.
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    read_after_power_cycle = read_configuration(link, serial)

    # Checks
    check.equal("CFG-056", read_after_power_cycle, original, "configuration bytes after boot")


# TS-WIRE-CFG-021  Runtime configuration disable  [Mandatory when present]
# Covers: CFG-048, CFG-049
# Needs: usb-host, power-cycle
@pytest.mark.requires(
    "serial_channel", "manufacturing_mode", "unlocked_device", "runtime_config_supported"
)
def test_runtime_configuration_disable(
    link: WireInterface, power_switch: PowerSwitch, runtime_configuration: None, check: Checks
) -> None:
    # Setup
    #   CONFIG_STATUS bit 2 reads 1, the Device supports manufacturing mode and nothing is
    #   committed.  Errata 1 issue 7: RUNTIME_CONFIG_DISABLE is CONFIG_CONTROL bit 0, a write-1
    #   bit that the next apply uses.  It reads the written value until the apply clears it, and
    #   CONFIG_STATUS bit 2 shows its effect.
    try:
        # Steps
        # 1. Power-cycle the Device and wait for enumeration. Read CONFIG_STATUS.
        power_cycle(link, power_switch)
        supported_after_boot = read_config_status(link) & RUNTIME_CONFIG_SUPPORTED
        serial = find_serial_channel(link)

        # 2. Write CONFIG_CONTROL bit 0 = 1 without the apply. Read CONFIG_CONTROL and
        #    CONFIG_STATUS. Write CONFIG_CONTROL bit 0 = 1 with bit 2 = 1 (the apply). Read
        #    CONFIG_STATUS and CONFIG_CONTROL. Apply 9600 baud on the Serial channel. Read
        #    CHANNEL_STATUS and the configuration bytes.
        write_config_control(link, RUNTIME_CONFIG_DISABLE)
        disable_bit_before_apply = read_config_control(link) & RUNTIME_CONFIG_DISABLE
        supported_before_apply = read_config_status(link) & RUNTIME_CONFIG_SUPPORTED
        set_runtime_config_disable(link, True)
        supported_when_disabled = read_config_status(link) & RUNTIME_CONFIG_SUPPORTED
        disable_bit_after_apply = read_config_control(link) & RUNTIME_CONFIG_DISABLE
        write_and_apply_configuration(link, serial, SERIAL_9600)
        state_after_apply = read_channel_state(link, serial)
        read_after_apply = read_configuration(link, serial)

        # 3. Write CONFIG_CONTROL bit 0 = 0 with the apply and read CONFIG_STATUS.
        set_runtime_config_disable(link, False)
        supported_when_enabled = read_config_status(link) & RUNTIME_CONFIG_SUPPORTED
    finally:
        set_runtime_config_disable(link, False)

    # Checks
    check.equal(
        "CFG-048", supported_after_boot, RUNTIME_CONFIG_SUPPORTED, "CONFIG_STATUS bit 2 after boot"
    )
    check.equal(
        "CFG-049", disable_bit_before_apply, RUNTIME_CONFIG_DISABLE, "bit 0 read before the apply"
    )
    check.equal(
        "CFG-049", supported_before_apply, RUNTIME_CONFIG_SUPPORTED, "bit 2 before the apply"
    )
    check.equal("CFG-049", supported_when_disabled, 0, "CONFIG_STATUS bit 2 after the apply")
    check.equal("CFG-049", disable_bit_after_apply, 0, "bit 0 after the apply (self-clearing)")
    check.equal(
        "CFG-049", supported_when_enabled, RUNTIME_CONFIG_SUPPORTED, "bit 2 after bit 0 = 0"
    )
    check.equal("CFG-049", state_after_apply.configuration_valid, True, "CONFIGURATION_VALID")
    check.equal("CFG-049", read_after_apply, SERIAL_9600, "bytes after the apply")


# TS-WIRE-CFG-022  Locked without runtime configuration support  [Mandatory when present]
# Covers: CFG-053
# Needs: usb-host
@pytest.mark.requires(
    "serial_channel", "manufacturing_lock_allowed", "unlocked_device", "no_runtime_config_support"
)
def test_locked_without_runtime_configuration_support(link: WireInterface, check: Checks) -> None:
    # Setup
    #   CONFIG_STATUS bit 2 reads 0. The Device supports manufacturing mode and is not locked.
    #   This test locks the Device and cannot undo it.  It needs the Serial channel to lack
    #   runtime configuration too (CHANNEL_STATUS bit 8 reads 0), since each item has its own.
    serial = find_serial_channel(link)
    if read_channel_state(link, serial).runtime_config_supported:
        pytest.skip("CHANNEL_STATUS says the Serial channel supports runtime configuration")

    # Steps
    # 1. Commit Channel 0 and every channel (CHANNEL_CONTROL bit 3 = 1 on each, CONFIG_CONTROL
    #    bit 3 = 1, then CONFIG_CONTROL bit 4 = 1).
    #    Read the Serial configuration bytes as C.
    commit_every_channel(link)
    committed = read_configuration(link, serial)

    # 2. Write 9600 baud and write APPLY_CONFIGURATION on the Serial channel. Read the Serial
    #    configuration bytes and CONFIG_STATUS.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    read_after_apply = read_configuration(link, serial)
    runtime_applied = read_runtime_config_applied(link)

    # Checks
    check.equal("CFG-053", read_after_apply, committed, "configuration bytes after the apply")
    check.equal("CFG-053", runtime_applied, False, "RUNTIME_CONFIG_APPLIED")
