# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: the configuration rules that bind the Host driver.

Test spec: TS-DRV-CFG-001, 002 (requirements CFG-062, CFG-046).

The simulator stands in for the Device and can misbehave on request; the capture shows what the
driver put on the wire.  Both cases are marked as known issues: the driver writes no
configuration (KI-6) and starts no I2C recovery (KI-3), so there is nothing to see yet.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.driver import (
    change_one_gpio_line,
    channel0_writes,
    channel0_writes_after,
    configuration_data_writes,
    control_accesses,
    discovery_layout,
    ensure_channel_enabled,
    i2c_statuses_for,
    start_i2c_bus_recovery,
)
from utils.gpio.lines import DriverPins
from utils.obmf.channel0 import I2C_SCL_OVERRIDE_ENABLE, I2C_TRIGGER_BUS_RECOVERY, ChannelType
from utils.obmf.i2c import BUS_BUSY
from utils.obmf.i2c_memory import MEMORY_ADDRESS
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

CHANNEL_RESET = 1 << 1  # CHANNEL_CONTROL bit 1


# TS-DRV-CFG-001  Host restarts an interrupted configuration sequence  [Mandatory when present]
# Covers: CFG-062
# Needs: linux-driver, usb-capture, device-simulator
# Gate: the Host driver (Option: Host driver).
@pytest.mark.known_issue("KI-6", reason="the Host writes no GPIO configuration")
def test_host_restarts_an_interrupted_configuration_sequence(
    bound_location: UsbLocation,
    pins: DriverPins,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface (fixture `bound_location`).
    #   The simulator offers a GPIO channel whose configuration needs two writes to
    #   CONFIGURATION_DATA.
    ensure_channel_enabled(bound_location, ChannelType.GPIO, "gpio")
    layout = discovery_layout(bound_location, usb_capture, ChannelType.GPIO)

    with usb_capture as capture:
        # Steps
        # 1. Make the simulator fail the second write to the CONFIGURATION_DATA of the GPIO
        #    channel with a USB transfer error.
        device_simulator.fail_configuration_data_write(ChannelType.GPIO, write_number=2)

        # 2. Through the driver, change the configuration of one GPIO line.
        change_one_gpio_line(bound_location, pins.c)

    # 3. From the capture, list every Channel 0 write after the failed write, in order.
    sequence = configuration_data_writes(capture, ChannelType.GPIO, layout)
    #    A driver that wrote nothing after the failure is the failure this case looks for: it is
    #    reported as a check, not as an IndexError.
    check.true(
        "CFG-062",
        len(sequence) >= 2,
        "the driver wrote CONFIGURATION_DATA at least twice",
        known_issue=not channel0_writes(capture),
    )
    if len(sequence) < 2:
        return
    first_write_of_sequence = sequence[0]
    after_failure = channel0_writes_after(capture, failed_write=sequence[1], layout=layout)
    check.true("CFG-062", bool(after_failure), "the driver wrote to Channel 0 after the failure")
    if not after_failure:
        return
    next_write = after_failure[0]

    # Checks
    repeats_first_write = next_write == first_write_of_sequence
    resets_channel = (
        next_write.is_channel_control_write
        and bool(next_write.data)
        and bool(next_write.data[0] & CHANNEL_RESET)
    )
    check.true(
        "CFG-062",
        repeats_first_write or resets_channel,
        "the first Channel 0 write after the failed write repeats the first write of the "
        "sequence, or writes CHANNEL_CONTROL with CHANNEL_RESET = 1",
    )


# TS-DRV-CFG-002  Host updates control bits by read-modify-write  [Recommended]
# Covers: CFG-046
# Needs: linux-driver, usb-capture, device-simulator
# Gate: the Host driver (Option: Host driver).
@pytest.mark.known_issue("KI-3", reason="no automatic or user-triggered I2C bus recovery")
def test_host_updates_control_bits_by_read_modify_write(
    bound_location: UsbLocation,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface (fixture `bound_location`).
    #   The simulator offers an I2C controller channel that supports bus recovery, and its
    #   CHANNEL_SPECIFIC_CONTROL has SCL_OVERRIDE_ENABLE (bit 6) set.
    ensure_channel_enabled(bound_location, ChannelType.I2C_CONTROLLER, "i2c")
    layout = discovery_layout(bound_location, usb_capture, ChannelType.I2C_CONTROLLER)
    controller = next(slot for slot in layout if slot.type == ChannelType.I2C_CONTROLLER)
    device_simulator.set_channel_specific_control(
        ChannelType.I2C_CONTROLLER, I2C_SCL_OVERRIDE_ENABLE
    )

    with usb_capture as capture:
        # Steps
        # 1. Through the driver, start an I2C bus recovery on the channel, which sets
        #    TRIGGER_BUS_RECOVERY (bit 2).
        start_i2c_bus_recovery(bound_location)

    # 2. From the capture, list every access to CHANNEL_SPECIFIC_CONTROL of the channel, in order.
    accesses = control_accesses(capture, ChannelType.I2C_CONTROLLER, layout)
    writes = [access for access in accesses if access.is_write]
    statuses = i2c_statuses_for(capture, controller.number, MEMORY_ADDRESS)

    # Checks
    check.true("CFG-046", BUS_BUSY in statuses, f"the overridden bus reported Busy: {statuses}")
    check.true(
        "CFG-046",
        bool(writes),
        "the driver wrote CHANNEL_SPECIFIC_CONTROL",
        known_issue=statuses == [BUS_BUSY] and not channel0_writes(capture),
    )
    for write in writes:
        read_before = write.read_before  # None when no read came before this write
        check.true("CFG-046", read_before is not None, "a read of the byte comes before the write")
        if read_before is not None:
            check.equal(
                "CFG-046",
                write.value & ~I2C_TRIGGER_BUS_RECOVERY,
                read_before.value & ~I2C_TRIGGER_BUS_RECOVERY,
                "the bits written, except TRIGGER_BUS_RECOVERY, against the bits read",
            )
            check.true(
                "CFG-046",
                bool(write.value & I2C_TRIGGER_BUS_RECOVERY),
                "TRIGGER_BUS_RECOVERY is 1 in the write",
            )
