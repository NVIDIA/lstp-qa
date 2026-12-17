# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, MMIO channel: the Setup that every TS-DRV-MMIO case shares.

The cases start from one Setup: "The OBMF-ICP driver is loaded and bound to the interface.  The
device config lists an MMIO channel.  The usb-capture shows what the driver put on the wire."
Fixtures:

    mmio_config     what the device config says about the MMIO window (``MmioSettings``)
    mmio_enabled    the MMIO channel is enabled on the wire (the Device may boot with it off)
    mmio_channel_number  the number of the MMIO channel, as the driver says it (sysfs ``channel``
                    attribute of ``obmf.mmio.<id>``); the capture of a test that starts after
                    bind holds no discovery to read it from
    mmio_window     the window as Linux reaches it through the driver (``MmioWindow``,
                    ``/dev/obmf-mmioN`` of ``obmf_mmio.ko``); fails when the driver registered
                    none

A device that boots with its MMIO channel disabled shows the driver nothing, so the Setup enables
the channel on the wire and the driver is bound again, as the I2C and serial cases do.
"""

from __future__ import annotations

import pytest
from utils.device_config import DeviceConfig, MmioSettings
from utils.driver import ensure_channel_enabled
from utils.linux.mmio_window import MmioWindow, find_mmio_channel, find_mmio_window
from utils.linux.sysfs import SYSFS_ROOT, Sysfs
from utils.obmf.channel0 import ChannelType
from utils.usb.usb import UsbLocation


@pytest.fixture
def mmio_config(device: DeviceConfig) -> MmioSettings:
    """What the device config says about the MMIO window.  Skips when it has no MMIO channel."""
    if device.mmio is None:
        pytest.skip("the device config lists no MMIO channel")
    return device.mmio


@pytest.fixture
def mmio_enabled(bound_location: UsbLocation, mmio_config: MmioSettings) -> None:
    """The MMIO channel is enabled on the wire, so that the driver's discovery lists it.  A case
    that rebinds the driver itself asks for this, not for ``mmio_window``."""
    ensure_channel_enabled(bound_location, ChannelType.MMIO, "mmio")


@pytest.fixture
def mmio_window(bound_location: UsbLocation, mmio_enabled: None) -> MmioWindow:
    """The window of the MMIO channel, through the driver (see Setup)."""
    window = find_mmio_window(bound_location)
    if window is None:
        functions = [d.name for d in Sysfs().function_devices(bound_location)]
        module_loaded = (SYSFS_ROOT / "module" / "obmf_mmio").is_dir()
        pytest.fail(
            "the driver registered no MMIO window for the interface "
            f"(obmf_mmio loaded: {module_loaded}; function devices of the interface: {functions})"
        )
    return window


@pytest.fixture
def mmio_channel_number(bound_location: UsbLocation, mmio_window: MmioWindow) -> int:
    """The number the driver gave the MMIO channel.  ``mmio_window`` is asked for first, so the
    channel is enabled and the driver has registered its function device."""
    number = find_mmio_channel(bound_location)
    if number is None:
        pytest.fail("the driver's function device for the MMIO window names no channel")
    return number
