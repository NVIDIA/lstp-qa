# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, I2C Controller channel: Read, Write, Write-Read, size bounds and the EEPROM.

Test spec: TS-WIRE-I2CC-007, 008, 009, 010, 011, 017, 018, 019, 025, 045, 046.

Commands (Table 26, Errata 1): 0 Read, 1 Write, 2 Block Write Read, 3 Write-Read.  The request
header is 4 bytes (command, address, Read Length), so the largest write field is
MAX_REQUEST_PAYLOAD_SIZE less 4 and the largest Read Length is MAX_RESPONSE_PAYLOAD_SIZE less 4.

The memory target at 0x50 is an EEPROM: after a write it does not answer its address until the
write cycle ends.  ``write_memory`` and ``wait_for_write_cycle`` take care of that, so a test
shows the stimulus of the case and waits only where the case does.

The cases that need equipment are in ``manual/i2c/test_i2c_data_commands.py``.
"""

from __future__ import annotations

import time

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cDevice, I2cSettings
from utils.obmf.i2c import (
    NACK,
    I2cControllerChannel,
    i2c_block_read,
    i2c_read,
    i2c_write,
    i2c_write_read,
)
from utils.obmf.i2c_memory import (
    MEMORY_ADDRESS,
    max_read_length,
    max_write_length,
    pattern_of,
    poll_for_acknowledge,
    read_memory,
    wait_for_write_cycle,
    write_memory,
)
from utils.obmf.i2c_registers import SPEED_KHZ, configure_i2c
from utils.obmf.messages import Status
from utils.params import I2C_THROUGHPUT_SHARE
from utils.usb.usb import WireInterface

WRITE_REQUESTS = 10  # requests of the throughput case, in each direction
CLOCKS_PER_BYTE = 9  # SCL pulses that carry one byte: eight data bits and the acknowledge
WRITE_CYCLE_MARGIN_S = 0.020  # the case waits this long after the write cycle for an acknowledge


# TS-WIRE-I2CC-011  Response header fields  [Mandatory when present]
# Covers: I2CC-022, I2CC-023
# Needs: usb-host
def test_response_header_fields(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    #   The memory target answers the block read from its own memory: the count byte is the byte
    #   at 0x60.

    # Steps
    # 1. Send command 1 to 0x50 with write data 60 03 A1 B2 C3 and wait for the write cycle.
    write = i2c_write(link, i2c, MEMORY_ADDRESS, bytes([0x60, 0x03, 0xA1, 0xB2, 0xC3]))
    wait_for_write_cycle(link, i2c, memory)

    # 2. Send command 0 with Read Length 2, command 2 with write data 60, and command 3 with
    #    write data 10 and Read Length 1. Each returns status 0x00.
    read = i2c_read(link, i2c, MEMORY_ADDRESS, 2)

    block_read = i2c_block_read(link, i2c, MEMORY_ADDRESS, bytes([0x60]))
    write_read = i2c_write_read(link, i2c, MEMORY_ADDRESS, bytes([0x10]), 1)
    responses = {1: write, 0: read, 2: block_read, 3: write_read}

    # 3. Read response bytes 0 and 3 of each response.
    # Checks
    for command, response in responses.items():
        where = f"response to command {command}"
        check.equal("I2CC-022", response.status, Status.SUCCESS, f"status, {where}")
        check.equal("I2CC-022", response.payload[0] & 0x80, 0, f"byte 0 bit 7, {where}")
        check.equal("I2CC-022", response.reserved, 0, f"byte 3, {where}")
        check.equal("I2CC-023", response.payload[0] & 0x7F, command, f"byte 0 bits 6:0, {where}")


# TS-WIRE-I2CC-017  Data survives every speed and length  [Mandatory when present]
# Covers: I2CC-012
# Needs: usb-host
def test_data_survives_every_speed_and_length(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_settings: I2cSettings,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).

    for code in i2c_settings.speed_codes:
        # Steps
        # 1. For each speed code the device config lists: apply it.
        configure_i2c(link, i2c, speed_code=code)

        # 2. For each length 1, 2, 7, 32, 100 and 200 within the channel limits:
        #    write a pattern of that length to 0x50 from pointer 0, wait for the write cycle,
        #    then read the same range with command 3.
        #    (A write that would cross an EEPROM page is split by `write_memory`.)
        for length in (1, 2, 7, 32, 100, 200):
            written = pattern_of(length, seed=code)
            write_memory(link, i2c, memory, 0, written)
            read_back = read_memory(link, i2c, memory, 0, length)

            # Checks
            check.equal(
                "I2CC-012",
                read_back,
                written,
                f"bytes read back, speed code {code}, {length} bytes",
            )


# TS-WIRE-I2CC-025  I2C throughput at every speed  [Mandatory when present]
# Covers: I2CC-020
# Needs: usb-host
@pytest.mark.slow
def test_i2c_throughput_at_every_speed(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_settings: I2cSettings,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    #   The share is a placeholder (OQ-17).  The line rate is the ceiling of the bus; the rest
    #   is the address byte, the pointer and the USB round trip.
    write_field = bytes([0]) + pattern_of(max_write_length(link, i2c) - 1)
    read_length = max_read_length(link, i2c)

    for code in i2c_settings.speed_codes:
        # Steps
        # 1. For each speed code the device config lists: apply it.
        configure_i2c(link, i2c, speed_code=code)

        # 2. Send ten writes of the largest size the channel allows, then ten reads of the largest
        #    Read Length it allows. Time each series from the Host.
        #    The wait for each write cycle is not part of the time.
        write_seconds = 0.0
        for _ in range(WRITE_REQUESTS):
            started = time.monotonic()
            i2c_write(link, i2c, MEMORY_ADDRESS, write_field)
            write_seconds += time.monotonic() - started
            wait_for_write_cycle(link, i2c, memory)

        started = time.monotonic()
        for _ in range(WRITE_REQUESTS):
            i2c_read(link, i2c, MEMORY_ADDRESS, read_length)
        read_seconds = time.monotonic() - started

        # Checks
        line_rate = SPEED_KHZ[code] * 1000 / CLOCKS_PER_BYTE  # bytes per second
        minimum = I2C_THROUGHPUT_SHARE * line_rate
        written_rate = WRITE_REQUESTS * len(write_field) / write_seconds
        read_rate = WRITE_REQUESTS * read_length / read_seconds
        check.at_least(
            "I2CC-020", written_rate, minimum, f"write bytes per second at {SPEED_KHZ[code]} kHz"
        )
        check.at_least(
            "I2CC-020", read_rate, minimum, f"read bytes per second at {SPEED_KHZ[code]} kHz"
        )


# TS-WIRE-I2CC-045  EEPROM write cycle shows as NACK, then ACK  [Mandatory when present]
# Covers: I2CC-069
# Needs: usb-host
def test_eeprom_write_cycle_shows_as_nack_then_ack(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The EEPROM at 0x50 takes `write_cycle_ms` to write
    #   (the device file).
    data = pattern_of(16)

    # Steps
    # 1. Send command 1 to 0x50 with the pointer 0 and 16 bytes of data.
    written_at = time.monotonic()
    write = i2c_write(link, i2c, MEMORY_ADDRESS, bytes([0]) + data)

    # 2. At once send command 0 to 0x50 with Read Length 1 and repeat it every 1 ms until a
    #    response has status 0x00 or the write cycle and 20 ms have passed.
    deadline_s = memory.write_cycle_ms / 1000 + WRITE_CYCLE_MARGIN_S
    polls = poll_for_acknowledge(link, i2c, MEMORY_ADDRESS, written_at, deadline_s)
    early_polls, first_acknowledged = polls[:-1], polls[-1]

    # 3. Read the 16 bytes back with command 3.
    read_back = read_memory(link, i2c, memory, 0, 16)

    # Checks
    check.equal("I2CC-069", write.status, Status.SUCCESS, "status of the write")
    check.at_least("I2CC-069", len(early_polls), 1, "polls during the write cycle")
    for poll in early_polls:
        check.equal(
            "I2CC-069",
            poll.response.status,
            NACK,
            f"status of the poll at {poll.seconds * 1000:.1f} ms",
        )
        check.equal(
            "I2CC-069",
            poll.response.payload,
            b"",
            f"payload of the poll at {poll.seconds * 1000:.1f} ms",
        )
    check.equal(
        "I2CC-069", first_acknowledged.response.status, Status.SUCCESS, "status of the last poll"
    )
    check.at_most(
        "I2CC-069",
        first_acknowledged.seconds,
        deadline_s,
        "seconds from the write to the first status 0x00",
    )
    check.equal("I2CC-069", read_back, data, "bytes read back")


# TS-WIRE-I2CC-046  Whole EEPROM image reads back in chunks  [Mandatory when present]
# Covers: I2CC-070
# Needs: usb-host
def test_whole_eeprom_image_reads_back_in_chunks(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    image = pattern_of(memory.size, seed=3)

    # Steps
    # 1. Write a known 256-byte pattern to the EEPROM at 0x50, in writes that fit one EEPROM
    #    page, and wait for each write cycle.
    write_memory(link, i2c, memory, 0, image)

    # 2. Send command 3 with write data 00 and the largest Read Length. Continue with command 0
    #    and the same Read Length until 256 bytes are read.
    #    (The last request reads only what is left.)
    largest = max_read_length(link, i2c)
    responses = [i2c_write_read(link, i2c, MEMORY_ADDRESS, bytes([0]), min(largest, memory.size))]
    while sum(len(r.data) for r in responses) < memory.size:
        if responses[-1].status != Status.SUCCESS or not responses[-1].data:
            break  # a refused or empty read would repeat for ever; the checks report it
        left = memory.size - sum(len(r.data) for r in responses)
        responses.append(i2c_read(link, i2c, MEMORY_ADDRESS, min(largest, left)))

    # Checks
    for position, response in enumerate(responses, start=1):
        check.equal("I2CC-070", response.status, Status.SUCCESS, f"status of response {position}")
    check.equal(
        "I2CC-070", b"".join(r.data for r in responses), image, "data of all responses joined"
    )
