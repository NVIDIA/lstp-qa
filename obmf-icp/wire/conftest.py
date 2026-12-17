# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: libusb with the kernel driver detached.  Do not run next to the driver run.

A test that is only about some Devices says so in a decorator, and is skipped on the others
(the table is ``requires.py``):

    @pytest.mark.requires("interrupt_endpoint")
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from requires import require, run_may_lock_the_device
from utils.obmf.channel0 import write_default_configuration
from utils.obmf.commit_state import what_is_committed
from utils.obmf.configuration import (
    MANUF_CONFIG_VALID,
    commit_every_channel,
    restore_default_configuration,
)
from utils.device_config import DeviceConfig
from utils.device_i2c import I2cSettings
from utils.obmf.discovery import read_config_status
from utils.obmf.gpio import GpioChannel, InterruptMode, find_gpio_channel, set_interrupts
from utils.obmf.multichannel import DataChannels, find_data_channels
from utils.obmf.serial import SerialChannel, find_serial_channel
from utils.stimulus import PowerSwitch
from utils.usb.bench import Bench
from utils.usb.capture import LinkCapture
from utils.usb.descriptors import FunctionalDescriptor, InterfaceBlock
from utils.usb.usb import Speed, UsbCapture, WireInterface
from utils.usb.usb import claimed_speeds as speeds_claimed_by


@pytest.fixture
def link(bench: Bench) -> Iterator[WireInterface]:
    """The Device, enumerated at the highest speed it supports, with the interface claimed.

    No OBMF-ICP request has been sent.  The kernel driver is re-bound at teardown.
    """
    with bench.open() as wire_interface:
        yield wire_interface


@pytest.fixture
def optional_power_switch(bench: Bench) -> PowerSwitch | None:
    """Switch for the Device's power, or ``None`` on a bench that has none.

    For a test whose power-cycle step is only a part of the case: it runs the other steps and
    skips at the end (``utils/obmf/reset_kinds.py``).  A test that is only about the power
    cycle takes the ``power_switch`` fixture, which skips it at once.
    """
    return bench.power_switch()


@pytest.fixture
def usb_capture(link: WireInterface) -> UsbCapture:
    """Host-side capture of everything ``link`` moves (see ``utils/usb/capture.py``)."""
    return LinkCapture(link)


@pytest.fixture
def default_configuration(link: WireInterface) -> Iterator[None]:
    """Every channel enabled with its default configuration, before and after the test.

    The message tests send requests to the channels, so the channels must be on. Some tests
    reconfigure or disable a channel; the second call puts it right for the next test.
    """
    write_default_configuration(link)
    yield
    write_default_configuration(link)


@pytest.fixture
def runtime_configuration(link: WireInterface) -> Iterator[None]:
    """Reset runtime changes after the test, even if it had to rediscover channels mid-test."""
    write_default_configuration(link)
    yield
    # Re-applying a runtime configuration would leave the test's settings in place.
    restore_default_configuration(link)


@pytest.fixture
def default_serial(link: WireInterface, runtime_configuration: None) -> SerialChannel:
    """A Serial channel whose runtime settings the test can change."""
    return find_serial_channel(link)


@pytest.fixture
def enabled_serial(link: WireInterface, default_configuration: None) -> SerialChannel:
    """A Serial channel for message tests that do not change the line settings."""
    return find_serial_channel(link)


@pytest.fixture
def enabled_gpio(link: WireInterface, default_configuration: None) -> GpioChannel:
    """A GPIO channel for message tests that may leave it disabled."""
    return find_gpio_channel(link)


@pytest.fixture
def gpio(link: WireInterface, default_configuration: None) -> Iterator[GpioChannel]:
    """Return the enabled GPIO channel and disarm its interrupts before the next case."""
    try:
        channel = find_gpio_channel(link)
    except LookupError:
        pytest.skip("the Device lists no GPIO channel")
    yield channel
    set_interrupts(link, channel, channel.interrupt_pins, InterruptMode.DISABLED)


@pytest.fixture
def channels(
    link: WireInterface, device: DeviceConfig, default_configuration: None
) -> DataChannels:
    """The GPIO, I2C Controller and Serial channels and the EEPROM, enabled with their default
    configuration.  Skips when the Device lists fewer than the three.
    """
    return find_data_channels(link, device)


@pytest.fixture(scope="session")
def claimed_speeds(bench: Bench) -> list[Speed]:
    """Speeds the Device claims in its device descriptor (bcdUSB)."""
    with bench.open() as wire_interface:
        return speeds_claimed_by(wire_interface.device_descriptor())


@pytest.fixture(scope="session")
def obmf_interface_block(bench: Bench) -> InterfaceBlock:
    """Interface descriptor, endpoints and functional descriptor, read once for the gates."""
    with bench.open() as wire_interface:
        return wire_interface.obmf_interface()


@pytest.fixture(scope="session")
def functional_descriptor(obmf_interface_block: InterfaceBlock) -> FunctionalDescriptor:
    return obmf_interface_block.functional[0]


# ------------------------------------------------------------------- committed Device


@pytest.fixture
def committed_device(
    request: pytest.FixtureRequest, link: WireInterface, pytestconfig: pytest.Config
) -> None:
    """Make sure the Device holds a committed configuration with every channel enabled.

    A unit that was committed earlier is used as it is.  Otherwise the Device is committed here
    when the run may lock it (the simulator, or --allow-manufacturing-lock), which uses a real
    unit up; any other run skips.  For the cases that read what a commit left behind (CFG-018).
    """
    require(request, "manufacturing_mode")
    if read_config_status(link) & MANUF_CONFIG_VALID:
        return
    if not run_may_lock_the_device(pytestconfig):
        pytest.skip("the Device holds no committed channel; --allow-manufacturing-lock commits one")
    write_default_configuration(link)  # every channel enabled, with the configuration it has
    commit_every_channel(link)


@pytest.fixture
def uncommitted_device(request: pytest.FixtureRequest, link: WireInterface) -> None:
    """Skip unless nothing is committed: MANUF_CONFIG_VALID is 0 and no channel, Channel 0
    included, is locked.

    ``unlocked_device`` only reads MANUF_CONFIG_LOCKED, which needs Channel 0 and every channel
    locked, so a unit that an earlier test locked in part passes it.  The commit tests whose
    checks start from "nothing is committed" ask for this fixture too.
    """
    require(request, "manufacturing_mode")
    if left_by_earlier_commit := what_is_committed(link):
        pytest.skip(f"an earlier commit left the Device partly committed: {left_by_earlier_commit}")


@pytest.fixture
def i2c_settings(device: DeviceConfig) -> I2cSettings:
    """What the device config says about the I2C Controller channel.  Skips when it has none."""
    settings = next((c.i2c for c in device.channels if c.i2c is not None), None)
    if settings is None:
        pytest.skip("the device config lists no I2C Controller channel")
    return settings
