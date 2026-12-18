# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: several Linux clients use the Device at the same time.

Test spec: TS-DRV-MLTI-001, 002, 003, 004, 005, 006 (requirements MLTI-001, 003, 007, 011, 012,
013).

The cases that need the Device to hold a response (002, 003, 004) use the device-simulator: a real
Device cannot be told to answer late.  They check the Host driver, so what they look at is the
USB capture and the clients' results, not the Device.  Cases 001, 005 and 006 run on a real Device
too, and check what a Linux user sees.
"""

from __future__ import annotations

import time

from driver.eeprom import EepromClients
from utils.capture_waits import wait_for_host_requests
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.driver import channel_number, driver_log, traffic
from utils.linux.clients import Clients
from utils.linux.kernel_log import KernelLog
from utils.obmf.channel0 import ChannelType
from utils.params import ROUND_COUNT
from utils.stimulus import PinDriver
from utils.usb.usb import DeviceSimulator, UsbCapture, UsbLocation

PATTERN = bytes(range(16))
MEMORY_OFFSET = 0
LOOP_TIMEOUT_S = 600.0
TTY_BLOCKED_WRITE_BYTES = 64 * 1024
KNOWN_LEVEL = 1
HELD_FOR_S = 2.0
HEAD_START_S = 0.1
# Shorter than the driver's wait for an I2C response (1000 ms, then it gives up on the request)
WAIT_BELOW_TIMEOUT_S = 0.8


# TS-DRV-MLTI-001  Concurrent mixed channels through Linux  [Mandatory]
# Covers: MLTI-001
# Needs: linux-driver, gpio-tools, i2c-tools, tty-tools, pin-driver
def test_concurrent_mixed_channels_through_linux(
    eeprom_clients: EepromClients, device: DeviceConfig, pin_driver: PinDriver, check: Checks
):
    # Setup
    #   The OBMF-ICP driver is bound to the interface and has registered a gpiochip, an I2C
    #   adapter with an EEPROM and a tty. The UART is looped back.
    pin, line = eeprom_clients.driven_input(device)
    pin_driver.set_level(pin, KNOWN_LEVEL)
    before = eeprom_clients.image()

    # Steps
    # 1. Write a known pattern to an EEPROM cell through the nvmem file.
    eeprom_clients.write_nvmem_pattern(PATTERN)
    shadow = PATTERN + before[len(PATTERN) :]

    # 2. Start three loops at the same time for ROUND_COUNT rounds: gpioget of a driven pin,
    #    i2ctransfer that reads the cell, and a tty write of 16 characters read back through the
    #    loopback.
    gpio_loop, i2c_loop, tty_loop = eeprom_clients.start_each_in_parallel(
        ROUND_COUNT, line=line, level=KNOWN_LEVEL
    )
    results = {
        "gpioget": gpio_loop.wait(LOOP_TIMEOUT_S),
        "i2ctransfer": i2c_loop.wait(LOOP_TIMEOUT_S),
        "tty": tty_loop.wait(LOOP_TIMEOUT_S),
    }

    # 3. Read the whole EEPROM and read each loop's results.
    eeprom = eeprom_clients.image()

    # Checks
    for name, result in results.items():
        check.true(
            "MLTI-001", result.succeeded, f"every round of the {name} loop: {result.problem}"
        )
    check.equal("MLTI-001", eeprom, shadow, "the whole EEPROM after the last round")


# TS-DRV-MLTI-002  Host serves other channels while one waits  [Mandatory]
# Covers: MLTI-011
# Needs: linux-driver, usb-capture, device-simulator, gpio-tools, i2c-tools, tty-tools
# Gate: Host driver.
def test_host_serves_other_channels_while_one_waits(
    bound_location: UsbLocation,
    eeprom_clients: EepromClients,
    device: DeviceConfig,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back. A device-simulator replaces the Device and a USB capture is
    #   running.
    _, line = eeprom_clients.driven_input(device)
    eeprom_clients.memory_pattern_written(PATTERN)
    log_mark = KernelLog().mark()

    with usb_capture as capture:
        # Steps
        # 1. Set the simulator to delay the responses of the I2C Controller channel by 0.8 s,
        #    which is less than the driver waits. Start an I2C read through the driver.
        device_simulator.delay_channel(ChannelType.I2C_CONTROLLER, WAIT_BELOW_TIMEOUT_S)
        i2c_read = eeprom_clients.start_memory_read(MEMORY_OFFSET, len(PATTERN))

        # 2. While it waits, read a GPIO line with gpioget and write 16 characters to the tty.
        gpio_result = eeprom_clients.read_gpio_line(line)
        tty_result = eeprom_clients.tty_write(PATTERN)

        # 3. Wait for the delayed response. Read the result of each request and list the requests
        #    in the capture with their times.
        i2c_result = i2c_read.wait(WAIT_BELOW_TIMEOUT_S + 5)

    # Checks
    i2c_number = channel_number(bound_location, ChannelType.I2C_CONTROLLER)
    others = {
        channel_number(bound_location, ChannelType.GPIO),
        channel_number(bound_location, ChannelType.SERIAL),
    }
    seen = traffic(capture)
    held_response_at = next(
        (
            item.time_s
            for item in seen
            if item.message.channel == i2c_number and item.device_response
        ),
        None,
    )
    other_requests_at = [
        item.time_s for item in seen if item.message.channel in others and item.host_request
    ]
    check.true("MLTI-011", held_response_at is not None, "the capture holds the I2C response")
    check.true(
        "MLTI-011",
        held_response_at is not None
        and {item.message.channel for item in seen if item.host_request} >= others
        and max(other_requests_at) < held_response_at,
        "the GPIO and Serial requests are on Bulk OUT before the held response arrives",
    )
    # Not sampled with `is_blocked()` after the two calls: that would depend on how long they
    # took. The finish times say whether the other clients were served before the read returned.
    still_waiting = max(gpio_result.finished_s, tty_result.finished_s) < i2c_result.finished_s
    problems = [
        f"{name}: {result.problem}"
        for name, result in (("gpio", gpio_result), ("tty", tty_result), ("i2c", i2c_result))
        if not result.succeeded
    ]
    check.true(
        "MLTI-011",
        not problems and still_waiting,
        "the GPIO and Serial clients completed with status 0x00 before the I2C read, which waited "
        f"and then did (others finished first: {still_waiting}; failed: {problems or 'none'}; "
        f"driver log: {driver_log(bound_location, since=log_mark)})",
    )


# TS-DRV-MLTI-003  Host matches responses to channels  [Mandatory]
# Covers: MLTI-012
# Needs: linux-driver, device-simulator, gpio-tools, i2c-tools, pin-driver
# Gate: Host driver.
def test_host_matches_responses_to_channels(
    eeprom_clients: EepromClients,
    device: DeviceConfig,
    pin_driver: PinDriver,
    device_simulator: DeviceSimulator,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back. A device-simulator replaces the Device.
    pin, line = eeprom_clients.driven_input(device)
    pin_driver.set_level(pin, KNOWN_LEVEL)
    eeprom_clients.memory_pattern_written(PATTERN)

    # Steps
    # 1. Delay I2C long enough for GPIO to finish first, but not past the driver's timeout.
    device_simulator.delay_channel(ChannelType.I2C_CONTROLLER, WAIT_BELOW_TIMEOUT_S)

    # 2. Start an I2C read of a known cell, then 100 ms later a gpioget of a known level.
    i2c_read = eeprom_clients.start_memory_read(MEMORY_OFFSET, len(PATTERN))
    time.sleep(HEAD_START_S)
    gpio_read = eeprom_clients.read_gpio_line(line)

    # 3. Read the time and result of each request at the driver's upper interface.
    i2c_result = i2c_read.wait(WAIT_BELOW_TIMEOUT_S + 5)

    # Checks
    check.true("MLTI-012", i2c_result.succeeded, f"I2C read: {i2c_result.problem}")
    check.true("MLTI-012", gpio_read.succeeded, f"GPIO read: {gpio_read.problem}")
    check.true(
        "MLTI-012",
        gpio_read.finished_s < i2c_result.finished_s,
        "the gpioget result arrives before the I2C result",
    )
    check.equal(
        "MLTI-012",
        (gpio_read.data, i2c_result.data),
        (str(KNOWN_LEVEL).encode(), PATTERN),
        "(gpioget level, I2C data): each client got its own channel's data, once",
    )


# TS-DRV-MLTI-004  Host keeps one request per channel  [Mandatory]
# Covers: MLTI-013
# Needs: linux-driver, usb-capture, device-simulator, gpio-tools, i2c-tools, tty-tools
# Gate: Host driver.
def test_host_keeps_one_request_per_channel(
    bound_location: UsbLocation,
    clients: Clients,
    usb_capture: UsbCapture,
    device_simulator: DeviceSimulator,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back. A device-simulator replaces the Device and a USB capture is
    #   running.
    channel_types = {
        "i2c": ChannelType.I2C_CONTROLLER,
        "gpio": ChannelType.GPIO,
        "tty": ChannelType.SERIAL,
    }
    requests_in_flight: dict[str, int] = {}
    client_results: dict[str, list[bool]] = {}
    client_problems: list[str] = []

    for channel, channel_type in channel_types.items():
        with usb_capture as capture:
            # Steps
            # 1. Set the simulator to hold back the next response of the channel.
            device_simulator.hold_response(channel_type)

            # 2. Start two clients on the channel at the same time: two i2ctransfer reads, two
            #    gpioget reads of one chip, or two tty writes.
            number = channel_number(bound_location, channel_type)
            jobs = clients.start_two_at_once(channel)
            #    The first request is on Bulk OUT once a client has started; the pause that
            #    follows is the time a second request, if the driver wrongly sent one, needs.
            wait_for_host_requests(capture, number, 1)
            time.sleep(HEAD_START_S)

            # 3. Release the response. Read the result of every client request, and list the
            #    messages of the channel in the capture.
            device_simulator.release_responses()
            results = [job.wait(HELD_FOR_S + 5) for job in jobs]
            seen = [item for item in traffic(capture) if item.message.channel == number]

        first_response = next((item.time_s for item in seen if item.device_response), None)
        if first_response is None:
            client_problems.append(f"{channel}: no response in the capture")
            requests_in_flight[channel] = -1  # not a count: the check below reports it
        else:
            requests_in_flight[channel] = sum(
                1 for item in seen if item.host_request and item.time_s < first_response
            )
        client_results[channel] = [result.succeeded for result in results]
        client_problems += [f"{channel}: {r.problem}" for r in results if r.problem]

    # Checks
    check.equal(
        "MLTI-013",
        requests_in_flight,
        {"i2c": 1, "gpio": 1, "tty": 1},
        "requests of the held channel on Bulk OUT before its response arrived",
    )
    check.equal(
        "MLTI-013",
        client_results,
        {"i2c": [True, True], "gpio": [True, True], "tty": [True, True]},
        f"result of each client request, in each of the three runs (problems: {client_problems})",
    )
