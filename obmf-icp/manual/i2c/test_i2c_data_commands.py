# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: Read, Write, Write-Read, size bounds and the EEPROM.

Test spec: TS-WIRE-I2CC-007, 008, 009, 010, 011, 017, 018, 019, 025, 045, 046, 051.

Commands (Table 26, Errata 1): 0 Read, 1 Write, 2 Block Write Read, 3 Write-Read.  The request
header is 4 bytes (command, address, Read Length), so the largest write field is
MAX_REQUEST_PAYLOAD_SIZE less 4 and the largest Read Length is MAX_RESPONSE_PAYLOAD_SIZE less 4.

The memory target at 0x50 is an EEPROM: after a write it does not answer its address until the
write cycle ends.  ``write_memory`` and ``wait_for_write_cycle`` take care of that, so a test
shows the stimulus of the case and waits only where the case does.

Only the cases that need equipment are here.
The others are in ``wire/i2c/test_i2c_data_commands.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cDevice
from utils.obmf.i2c import (
    I2C_READ,
    I2cControllerChannel,
    i2c_read,
    i2c_write,
    i2c_write_read,
    send_i2c,
)
from utils.obmf.i2c_memory import (
    EEPROM_PATTERN,
    MEMORY_ADDRESS,
    bus_read,
    bus_write,
    bus_write_read,
    last_transfer_on_bus,
    max_read_length,
    max_write_length,
    pattern_of,
    point_at,
    read_memory,
    wait_for_write_cycle,
)
from utils.obmf.messages import Status
from utils.obmf.registers import read_channel_limits
from utils.stimulus import I2cAnalyser
from utils.usb.usb import WireInterface


# TS-WIRE-I2CC-007  Read returns the target's bytes  [Mandatory when present]
# Covers: I2CC-002, I2CC-024
# Run: manual
# Needs: usb-host, i2c-analyser
def test_read_returns_the_targets_bytes(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).

    for length in (1, 2, 16, 100):
        # Steps
        # 1. Send command 1 to 0x50 with write data 00, which sets the target's pointer to 0.
        point_at(link, i2c, memory, 0)

        # 2. Send command 0 to 0x50 with Read Length 1, 2, 16 and 100, one request each,
        #    setting the pointer to 0 before each.
        i2c_analyser.clear()
        read = i2c_read(link, i2c, MEMORY_ADDRESS, length)
        on_bus = last_transfer_on_bus(i2c_analyser)

        # Checks
        expected = EEPROM_PATTERN[:length]
        where = f"Read Length {length}"
        check.equal("I2CC-002", read.status, Status.SUCCESS, f"status, {where}")
        check.equal("I2CC-002", read.command_byte, 0, f"command, {where}")
        check.equal("I2CC-002", read.read_length, length, f"Read Length of the response, {where}")
        check.equal("I2CC-002", read.data, expected, f"read data, {where}")
        check.equal("I2CC-002", on_bus, bus_read(MEMORY_ADDRESS, expected), f"bus, {where}")
        check.equal(
            "I2CC-024", read.read_length, len(read.data), f"Read Length against data, {where}"
        )


# TS-WIRE-I2CC-008  Write stores the bytes  [Mandatory when present]
# Covers: I2CC-003
# Run: manual
# Needs: usb-host, i2c-analyser
def test_write_stores_the_bytes(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).

    # Steps
    # 1. Send command 1 to 0x50 with Read Length 0 and write data 10 DE AD BE EF.
    data = bytes([0x10, 0xDE, 0xAD, 0xBE, 0xEF])
    i2c_analyser.clear()
    written = i2c_write(link, i2c, MEMORY_ADDRESS, data)
    on_bus = last_transfer_on_bus(i2c_analyser)

    # 2. Wait for the write cycle. Read 4 bytes from pointer 0x10 with command 3.
    wait_for_write_cycle(link, i2c, memory)
    held = read_memory(link, i2c, memory, 0x10, 4)

    # Checks
    check.equal("I2CC-003", written.payload, bytes([1, 0, 0, 0]), "response payload")
    check.equal(
        "I2CC-003", held, bytes([0xDE, 0xAD, 0xBE, 0xEF]), "bytes the target holds from 0x10"
    )
    check.equal("I2CC-003", on_bus, bus_write(MEMORY_ADDRESS, data), "bus")


