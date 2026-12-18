# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: what the Host driver never does to a Device's lock, persistence or inputs.

Test spec: TS-DRV-SEC-001, 002, 003 (Host driver, requirements SEC-016, 017, 019).
TS-DRV-SEC-004 (SEC-018) is in ``driver/mmio/test_driver_mmio_privilege.py``, which has the MMIO
Setup.
"""

from __future__ import annotations

from driver.eeprom import EepromClients
from utils.checks import Checks
from utils.driver import (
    driver_log,
    enable_client_channels,
    ensure_driver_bound,
    exercise_every_channel,
    lock_or_commit_writes,
    persist_on_apply_writes,
    problem_lines,
    rebind_driver,
    reset_usb_port,
    wire_link,
)
from utils.gpio.lines import DriverPins
from utils.linux.clients import Clients
from utils.linux.kernel_log import KernelLog
from utils.obmf.channel0 import read_channel_list
from utils.obmf.configuration import read_channel_state, read_configuration
from utils.obmf.discovery import read_config_status
from utils.stimulus import PowerSwitch
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

MALFORMED_KINDS = ("wrong-size", "unlisted-channel", "unsolicited")
# What the driver's log line for each discarded message says (obmf-core.c: obmf_core_rx and
# obmf_rx_response)
DISCARD_WORDS = ("malformed message", "unknown channel", "late response")


def lock_state(location: UsbLocation) -> tuple[int, tuple[bool, ...]]:
    """CONFIG_STATUS and the CONFIGURATION_LOCKED bit of every channel, read on the wire."""
    with wire_link(location) as link:
        channels = read_channel_list(link)
        locks = tuple(
            read_channel_state(link, channel).configuration_locked for channel in channels
        )
        return read_config_status(link), locks


def configurations(location: UsbLocation) -> dict[int, bytes]:
    """CONFIGURATION_DATA of every channel, read on the wire."""
    with wire_link(location) as link:
        return {
            channel.number: read_configuration(link, channel) for channel in read_channel_list(link)
        }


# TS-DRV-SEC-001  Host leaves lock and commit bits alone  [Mandatory]
# Covers: SEC-016
# Needs: linux-driver, usb-capture, gpio-tools, i2c-tools, tty-tools
# Gate: Host driver.
def test_host_leaves_lock_and_commit_bits_alone(
    bound_location: UsbLocation, pins: DriverPins, usb_capture: UsbCapture, check: Checks
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter and a tty. A USB
    #   capture is running.

    # Steps
    # 1. Read CONFIG_STATUS and the lock bits of every channel.
    before = lock_state(bound_location)
    enable_client_channels(bound_location)

    # 2. Exercise every channel interface: read and change a GPIO line, run an I2C transfer,
    #    write the tty, unbind and bind the driver, and issue a USB port reset.
    with usb_capture as capture:
        exercise_every_channel(bound_location, pins)
        rebind_driver(bound_location)
        reset_usb_port(bound_location)

    # 3. List every Channel 0 write in the capture. Read CONFIG_STATUS and the lock bits again.
    writes = lock_or_commit_writes(capture)
    after = lock_state(bound_location)

    # Checks
    check.equal("SEC-016", len(writes), 0, "Channel 0 writes that set a lock request or commit bit")
    check.equal("SEC-016", after, before, "(CONFIG_STATUS, lock bits) before and after")


# TS-DRV-SEC-002  Host never persists a runtime change  [Mandatory]
# Covers: SEC-017
# Needs: linux-driver, usb-capture, tty-tools, i2c-tools, power-cycle
# Gate: Host driver.
def test_host_never_persists_a_runtime_change(
    bound_location: UsbLocation,
    clients: Clients,
    usb_capture: UsbCapture,
    power_switch: PowerSwitch,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter and a tty. A USB
    #   capture is running. The bench can power cycle the Device.

    # Steps
    # 1. Read every channel's CONFIGURATION_DATA on the wire as the baseline.
    baseline = configurations(bound_location)
    ensure_driver_bound(bound_location)

    # 2. Change the Serial setting with stty, change the I2C bus speed, then unbind and bind the
    #    driver.
    with usb_capture as capture:
        clients.change_runtime_settings()
        rebind_driver(bound_location)

    # 3. List every CONFIG_CONTROL write in the capture. Power cycle the Device and read every
    #    channel's CONFIGURATION_DATA.
    persisting_writes = persist_on_apply_writes(capture)
    power_switch.cycle()
    after = configurations(bound_location)

    # Checks
    check.equal("SEC-017", len(persisting_writes), 0, "CONFIG_CONTROL writes with bit 1 set")
    check.equal("SEC-017", after, baseline, "CONFIGURATION_DATA after the power cycle")


# TS-DRV-SEC-003  Host discards a malformed response  [Mandatory]
# Covers: SEC-019
# Needs: linux-driver, usb-capture, device-simulator, gpio-tools, i2c-tools, tty-tools
# Gate: Host driver.
def test_host_discards_a_malformed_response(
    bound_location: UsbLocation,
    eeprom_clients: EepromClients,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter and a tty. A USB
    #   capture is running. A device-simulator replaces the Device.
    log = KernelLog()
    mark = log.mark()
    line = eeprom_clients.line_for_reads()
    eeprom_clients.memory_pattern_written(bytes(range(8)))
    request_failures: list[str] = []
    discards_logged: dict[str, int] = {}

    for kind in MALFORMED_KINDS:
        kind_mark = log.mark()
        # Steps
        # 1. Set the simulator to send, in turn, a response with a Size 2 bytes too large, a
        #    response from a channel number that is not listed, and a response to no request.
        device_simulator.send_malformed_response(kind)

        # 2. After each message issue one request on each exposed channel through the driver.
        results = {
            "gpio": eeprom_clients.read_gpio_line(line),
            "i2c": eeprom_clients.read_memory(0, 8),
            "tty": eeprom_clients.tty_loopback(b"after " + kind.encode()),
        }
        request_failures += [
            f"after {kind}: {name}: {result.problem}"
            for name, result in results.items()
            if not result.succeeded
        ]
        discards_logged[kind] = sum(
            any(word in entry.lower() for word in DISCARD_WORDS)
            for entry in driver_log(bound_location, log, since=kind_mark)
        )

    # 3. Read the driver log.
    lines = log.since(mark)
    problems = [
        entry
        for entry in problem_lines(lines, bound_location)
        if not any(word in entry.lower() for word in DISCARD_WORDS)
    ]

    # Checks
    check.equal("SEC-019", request_failures, [], "client requests that failed after a bad response")
    check.equal(
        "SEC-019",
        discards_logged,
        dict.fromkeys(MALFORMED_KINDS, 1),
        "driver log entries about the discarded message, for each message sent",
    )
    check.equal("SEC-019", problems, [], "warnings with a stack trace, oopses or errors in the log")
