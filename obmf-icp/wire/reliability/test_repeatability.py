# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, reliability: the same request gets the same answer, and a too-large one gets an error.

Test spec: TS-WIRE-RAS-016, 021.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.configuration import I2C_PROBE_ADDRESS
from utils.obmf.errors import ObmfError
from utils.obmf.gpio import configured_output_pins
from utils.obmf.gpio_commands import send_get_values, send_set_values
from utils.obmf.i2c import (
    I2C_WRITE,
    I2C_WRITE_READ,
    NACK,
    RESPONSE_HEADER_SIZE,
    i2c_request,
    read_request,
)
from utils.obmf.i2c_memory import pointer, wait_for_write_cycle
from utils.obmf.messages import Message, Status, send_request, short_read
from utils.obmf.multichannel import DataChannels
from utils.obmf.serial import OPERATION_TRANSMIT, raw_serial_request, transmit, transmit_request
from utils.params import ROUND_COUNT
from utils.usb.usb import WireInterface

SERIAL_TEXT = b"repeat"
WRITTEN = b"\x01\x02\x03\x04"
BEFORE_WRITE = b"\xfe\xfd\xfc\xfb"
VERSION_READ_LENGTH = 0x40


def one_round(
    link: WireInterface, channels: DataChannels, output_pin: int, input_pin: int
) -> list[Message]:
    """Repeat the same nine requests, keeping every response including its header."""
    # Restore a contrasting start state outside the sequence. A dropped write in a later
    # repetition would otherwise read back the previous round's four bytes.
    channels.write_memory(link, 0, BEFORE_WRITE)
    if channels.read_memory(link, 0, len(BEFORE_WRITE)) != BEFORE_WRITE:
        raise ObmfError("RAS-012: could not establish the EEPROM starting pattern")
    answers: list[Message] = []

    # Step 1: GPIO, then I2C.
    answers.append(send_set_values(link, channels.gpio, [(output_pin, 1)]))
    answers.append(send_get_values(link, channels.gpio, [input_pin]))
    answers.append(send_set_values(link, channels.gpio, [(output_pin, 0)]))
    offset = pointer(channels.memory, 0)
    address = channels.memory.address
    write = i2c_request(channels.i2c, I2C_WRITE, address, offset + WRITTEN)
    answers.append(send_request(link, write))
    wait_for_write_cycle(link, channels.i2c, channels.memory)  # the EEPROM does not answer before
    read_back = i2c_request(channels.i2c, I2C_WRITE_READ, address, offset, len(WRITTEN))
    answers.append(send_request(link, read_back))
    answers.append(send_request(link, read_request(channels.i2c, I2C_PROBE_ADDRESS, 1)))

    # Step 2: Serial, then Channel 0.
    answers.append(transmit(link, channels.serial, SERIAL_TEXT))
    disagreeing = bytes([OPERATION_TRANSMIT, len(SERIAL_TEXT) - 1, 0]) + SERIAL_TEXT
    answers.append(send_request(link, raw_serial_request(channels.serial, disagreeing)))
    answers.append(send_request(link, short_read(0, VERSION_READ_LENGTH)))
    return answers


# TS-WIRE-RAS-016  Repeatability  [Mandatory]
# Covers: RAS-012
# Needs: usb-host
def test_repeatability(
    link: WireInterface, channels: DataChannels, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   GPIO, I2C Controller and Serial are enabled with their default configuration. An EEPROM
    #   target is on the I2C bus and no target answers at I2C_PROBE_ADDRESS.
    #   Set Values goes to an output pin; Get Values reads an input pin, because an output
    #   pin answers Get Values with WRONG_DIRECTION.
    wiring = device.gpio_wiring
    if not wiring or "A" not in wiring.test_pins:
        pytest.skip("repeatability needs a designated GPIO test output A")
    output_pin = wiring.test_pins["A"]
    if output_pin not in configured_output_pins(link, channels.gpio):
        pytest.fail(f"test pin A (GPIO {output_pin}) is not configured as an output")
    input_pin = channels.gpio.input_pins[0]
    if min(channels.memory.size, channels.memory.page_size) < len(WRITTEN):
        pytest.skip("the EEPROM cannot hold the four bytes in a single page write")

    # Steps
    # 1. Send in order, each after the previous response: GPIO Set Values High on an output
    #    pin, Get Values of an input pin, Set Values Low.
    # 2. Continue with an I2C write of 4 bytes, then wait for the EEPROM write cycle; an I2C
    #    write-then-read of the same 4 bytes; an I2C read from the address with no target.
    # 3. Continue with a Serial transmit of a known string, a Serial request whose Character
    #    Count disagrees with the data length, and a Channel 0 Short Read of 0x40 bytes at 0.
    first = one_round(link, channels, output_pin, input_pin)

    # 4. Repeat steps 1 to 3 for ROUND_COUNT repetitions.
    rounds_that_differ = [
        number
        for number in range(1, ROUND_COUNT + 1)
        if one_round(link, channels, output_pin, input_pin) != first
    ]

    # Checks
    statuses_of_first_round = [answer.status for answer in first]
    expected_statuses = [
        0x00,
        0x00,
        0x00,
        0x00,
        0x00,
        NACK,
        0x00,
        Status.REQUEST_SIZE_NOT_SUPPORTED,
        0x00,
    ]
    check.equal(
        "RAS-012", statuses_of_first_round, expected_statuses, "status of each response, first run"
    )
    check.equal(
        "RAS-012",
        first[4].payload[RESPONSE_HEADER_SIZE:],
        WRITTEN,
        "the I2C write-then-read returns the 4 bytes written",
    )
    check.equal(
        "RAS-012",
        rounds_that_differ,
        [],
        "repetitions that differ from the first run, byte for byte",
    )


# TS-WIRE-RAS-021  Request above channel size limit  [Mandatory when present]
# Covers: RAS-016
# Needs: usb-host
# Gate: the Device lists a Serial channel.
@pytest.mark.requires("serial_channel")
def test_request_above_channel_size_limit(
    link: WireInterface, channels: DataChannels, check: Checks
):
    # Setup
    #   The Serial channel is enabled.
    serial = channels.serial

    # Steps
    # 1. Read MAX_REQUEST_PAYLOAD_SIZE M of the Serial channel.
    largest = serial.max_request

    # 2. Send a Serial request with a payload of M + 1 bytes, provided M + 5 is at most
    #    wMaxWrTransferSize.
    if largest + 5 > link.functional().w_max_wr_transfer_size:
        pytest.skip("M + 5 exceeds wMaxWrTransferSize; the transfer would be oversized instead")
    too_large = send_request(link, raw_serial_request(serial, bytes(largest + 1)))

    # 3. Send a valid Serial request.
    valid = send_request(link, transmit_request(serial, SERIAL_TEXT))

    # Checks
    check.equal(
        "RAS-016",
        (too_large.channel, too_large.rq_resp, too_large.status),
        (serial.number, 1, Status.REQUEST_SIZE_NOT_SUPPORTED),
        "channel, RqResp and status of the response to M + 1 bytes",
    )
    check.equal("RAS-016", valid.status, Status.SUCCESS, "status of the next valid request")
