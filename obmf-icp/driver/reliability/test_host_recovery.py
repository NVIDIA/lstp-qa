# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: the Host driver after a reset, a disconnect and a STALL.

Test spec: TS-DRV-RAS-001, 002, 003 (Host driver, requirements RAS-029, 030, 031).
TS-DRV-USB-002 and 005 (RAS-022 and RAS-023 are the same checks) are in ``driver/usb``.
"""

from __future__ import annotations

import pytest
from driver.eeprom import EepromClients
from utils.checks import Checks
from utils.driver import (
    channel_number,
    enable_client_channels,
    function_names,
    i2c_transactions,
    problem_lines,
    reset_usb_port,
    read_through_the_driver,
    requests_after_reset,
)
from utils.linux.clients import Clients
from utils.linux.kernel_log import KernelLog
from utils.linux.sysfs import BIND_WAIT_S, Sysfs, wait_until
from utils.obmf.channel0 import ChannelType
from utils.obmf.i2c_memory import MEMORY_ADDRESS
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

CHANNEL_0 = 0


# TS-DRV-RAS-001  Host reads discovery again after a reset  [Mandatory]
# Covers: RAS-029
# Needs: linux-driver, usb-capture, device-simulator
# Gate: Host driver.
def test_host_reads_discovery_again_after_a_reset(
    bound_location: UsbLocation,
    clients: Clients,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter and a tty. A USB
    #   capture is running. A device-simulator replaces the Device.
    before = clients.list_interfaces()

    with usb_capture as capture:
        # Steps
        # 1. Issue a USB port reset of the Device through the host.
        # 2. Wait for the driver to bind and the interfaces to appear, and list the gpiochip, I2C
        #    adapter and tty. Read one GPIO line, which is the first request on a channel other
        #    than Channel 0.
        reset_usb_port(bound_location)
        #    A Device that boots with a channel disabled registers no interface for it, as after
        #    a connect: enable them first (nothing happens when they are all there).
        enable_client_channels(bound_location)
        after = clients.list_interfaces()
        first_read = clients.read_gpio_line(clients.line_for_reads())

    # 3. From the capture, list the requests from the reset to the first request on any channel
    #    other than Channel 0.
    requests = requests_after_reset(capture)
    channels = [seen.message.channel for seen in requests]

    # Checks
    check.true(
        "RAS-029",
        len(channels) >= 2 and set(channels[:-1]) == {CHANNEL_0} and channels[-1] != CHANNEL_0,
        "Channel 0 reads (OBMF_VER, the channel list) come before the first request elsewhere "
        f"(channels of the requests: {channels}; the gpio read: {first_read.problem or 'ok'})",
    )
    check.equal("RAS-029", after, before, "the gpiochip, I2C adapter and tty after the bind")


# TS-DRV-RAS-002  Host removes interfaces when the Device leaves  [Mandatory]
# Covers: RAS-030
# Needs: linux-driver, device-simulator
# Gate: Host driver.
def test_host_removes_interfaces_when_the_device_leaves(
    bound_location: UsbLocation, clients: Clients, device_simulator: DeviceSimulator, check: Checks
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter and a tty. A
    #   device-simulator replaces the Device.
    sysfs = Sysfs()
    log = KernelLog()

    def interfaces_left() -> tuple[list[str], list[int], list[str]]:
        return (
            sysfs.gpiochips(bound_location),
            sysfs.i2c_adapters(bound_location),
            sysfs.ttys(bound_location),
        )

    # Steps
    # 1. List the gpiochip, I2C adapter and tty of the Device. Mark the kernel log.
    before = clients.list_interfaces()
    functions = function_names(bound_location, sysfs)
    mark = log.mark()

    # 2. Disconnect the Device with the simulator, so that it stays off the bus. Wait for the
    #    driver to unbind. (Without "stay" the Device is plugged in again at once, and the
    #    lists below would show the driver in the middle of its next discovery.)
    device_simulator.disconnect(stay=True)
    try:
        unbound = wait_until(lambda: not sysfs.driver_is_bound(bound_location), BIND_WAIT_S)

        # 3. Wait for the driver to remove its interfaces (the kernel unregisters the gpiochip,
        #    the adapter and the tty after the driver has unbound), then list what is left, and
        #    read the kernel log.
        wait_until(lambda: interfaces_left() == ([], [], []), BIND_WAIT_S)
        left_behind = interfaces_left()
        log_problems = problem_lines(log.since(mark), bound_location, functions)
    finally:
        # Whatever went wrong above, the Device goes back on the bus: it is the only place where
        # the simulator is left off it, and every later test needs it.
        device_simulator.connect()

    # 4. Connect the Device again, which boots with its I2C Controller and UART disabled as at
    #    the start, so enable them as the Setup did, and list the interfaces.
    rebound = wait_until(lambda: sysfs.driver_is_bound(bound_location), BIND_WAIT_S)
    after = None  # not listed when the driver did not bind again
    if rebound:
        enable_client_channels(bound_location, sysfs)
        after = clients.list_interfaces()

    # Checks
    check.true("RAS-030", unbound, "the driver unbinds after the Device leaves")
    check.equal(
        "RAS-030",
        left_behind,
        ([], [], []),
        "(gpiochips, I2C adapters, ttys) of the Device after the disconnect",
    )
    check.equal("RAS-030", log_problems, [], "oops, warning or error lines in the kernel log")
    check.true("RAS-030", rebound, "the driver binds again after the Device is connected")
    check.equal("RAS-030", after, before, "the interfaces after the Device is connected again")


# TS-DRV-RAS-003  Host recovers without a rebind  [Mandatory]
# Covers: RAS-031
# Needs: linux-driver, usb-capture, device-simulator, gpio-tools, i2c-tools, tty-tools
# Gate: Host driver.
@pytest.mark.known_issue(
    "KI-1",
    reason="the stalled read loses its answer, the driver then holds the channel for it and no "
    "timer ends the hold (BRINGUP.md, 'reply owed'), so the next I2C transfer fails with EBUSY",
)
def test_host_recovers_without_a_rebind(
    bound_location: UsbLocation,
    eeprom_clients: EepromClients,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter and a tty. A USB
    #   capture is running. A device-simulator replaces the Device.
    sysfs = Sysfs()
    line = eeprom_clients.line_for_reads()
    eeprom_clients.memory_pattern_written(b"\x5a" * 8)
    channel = channel_number(bound_location, ChannelType.I2C_CONTROLLER)

    # Steps
    # 1. Note the bound driver and the numbers of the gpiochip, I2C adapter and tty.
    driver_before = sysfs.bound_driver(bound_location)
    interfaces_before = eeprom_clients.list_interfaces()

    # 2. Set the simulator to STALL Bulk IN on the next request. Through the driver issue one
    #    read.
    with usb_capture as capture:
        device_simulator.stall_bulk_in()
        stalled = read_through_the_driver(bound_location)

        # 3. Issue a libgpiod read, an I2C transfer and a tty write. Note the bound driver and
        #    the numbers again.
        gpio = eeprom_clients.read_gpio_line(line)
        i2c = eeprom_clients.read_memory(0, 8)
        tty = eeprom_clients.tty_loopback(b"recover")
    driver_after = sysfs.bound_driver(bound_location)
    interfaces_after = eeprom_clients.list_interfaces()
    requests = i2c_transactions(capture, channel, MEMORY_ADDRESS)

    # Checks
    # KI-1 leaves just the original one-byte read unanswered. The next transfer never leaves
    # the host. A timeout, a failed setup or a wrong reply is not that outcome.
    held = (
        stalled.exit_status == 2
        and not stalled.output
        and len(requests) == 1
        and requests[0].read_length == 1
        and requests[0].status is None
        and i2c.exit_status == 1
        and not i2c.data
    )
    check.true("RAS-031", gpio.succeeded, f"GPIO read: {gpio.problem}")
    check.true("RAS-031", i2c.succeeded, f"I2C transfer: {i2c.problem}", known_issue=held)
    check.true("RAS-031", tty.succeeded, f"tty loopback: {tty.problem}")
    check.equal("RAS-031", driver_after, driver_before, "the bound driver before and after")
    check.equal("RAS-031", interfaces_after, interfaces_before, "gpiochip, I2C adapter, tty")