# TS-WIRE-I2CC-009  Write-read returns the bytes at the pointer  [Mandatory when present]
# Covers: I2CC-004
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_write_read_returns_the_bytes_at_the_pointer(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).

    # Steps
    # 1. Send command 3 to 0x50 with write data 20 and Read Length 3.
    i2c_analyser.clear()
    read = i2c_write_read(link, i2c, MEMORY_ADDRESS, bytes([0x20]), 3)
    on_bus = last_transfer_on_bus(i2c_analyser)

    # Checks
    expected = bytes([0x20, 0x21, 0x22])
    check.equal("I2CC-004", read.status, Status.SUCCESS, "status")
    check.equal("I2CC-004", read.command_byte, 3, "command")
    check.equal("I2CC-004", read.data, expected, "read data")
    check.equal("I2CC-004", on_bus, bus_write_read(MEMORY_ADDRESS, bytes([0x20]), expected), "bus")


# TS-WIRE-I2CC-010  Write-read STOP between phases follows bit 7  [Mandatory when present]
# Covers: I2CC-042, I2CC-043
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_write_read_stop_between_phases_follows_bit_7(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    pointer, expected = bytes([0x20]), bytes([0x20, 0x21, 0x22])

    # Steps
    # 1. Send command 3 with bit 7 at 0 to 0x50 with write data 20 and Read Length 3.
    i2c_analyser.clear()
    i2c_write_read(link, i2c, MEMORY_ADDRESS, pointer, 3, no_stop=False)
    bus_with_stop = last_transfer_on_bus(i2c_analyser)

    # 2. Send the same request with bit 7 at 1.
    i2c_analyser.clear()
    i2c_write_read(link, i2c, MEMORY_ADDRESS, pointer, 3, no_stop=True)
    bus_with_repeated_start = last_transfer_on_bus(i2c_analyser)

    # Checks
    check.equal(
        "I2CC-042",
        bus_with_stop,
        bus_write_read(MEMORY_ADDRESS, pointer, expected, repeated_start=False),
        "bus with bit 7 at 0",
    )
    check.equal(
        "I2CC-043",
        bus_with_repeated_start,
        bus_write_read(MEMORY_ADDRESS, pointer, expected, repeated_start=True),
        "bus with bit 7 at 1",
    )


# TS-WIRE-I2CC-018  Request and response size bounds  [Mandatory when present]
# Covers: I2CC-011, I2CC-058
# Run: manual
# Needs: usb-host, i2c-analyser
def test_request_and_response_size_bounds(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    #   M is MAX_REQUEST_PAYLOAD_SIZE and R is MAX_RESPONSE_PAYLOAD_SIZE of the channel.
    limits = read_channel_limits(link, i2c)
    largest_write, largest_read = max_write_length(link, i2c), max_read_length(link, i2c)

    # Steps
    # 1. Send command 1 to 0x50 with M - 4 write bytes, then with M - 3 write bytes.
    #    The header takes 4 bytes of the request.  The first byte is the pointer, 0.
    fits = bytes([0]) + pattern_of(largest_write - 1)
    i2c_analyser.clear()
    write_that_fits = i2c_write(link, i2c, MEMORY_ADDRESS, fits)
    fits_on_bus = i2c_analyser.transfers()
    wait_for_write_cycle(link, i2c, memory)
    held_before = read_memory(link, i2c, memory, 0, memory.size)

    too_long = fits + bytes([0x55])
    i2c_analyser.clear()
    write_too_long = i2c_write(link, i2c, MEMORY_ADDRESS, too_long)
    too_long_on_bus = i2c_analyser.transfers()
    held_after = read_memory(link, i2c, memory, 0, memory.size)

    # 2. Send command 0 to 0x50 with Read Length R - 4, then R - 3.
    i2c_analyser.clear()
    read_that_fits = i2c_read(link, i2c, MEMORY_ADDRESS, largest_read)
    read_on_bus = i2c_analyser.transfers()
    i2c_analyser.clear()
    read_too_long = i2c_read(link, i2c, MEMORY_ADDRESS, largest_read + 1)
    too_long_read_on_bus = i2c_analyser.transfers()

    # Checks
    check.equal(
        "I2CC-011", limits.max_request - 4, largest_write, "M - 4 is the largest write field"
    )
    check.equal("I2CC-011", write_that_fits.status, Status.SUCCESS, "status of the write of M - 4")
    check.equal(
        "I2CC-011", [t.write for t in fits_on_bus], [fits], "bytes on the bus, write of M - 4"
    )
    check.equal(
        "I2CC-011",
        write_too_long.status,
        Status.REQUEST_SIZE_NOT_SUPPORTED,
        "status of the write of M - 3",
    )
    check.equal("I2CC-011", too_long_on_bus, [], "bus activity, write of M - 3")
    check.equal("I2CC-011", held_after, held_before, "memory after the write of M - 3")
    check.equal("I2CC-058", read_that_fits.status, Status.SUCCESS, "status of the read of R - 4")
    check.equal(
        "I2CC-058", len(read_that_fits.data), largest_read, "data bytes of the read of R - 4"
    )
    check.equal("I2CC-058", len(read_on_bus), 1, "transfers on the bus, read of R - 4")
    check.equal(
        "I2CC-058",
        read_too_long.status,
        Status.REQUEST_SIZE_NOT_SUPPORTED,
        "status of the read of R - 3",
    )
    check.equal("I2CC-058", read_too_long.payload, b"", "payload of the read of R - 3")
    check.equal("I2CC-058", too_long_read_on_bus, [], "bus activity, read of R - 3")


# TS-WIRE-I2CC-019  Invalid requests return 0x01 without bus activity  [Mandatory when present]
# Covers: I2CC-025
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_invalid_requests_return_0x01_without_bus_activity(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).

    # Steps
    # 1. Send commands 5, 64 and 127 to 0x50 with Read Length 0 and no data.
    i2c_analyser.clear()
    unknown_commands = {
        command: send_i2c(link, i2c, command, MEMORY_ADDRESS) for command in (5, 64, 127)
    }
    on_bus_after_invalid = i2c_analyser.transfers()

    # 2. Send command 0 to 0x50 with Read Length 1.
    next_read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    for command, response in unknown_commands.items():
        check.equal("I2CC-025", response.status, Status.INVALID, f"status of command {command}")
        check.equal("I2CC-025", response.payload, b"", f"payload of command {command}")
    check.equal("I2CC-025", on_bus_after_invalid, [], "bus activity")
    check.equal("I2CC-025", next_read.status, Status.SUCCESS, "status of the next read")


# TS-WIRE-I2CC-051  Address bit 7 is reserved  [Mandatory when present]
# Covers: I2CC-066
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_address_byte_with_bit_7_set_returns_0x01_without_bus_activity(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    #   Errata 1 issue 4: bits 6:0 of the address byte are the 7-bit address and bit 7 is reserved,
    #   always 0.  The Errata gives no status for a Host that breaks the rule; 0x01 follows the
    #   status policy for a reserved value (Q23).
    address_with_bit_7 = MEMORY_ADDRESS | 0x80

    # Steps
    # 1. Send command 0 with address byte 0xD0 (0x50 with bit 7 set) and Read Length 1.
    i2c_analyser.clear()
    bit_7_set = send_i2c(link, i2c, I2C_READ, address_with_bit_7, read_length=1)
    on_bus_after_invalid = i2c_analyser.transfers()

    # 2. Send command 0 to 0x50 with Read Length 1.
    next_read = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    check.equal("I2CC-066", bit_7_set.status, Status.INVALID, "status with address bit 7 set")
    check.equal("I2CC-066", on_bus_after_invalid, [], "bus activity")
    check.equal("I2CC-066", next_read.status, Status.SUCCESS, "status of the read of 0x50")
