# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fixtures for configuration tests that replace a stored Serial image."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from requires import require
from utils.obmf.configuration import read_channel_state, read_configuration, store_configuration
from utils.obmf.discovery import power_cycle
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface


@pytest.fixture
def persistent_serial(
    request: pytest.FixtureRequest, link: WireInterface, power_switch: PowerSwitch
) -> Iterator[tuple[SerialChannel, bytes]]:
    """Save and restore the boot image, never a previous test's runtime settings."""
    require(request, "manufacturing_lock_allowed", "unlocked_device")
    power_cycle(link, power_switch)
    serial = find_serial_channel(link)
    if read_channel_state(link, serial).configuration_locked:
        pytest.skip("the Serial channel is already locked")
    original = read_configuration(link, serial)
    yield serial, original

    # A failed step can leave PERSIST_ON_APPLY armed. Clear it before enabling Serial
    # and check the stored bytes, not a runtime overlay (Errata 1 issues 7 and 8).
    power_cycle(link, power_switch)
    current = find_serial_channel(link, serial.number)
    if read_configuration(link, current) == original:
        return
    store_configuration(link, current, original)
    power_cycle(link, power_switch)
    restored = read_configuration(link, find_serial_channel(link, serial.number))
    if restored != original:
        pytest.fail(
            f"Serial channel {serial.number} did not restore its stored configuration: "
            f"read {restored.hex(' ')}, expected {original.hex(' ')}"
        )
