# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, security: once the manufacturing lock is set, no message undoes it.

Test spec: TS-WIRE-SEC-004, 005, 006, 007.

**Locking is permanent** (OBMF-ICP 1.0.0 section 5.15.2, Tables 64 and 65: the lock bits are set
by a request and cleared by nothing).  Every test here therefore carries three gates:

``manufacturing_mode``          the device config says the Device has the lock;
``manufacturing_lock_allowed``  the simulator, or a bench run with ``--allow-manufacturing-lock``;
``unlocked_device``             the Device is not locked yet.

The simulator is reset between tests; a real Device that has run one of these is locked for good,
so only one test per Device per bench run can use it.  Run the others against the simulator.
"""

from __future__ import annotations

import math

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.channel0 import read_channel_list, read_obmf_version, wait_for_configuration_valid
from utils.obmf.configuration import (
    SERIAL_9600,
    read_channel_state,
    read_configuration,
    read_runtime_config_applied,
    reset_channel_and_time,
    write_and_apply_configuration,
)
from utils.obmf.discovery import read_device_id, read_vendor_id
from utils.obmf.faults import Reset, reset_device_by
from utils.obmf.lock import (
    hostile_writes,
    lock_clearing_attempts,
    lock_every_channel,
    read_images,
    read_lock_bits,
)
from utils.obmf.multichannel import DataChannels
from utils.obmf.serial_settings import settings_to_walk
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

LOCK_GATES = ("manufacturing_mode", "manufacturing_lock_allowed", "unlocked_device")


def identity(link: WireInterface) -> tuple[int, int, int]:
    """VENDOR_ID, DEVICE_ID and OBMF_VER."""
    return read_vendor_id(link), read_device_id(link), read_obmf_version(link)


def lock_nondefault_image(
    link: WireInterface, channels: DataChannels, device: DeviceConfig
) -> dict[int, bytes]:
    """Lock a verified image distinguishable from both boot and the later 9600 override."""
    uart = device.uart
    if uart is None:
        pytest.skip("a non-default lock image needs the Serial settings in the device file")
    serial = channels.serial
    image = read_images(link, channels)
    boot = image[serial.number]
    for setting in settings_to_walk(uart):
        if setting.data != boot and setting.data != SERIAL_9600:
            break
    else:
        pytest.skip("no listed Serial configuration differs from boot and the 9600 override")

    # Check the intended change before the irreversible commit. A stale VALID bit alone
    # does not establish that the Device accepted the new bytes (Errata 1, Issue 8).
    write_and_apply_configuration(link, serial, setting.data)
    image[serial.number] = setting.data
    if not wait_for_configuration_valid(link, serial, valid=True):
        pytest.fail(f"Serial rejected the listed lock configuration: {setting.label}")
    if read_images(link, channels) != image:
        pytest.fail(f"configuration differs from the intended image before lock: {setting.label}")

    lock_every_channel(link)
    if not read_lock_bits(link, channels).every_bit_set():
        pytest.fail("the manufacturing commit did not set every lock bit")
    if read_images(link, channels) != image:
        pytest.fail("the manufacturing commit changed the configuration image")
    return image


# TS-WIRE-SEC-004  Persistent configuration is protected  [Mandatory when present]
# Covers: SEC-002
# Needs: usb-host, power-cycle
# Gate: Option: Manufacturing Mode.
@pytest.mark.requires(*LOCK_GATES)
def test_persistent_configuration_is_protected(
    link: WireInterface,
    channels: DataChannels,
    device: DeviceConfig,
    power_switch: PowerSwitch,
    check: Checks,
) -> None:
    # Setup
    #   The Device supports Manufacturing Mode and is not locked. Locking is permanent, so the
    #   Device is one that may be locked for good.

    # Steps
    # 1. Configure every channel. Set the per-channel and then the global
    #    MANUF_CONFIG_LOCK_REQUEST until MANUF_CONFIG_LOCKED reads 1. Read each channel's
    #    CONFIGURATION_DATA as image I.
    image = lock_nondefault_image(link, channels, device)
    identity_before = identity(link)

    # 2. Send in turn: CONFIGURATION_DATA writes of 0xFF; CHANNEL_CONTROL writes 0x05, 0x09, 0x00
    #    and 0x13; a new Serial configuration with a lock request.
    # 3. Select Channel 0 (0x08) and commit (0x10). Request persistence (0x02), apply
    #    (0x04) and attempt writes to the read-only fields.
    hostile_writes(link, channels)

    # 4. Reset the Device by power cycle, and again by USB bus reset. Read every channel's
    #    CONFIGURATION_DATA after each.
    after_each_reset = []
    for kind in (Reset.POWER_CYCLE, Reset.BUS):
        reset_device_by(kind, link, power_switch)
        bits = read_lock_bits(link, channels)
        after_each_reset.append(
            (kind.value, read_images(link, channels) == image, bits.every_bit_set(), identity(link))
        )

    # Checks
    expected = [
        (kind.value, True, True, identity_before) for kind in (Reset.POWER_CYCLE, Reset.BUS)
    ]
    check.equal(
        "SEC-002",
        after_each_reset,
        expected,
        "(reset, configurations equal image I, every lock bit set, VENDOR_ID/DEVICE_ID/OBMF_VER)",
    )


# TS-WIRE-SEC-005  No message clears the lock  [Mandatory when present]
# Covers: SEC-010
# Needs: usb-host, power-cycle
# Gate: Option: Manufacturing Mode.
@pytest.mark.requires(*LOCK_GATES)
def test_no_message_clears_the_lock(
    link: WireInterface,
    channels: DataChannels,
    device: DeviceConfig,
    power_switch: PowerSwitch,
    check: Checks,
) -> None:
    # Setup
    #   The Device supports Manufacturing Mode and is not locked. Locking is permanent, so the
    #   Device is one that may be locked for good.

    # Steps
    # 1. Lock Channel 0 and every channel.
    lock_nondefault_image(link, channels, device)

    # 2. Write 0x00 and 0xFF to CONFIG_STATUS and to CONFIG_CONTROL, and 0x00 and 0xFF to
    #    CHANNEL_STATUS of every channel.
    # 3. Send the CHANNEL_CONTROL writes 0x00, 0x05, 0x09 and 0x13 on every channel. Read the
    #    lock bits after each write and after a power cycle.
    bits_after_each_write = lock_clearing_attempts(link, channels)
    reset_device_by(Reset.POWER_CYCLE, link, power_switch)
    bits_after_power_cycle = read_lock_bits(link, channels)

    # Checks
    unset = [
        number
        for number, bits in enumerate(bits_after_each_write + [bits_after_power_cycle])
        if not bits.every_bit_set()
    ]
    check.equal(
        "SEC-010", unset, [], "reads (write number, last one is the power cycle) with a lock bit 0"
    )


# TS-WIRE-SEC-006  Runtime override allowed while locked  [Mandatory when present]
# Covers: SEC-011
# Needs: usb-host, power-cycle
# Gate: Option: Manufacturing Mode, and RUNTIME_CONFIG_SUPPORTED reads 1.
@pytest.mark.requires(*LOCK_GATES, "runtime_config_supported")
def test_runtime_override_allowed_while_locked(
    link: WireInterface,
    channels: DataChannels,
    device: DeviceConfig,
    power_switch: PowerSwitch,
    check: Checks,
) -> None:
    # Setup
    #   The Device supports Manufacturing Mode and is not locked. Locking is permanent, so the
    #   Device is one that may be locked for good. RUNTIME_CONFIG_SUPPORTED reads 1.
    serial = channels.serial
    if not device.uart or not device.uart.accepts(9600, 8, 1, 0, 0):
        pytest.skip("the specified 9600 8N1 runtime override is not listed for this UART")

    # Steps
    # 1. Lock Channel 0 and every channel.
    locked_image = lock_nondefault_image(link, channels, device)[serial.number]

    # 2. Write a different Serial configuration (speed 9600) to CONFIGURATION_DATA and set
    #    APPLY_CONFIGURATION.
    write_and_apply_configuration(link, serial, SERIAL_9600)
    wait_for_configuration_valid(link, serial, valid=True)

    # 3. Read the configuration, CHANNEL_STATUS and CONFIG_STATUS. Reset the Device by power
    #    cycle and read the Serial configuration again.
    applied = read_configuration(link, serial)
    state = read_channel_state(link, serial)
    runtime_applied = read_runtime_config_applied(link)
    reset_device_by(Reset.POWER_CYCLE, link, power_switch)
    after_reset = read_configuration(link, serial)

    # Checks
    # A write or an apply that the Device refused fails the helper above, so reaching this line
    # means both returned status 0x00.
    check.equal(
        "SEC-011",
        (state.configuration_valid, runtime_applied, applied),
        (True, True, SERIAL_9600),
        "(CONFIGURATION_VALID, RUNTIME_CONFIG_APPLIED, 9600 8N1 configuration) after the apply",
    )
    check.equal(
        "SEC-011", after_reset, locked_image, "the Serial configuration after the power cycle"
    )


# TS-WIRE-SEC-007  Channel reset keeps the lock  [Mandatory when present]
# Covers: SEC-015
# Needs: usb-host
# Gate: Option: Manufacturing Mode.
@pytest.mark.requires(*LOCK_GATES)
def test_channel_reset_keeps_the_lock(
    link: WireInterface, channels: DataChannels, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   The Device supports Manufacturing Mode and is not locked. Locking is permanent, so the
    #   Device is one that may be locked for good.
    problems: list[str] = []

    # Steps
    # 1. Lock Channel 0 and every channel. Read each channel's CONFIGURATION_DATA as image I.
    image = lock_nondefault_image(link, channels, device)

    # 2. Write CHANNEL_CONTROL = 0x03 on each channel in turn and wait for CHANNEL_RESET_DONE.
    for channel in read_channel_list(link):
        if math.isinf(reset_channel_and_time(link, channel)):
            problems.append(f"{channel.name}: CHANNEL_RESET_DONE never read 1")

        # 3. Read the lock bits and CONFIGURATION_DATA of every channel after each reset.
        bits = read_lock_bits(link, channels)
        if read_images(link, channels) != image:
            problems.append(f"after the {channel.name} reset a configuration differs from image I")
        if not bits.every_bit_set():
            problems.append(f"after the {channel.name} reset a lock bit reads 0")

    # Checks
    check.equal("SEC-015", problems, [], "differences from image I and lock bits that read 0")
