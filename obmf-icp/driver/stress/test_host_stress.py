# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, stress: the Host driver under a long run and under bind and hotplug cycles.

Test spec: TS-DRV-STRS-001, 002, 003 (Host driver, requirements STRS-013, 014, 015).
All three are ``# Run: nightly``.
"""

from __future__ import annotations

import time

import pytest
from driver.eeprom import EepromClients
from utils.checks import Checks
from utils.driver import (
    enable_client_channels,
    ensure_driver_bound,
    function_names,
    problem_lines,
    rebind_driver,
)
from utils.linux.clients import Clients, Interfaces
from utils.linux.kernel_log import KernelLog
from utils.linux.root_scripts import run_as_root
from utils.linux.sysfs import Sysfs, wait_until
from utils.params import CYCLE_COUNT
from utils.usb.usb import DeviceSimulator, UsbLocation

BIND_WITHIN_S = 10.0
MODULE_UNLOAD = "/usr/local/sbin/obmf_module_unload"  # removes the function drivers, then obmf
MODULE_RELOAD = "/usr/local/sbin/obmf_module_reload"  # inserts them again; does not build


def interfaces_after_a_request_on_each(clients: Clients) -> tuple[Interfaces, bool]:
    """The interfaces now, and whether one request on each of them succeeded."""
    interfaces = clients.list_interfaces()
    answered = (
        clients.read_gpio_line(clients.line_for_reads()).succeeded
        and clients.read_memory(0, 8).succeeded
        and clients.tty_loopback(b"cycle").succeeded
    )
    return interfaces, answered


# TS-DRV-STRS-001  Driver soak  [Mandatory]
# Covers: STRS-013
# Needs: linux-driver, gpio-tools, i2c-tools, tty-tools
# Run: nightly
# Gate: Host driver.
@pytest.mark.slow
def test_driver_soak(
    bound_location: UsbLocation,
    eeprom_clients: EepromClients,
    soak_duration_s: float,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back.
    log = KernelLog()

    # Steps
    # 1. Mark the kernel log. Write a known pattern to the EEPROM.
    mark = log.mark()
    eeprom_clients.memory_pattern_written(bytes(range(32)))

    # 2. For SOAK_DURATION, run in parallel: libgpiod reads on the gpiochip, I2C reads of the
    #    EEPROM, and tty writes read back through the loopback.
    failed_calls = eeprom_clients.soak(soak_duration_s)

    # 3. Read the kernel log since the mark and compare the data read with the data written.
    problems = problem_lines(log.since(mark), bound_location)

    # Checks
    # ``soak`` lists a call that failed and a call that read data different from the data written.
    check.equal("STRS-013", failed_calls, [], "client calls that failed or read wrong data")
    check.equal("STRS-013", problems, [], "warnings, errors or oopses in the kernel log")


# TS-DRV-STRS-002  Driver rebind cycling  [Mandatory]
# Covers: STRS-014
# Needs: linux-driver, gpio-tools, i2c-tools, tty-tools
# Run: nightly
# Gate: Host driver.
@pytest.mark.slow
def test_driver_rebind_cycling(bound_location: UsbLocation, clients: Clients, check: Checks):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back.
    log = KernelLog()
    mark = log.mark()

    # Steps
    # 1. List the gpiochip lines, the I2C adapter and the tty as the first pass.
    first_pass = clients.list_interfaces()
    functions = function_names(bound_location)
    cycles_that_differ: list[int] = []
    cycles_without_answer: list[int] = []

    # 2. For CYCLE_COUNT cycles unbind the driver and bind it again. Wait for discovery, list the
    #    interfaces and issue one request on each.
    for cycle in range(CYCLE_COUNT):
        rebind_driver(bound_location)
        functions.update(function_names(bound_location))
        interfaces, answered = interfaces_after_a_request_on_each(clients)
        if interfaces != first_pass:
            cycles_that_differ.append(cycle)
        if not answered:
            cycles_without_answer.append(cycle)

    # 3. Read the kernel log since the start. Remove the driver modules, then insert them again.
    problems = problem_lines(log.since(mark), bound_location, functions)
    removal = run_as_root(MODULE_UNLOAD)

    # The modules go back in, whatever the removal did, so the tests after this one find the
    # driver.  A reload that fails is a result below, so that it does not hide the other checks.
    reload = run_as_root(MODULE_RELOAD)
    try:
        ensure_driver_bound(bound_location)
        bind_problem = ""
    except (Exception, pytest.fail.Exception) as error:  # reported by the check below
        bind_problem = str(error)

    # Checks
    check.equal("STRS-014", cycles_that_differ, [], "cycles whose interfaces or line names differ")
    check.equal("STRS-014", cycles_without_answer, [], "cycles where a request failed")
    check.equal("STRS-014", problems, [], "warnings or errors in the kernel log")
    check.equal(
        "STRS-014", removal.returncode, 0, f"module unload exit status ({removal.stderr.strip()})"
    )
    check.equal(
        "STRS-014", reload.returncode, 0, f"module reload exit status ({reload.stderr.strip()})"
    )
    check.equal("STRS-014", bind_problem, "", "driver bound again after the reload")


# TS-DRV-STRS-003  Driver hotplug cycling  [Mandatory]
# Covers: STRS-015
# Needs: linux-driver, device-simulator, power-cycle
# Run: nightly
# Gate: Host driver.
@pytest.mark.slow
def test_driver_hotplug_cycling(
    bound_location: UsbLocation, clients: Clients, device_simulator: DeviceSimulator, check: Checks
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back. A device-simulator replaces the Device (a bench that can
    #   power the port off and on uses that instead).
    sysfs = Sysfs()
    log = KernelLog()

    # Steps
    # 1. List the interfaces as the first pass. Mark the kernel log.
    first_pass = clients.list_interfaces()
    functions = function_names(bound_location)
    mark = log.mark()
    seconds_to_bind: list[float] = []
    cycles_that_differ: list[int] = []

    # 2. For CYCLE_COUNT cycles disconnect the Device, wait for the driver to let go of it, and
    #    connect it again. In some cycles disconnect while a request is outstanding.
    cycles_that_stayed_bound: list[int] = []
    for cycle in range(CYCLE_COUNT):
        if cycle % 2 == 1:
            clients.start_memory_read(0, 8)  # left outstanding on purpose
        device_simulator.disconnect(stay=True)
        try:
            if not wait_until(lambda: not sysfs.driver_is_bound(bound_location), BIND_WITHIN_S):
                cycles_that_stayed_bound.append(cycle)
        finally:
            device_simulator.connect()  # the Device is never left off the bus
        started = time.monotonic()

        # 3. After each reconnect wait for the bind, enable the channels the Device boots
        #    without, and list the interfaces. Read the kernel log since the mark.
        sysfs.wait_for_functions(bound_location, BIND_WITHIN_S * 2)
        seconds_to_bind.append(time.monotonic() - started)
        enable_client_channels(bound_location, sysfs)
        functions.update(function_names(bound_location, sysfs))
        if clients.list_interfaces() != first_pass:
            cycles_that_differ.append(cycle)
    problems = problem_lines(log.since(mark), bound_location, functions)

    # Checks
    check.at_most(
        "STRS-015", max(seconds_to_bind), BIND_WITHIN_S, "the longest time to the bind, s"
    )
    check.equal("STRS-015", cycles_that_stayed_bound, [], "cycles where the driver did not let go")
    check.equal("STRS-015", cycles_that_differ, [], "cycles whose interfaces differ")
    check.equal("STRS-015", problems, [], "oopses, warnings or errors in the kernel log")
