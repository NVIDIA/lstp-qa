# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, I2C Controller channel: the Setup that every TS-DRV-I2CC case shares.

The cases start from one Setup: "The OBMF-ICP driver is loaded and bound to the interface, and
has registered one I2C adapter for the channel; its number comes from sysfs.  The bus carries the
memory target (the EEPROM at 0x50).  The usb-capture shows what the driver put on the bus."
Fixtures:

    adapter         number of the I2C adapter the driver registered
    i2c_settings    what the device config says about the I2C Controller channel
    memory          the EEPROM the device config lists at 0x50 (``I2cDevice``)
    memory_pattern  the same, after the driver has written byte n = n to it
    eeprom          path of the nvmem file of the EEPROM, with the at24 driver bound to it
    simulated_i2c_bus   faults and targets of the simulated bus (skips on a real Device)

and two that set the channel's configuration, which no tool reaches (``short_bus_timeouts`` and
``no_arbitration_retries``).  The requirements ``bus_timeouts`` and ``multi_controller`` skip
a device that lacks them.

Nothing here is equipment.  The EEPROM is on the Device's bus and the device config says so; the
simulator builds it from the same entry.  What the bus carried is read from the capture of the
driver's requests, which the Device puts on the bus as they are.  A case that needs a line held
low or a target that answers in a particular way uses ``simulated_i2c_bus``, which is the
simulator's control channel and skips on a real Device.  The case that measures the bus clock
needs a logic analyser and is in ``manual/driver/i2c``.

``short_bus_timeouts`` and ``no_arbitration_retries`` rebind the driver, so the adapter number
changes: the test asks for ``adapter`` after them, which pytest does for fixtures named in
``usefixtures`` first.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from simulator.control_i2c import ControlI2cBus
from utils.device_config import DeviceConfig
from utils.device_i2c import I2cDevice, I2cSettings
from utils.driver import ensure_channel_enabled
from utils.i2c.adapter import bind_at24, find_i2c_adapter, i2c_configuration_changed, unbind_at24
from utils.linux.sysfs import Sysfs
from utils.i2c.tools import i2ctransfer, wait_for_write_cycle, write_message
from utils.obmf.i2c_memory import EEPROM_PATTERN, MEMORY_ADDRESS, pointer
from utils.obmf.channel0 import ChannelType
from utils.usb.usb import DeviceSimulator, UsbLocation


@pytest.fixture
def i2c_settings(device: DeviceConfig) -> I2cSettings:
    """What the device config says about the I2C Controller channel.  Skips when it has none."""
    settings = next((c.i2c for c in device.channels if c.i2c is not None), None)
    if settings is None:
        pytest.skip("the device config lists no I2C Controller channel")
    return settings


@pytest.fixture
def adapter(bound_location: UsbLocation) -> int:
    """Number N of ``/dev/i2c-N``, once the driver has registered the adapter."""
    ensure_channel_enabled(bound_location, ChannelType.I2C_CONTROLLER, "i2c")
    return find_i2c_adapter(bound_location)


@pytest.fixture
def i2c_channel(adapter: int, bound_location: UsbLocation) -> int:
    """The channel number of the I2C Controller, from the ``channel`` file of the driver's I2C
    function device.  A capture that starts after discovery cannot say it (``adapter`` first:
    the function device exists once the adapter does)."""
    (function,) = Sysfs().function_devices(bound_location, "i2c")
    if function.channel is None:
        pytest.fail(f"{function.name} has no channel file: the I2C channel number is unknown")
    return function.channel


@pytest.fixture
def short_bus_timeouts(bound_location: UsbLocation) -> Iterator[None]:
    """Make the channel's SCL and SDA low timeouts 10 ms.  No tool writes them, so they are
    written over the wire with the driver unbound; the shipped values come back at teardown."""
    with i2c_configuration_changed(bound_location, scl_timeout_ms=10, sda_timeout_ms=10):
        yield


@pytest.fixture
def no_arbitration_retries(bound_location: UsbLocation) -> Iterator[None]:
    """Make the channel's ARBITRATION_RETRIES 0, in the same way as ``short_bus_timeouts``."""
    with i2c_configuration_changed(bound_location, arbitration_retries=0):
        yield


@pytest.fixture
def memory(i2c_settings: I2cSettings) -> I2cDevice:
    """Only a scratch EEPROM may be overwritten. A FRU also has EEPROM geometry."""
    target = i2c_settings.device(MEMORY_ADDRESS)
    if target is None or target.type != "eeprom":
        pytest.skip(f"the device config lists no scratch EEPROM at {MEMORY_ADDRESS:#04x}")
    return target


@pytest.fixture
def memory_pattern(adapter: int, memory: I2cDevice) -> I2cDevice:
    """The EEPROM, with byte n holding n.

    The pattern is written through the driver with ``i2ctransfer``, one page at a time, so no
    equipment is needed to put it there.  A case that reads it back therefore also relies on the
    write path; the cases about writing check that path themselves (I2CC-003, 009).
    """
    for offset in range(0, len(EEPROM_PATTERN), memory.page_size):
        page = EEPROM_PATTERN[offset : offset + memory.page_size]
        written = i2ctransfer(
            adapter, write_message(MEMORY_ADDRESS, pointer(memory, offset) + page)
        )
        if not written.succeeded:
            pytest.fail(
                f"the driver could not write the pattern at {offset:#04x}: {written.output}"
            )
        wait_for_write_cycle(adapter, MEMORY_ADDRESS)
    return memory


@pytest.fixture
def eeprom(adapter: int, memory: I2cDevice) -> Iterator[Path]:
    """The nvmem file of the EEPROM, with the at24 driver bound to it (``new_device``)."""
    path = bind_at24(adapter, memory.address)
    yield path
    unbind_at24(adapter, memory.address)


@pytest.fixture
def simulated_i2c_bus(device_simulator: DeviceSimulator) -> Iterator[ControlI2cBus]:
    """Faults and targets of the simulated I2C bus, through the control channel.

    Every fault is released and the targets are back as the device file lists them at teardown.
    Skips on a real Device, which cannot be made to misbehave.
    """
    bus = ControlI2cBus(device_simulator)
    yield bus
    bus.release_all()
