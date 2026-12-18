# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: the SMBus operations built from the four commands.

Test spec: TS-WIRE-I2CC-012, 013, 014, 015, 016.

An SMBus operation is a request whose write field starts with the command code (OBMF-ICP 1.0.0
§5.6).  Quick Command, Send Byte and Receive Byte use commands 1 and 0, byte, word and block
writes use command 1, reads and the process call use command 3, and the block read uses command 2.

PEC (the CRC-8 that ends a frame) is not the Device's: a write carries the byte the Host appended,
a read returns the byte the target sent, and the Device passes both through.  ``utils/smbus.py``
computes the byte, so a test can send a right one and a wrong one.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cDevice
from utils.obmf.i2c import I2cControllerChannel, i2c_block_read, i2c_read, i2c_write, i2c_write_read
from utils.obmf.i2c_memory import (
    EEPROM_PATTERN,
    MEMORY_ADDRESS,
    bus_read,
    bus_write,
    bus_write_read,
    last_transfer_on_bus,
    read_memory,
    wait_for_write_cycle,
)
from utils.obmf.messages import Status
from utils.smbus import pec_of_read, pec_of_write
from utils.stimulus import I2cAnalyser, I2cFixture
from utils.usb.usb import WireInterface

PROCESS_CALL_DATA = bytes([0x01, 0x02])


# TS-WIRE-I2CC-012  SMBus address-only, Send Byte and Receive Byte  [Mandatory when present]
# Covers: I2CC-049, I2CC-050, I2CC-051, I2CC-052
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_smbus_address_only_send_byte_and_receive_byte(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).

    # Steps
    # 1. Send command 1 to 0x50 with Read Length 0 and no data (address-only write).
    i2c_analyser.clear()
    address_only_write = i2c_write(link, i2c, MEMORY_ADDRESS, b"")
    address_only_write_on_bus = last_transfer_on_bus(i2c_analyser)

    # 2. Send command 0 with Read Length 0 and no data (address-only read).
    i2c_analyser.clear()
    address_only_read = i2c_read(link, i2c, MEMORY_ADDRESS, 0)
    address_only_read_on_bus = last_transfer_on_bus(i2c_analyser)

    # 3. Send command 1 with write data 10 (Send Byte).
    i2c_analyser.clear()
    send_byte = i2c_write(link, i2c, MEMORY_ADDRESS, bytes([0x10]))
    send_byte_on_bus = last_transfer_on_bus(i2c_analyser)

    # 4. Send command 0 with Read Length 1 and no data (Receive Byte).
    #    The pointer is at 0x10 after Send Byte, so the target sends the byte at 0x10.
    i2c_analyser.clear()
    receive_byte = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
    receive_byte_on_bus = last_transfer_on_bus(i2c_analyser)

    # Checks
    check.equal("I2CC-049", address_only_write.status, Status.SUCCESS, "status, address-only write")
    check.equal(
        "I2CC-049",
        address_only_write_on_bus,
        bus_write(MEMORY_ADDRESS, b""),
        "bus, address-only write",
    )
    check.equal("I2CC-050", address_only_read.status, Status.SUCCESS, "status, address-only read")
    check.equal(
        "I2CC-050",
        address_only_read_on_bus,
        bus_read(MEMORY_ADDRESS, b""),
        "bus, address-only read",
    )
    check.equal("I2CC-051", send_byte.status, Status.SUCCESS, "status, Send Byte")
    check.equal(
        "I2CC-051", send_byte_on_bus, bus_write(MEMORY_ADDRESS, bytes([0x10])), "bus, Send Byte"
    )
    check.equal("I2CC-052", receive_byte.status, Status.SUCCESS, "status, Receive Byte")
    check.equal("I2CC-052", receive_byte.data, EEPROM_PATTERN[0x10:0x11], "data, Receive Byte")
    check.equal(
        "I2CC-052",
        receive_byte_on_bus,
        bus_read(MEMORY_ADDRESS, EEPROM_PATTERN[0x10:0x11]),
        "bus, Receive Byte",
    )


# TS-WIRE-I2CC-013  SMBus byte, word and block writes  [Mandatory when present]
# Covers: I2CC-005, I2CC-053, I2CC-057
# Run: manual
# Needs: usb-host, i2c-analyser
def test_smbus_byte_word_and_block_writes(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).
    #   The write field of an SMBus operation is the command code followed by its data, so the
    #   bus bytes are the write field in order.
    write_byte = bytes([0x20, 0xA5])
    write_word = bytes([0x22, 0x34, 0x12])
    block_write = bytes([0x50, 0x03, 0x0A, 0x0B, 0x0C])
    results = {}

    # Steps
    # 1. Send command 1 to 0x50 with Read Length 0 and write data 20 A5 (Write Byte).
    # 2. Send write data 22 34 12 (Write Word) and write data 50 03 0A 0B 0C (Block Write).
    # 3. Wait for each write cycle and read the written bytes back.
    for name, field in (
        ("Write Byte", write_byte),
        ("Write Word", write_word),
        ("Block Write", block_write),
    ):
        i2c_analyser.clear()
        response = i2c_write(link, i2c, MEMORY_ADDRESS, field)
        on_bus = last_transfer_on_bus(i2c_analyser)
        wait_for_write_cycle(link, i2c, memory)
        held = read_memory(link, i2c, memory, field[0], len(field) - 1)
        results[name] = (response, on_bus, held)

    # Checks
    for name, requirement, field in (
        ("Write Byte", "I2CC-005", write_byte),
        ("Write Word", "I2CC-053", write_word),
        ("Block Write", "I2CC-057", block_write),
    ):
        response, on_bus, held = results[name]
        check.equal(requirement, response.status, Status.SUCCESS, f"status, {name}")
        check.equal(requirement, on_bus, bus_write(MEMORY_ADDRESS, field), f"bus, {name}")
        check.equal(
            requirement, held, field[1:], f"bytes the target holds from {field[0]:#04x}, {name}"
        )


# TS-WIRE-I2CC-014  SMBus Read Byte, Read Word and Process Call  [Mandatory when present]
# Covers: I2CC-054, I2CC-055, I2CC-056
# Run: manual
# Needs: usb-host, i2c-analyser
def test_smbus_read_byte_read_word_and_process_call(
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
    # 1. Send command 3 to 0x50 with Read Length 1 and write data 20 (Read Byte).
    i2c_analyser.clear()
    read_byte = i2c_write_read(link, i2c, MEMORY_ADDRESS, bytes([0x20]), 1)
    read_byte_on_bus = last_transfer_on_bus(i2c_analyser)

    # 2. Send Read Length 2 with write data 22 (Read Word).
    i2c_analyser.clear()
    read_word = i2c_write_read(link, i2c, MEMORY_ADDRESS, bytes([0x22]), 2)
    read_word_on_bus = last_transfer_on_bus(i2c_analyser)

    # 3. Send Read Length 2 with write data 40 01 02 (Process Call). Read 2 bytes from 0x40.
    #    SMBus joins the two phases with a repeated START.  A STOP would begin the EEPROM's write
    #    cycle, and the read phase would then meet a target that does not acknowledge.
    process_field = bytes([0x40]) + PROCESS_CALL_DATA
    i2c_analyser.clear()
    process_call = i2c_write_read(link, i2c, MEMORY_ADDRESS, process_field, 2, no_stop=True)
    process_call_transfer = i2c_analyser.transfers()[-1]
    wait_for_write_cycle(link, i2c, memory)
    held = read_memory(link, i2c, memory, 0x40, 2)

    # Checks
    check.equal("I2CC-054", read_byte.status, Status.SUCCESS, "status, Read Byte")
    check.equal("I2CC-054", read_byte.data, EEPROM_PATTERN[0x20:0x21], "data, Read Byte")
    check.equal(
        "I2CC-054",
        read_byte_on_bus,
        bus_write_read(MEMORY_ADDRESS, bytes([0x20]), EEPROM_PATTERN[0x20:0x21]),
        "bus, Read Byte",
    )
    check.equal("I2CC-055", read_word.status, Status.SUCCESS, "status, Read Word")
    check.equal("I2CC-055", read_word.data, EEPROM_PATTERN[0x22:0x24], "data, Read Word")
    check.equal(
        "I2CC-055",
        read_word_on_bus,
        bus_write_read(MEMORY_ADDRESS, bytes([0x22]), EEPROM_PATTERN[0x22:0x24]),
        "bus, Read Word",
    )
    check.equal("I2CC-056", process_call.status, Status.SUCCESS, "status, Process Call")
    check.equal("I2CC-056", held, PROCESS_CALL_DATA, "bytes the target holds from 0x40")
    check.equal(
        "I2CC-056",
        process_call.data,
        process_call_transfer.read,
        "data against the 2 bytes the target returned",
    )
    check.equal("I2CC-056", process_call_transfer.write, process_field, "bytes written on the bus")
    check.equal("I2CC-056", len(process_call_transfer.read), 2, "bytes read on the bus")


# TS-WIRE-I2CC-015  SMBus block read and block process call  [Mandatory when present]
# Covers: I2CC-006, I2CC-047, I2CC-048
# Run: manual
# Needs: usb-host, i2c-fixture
def test_smbus_block_read_and_block_process_call(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).
    #   The i2c-fixture plays a target at 0x50 in place of the memory target.  It answers command
    #   code 60 with 03 A1 B2 C3 and command code 70 with 02 11 22.  When a request asks for a
    #   PEC byte, the target adds the CRC-8 of the frame.
    #   The specification does not define the response Read Length of command 2: it is not asserted.
    block_60 = bytes([0x03, 0xA1, 0xB2, 0xC3])
    block_70 = bytes([0x02, 0x11, 0x22])
    process_field = bytes([0x70, 0x02, 0x11, 0x22])
    i2c_fixture.add_target(MEMORY_ADDRESS)
    i2c_fixture.answer_with(MEMORY_ADDRESS, 0x60, block_60)
    i2c_fixture.answer_with(MEMORY_ADDRESS, 0x70, block_70)

    # Steps
    # 1. Send command 2 to 0x50 with Read Length 0 and write data 60 (no PEC).
    without_pec = i2c_block_read(link, i2c, MEMORY_ADDRESS, bytes([0x60]), pec=False)

    # 2. Send command 2 with Read Length 1 and write data 60 (with PEC).
    with_pec = i2c_block_read(link, i2c, MEMORY_ADDRESS, bytes([0x60]), pec=True)

    # 3. Send command 2 with Read Length 0 and write data 70 02 11 22; repeat with Read Length 1.
    i2c_fixture.clear_transfers()
    process_without_pec = i2c_block_read(link, i2c, MEMORY_ADDRESS, process_field, pec=False)
    process_with_pec = i2c_block_read(link, i2c, MEMORY_ADDRESS, process_field, pec=True)
    received = [transfer.write for transfer in i2c_fixture.transfers()]

    # Checks
    check.equal("I2CC-006", without_pec.status, Status.SUCCESS, "status without PEC")
    check.equal("I2CC-006", without_pec.command_byte, 2, "command without PEC")
    check.equal("I2CC-006", without_pec.data, block_60, "data without PEC")
    check.equal("I2CC-047", with_pec.status, Status.SUCCESS, "status with PEC")
    check.equal("I2CC-047", with_pec.data, block_60 + bytes([0xCC]), "data with PEC")
    check.equal("I2CC-048", process_without_pec.status, Status.SUCCESS, "status, process call")
    check.equal("I2CC-048", received, [process_field, process_field], "bytes the target received")
    check.equal("I2CC-048", process_without_pec.data, block_70, "data, process call without PEC")
    pec = pec_of_read(MEMORY_ADDRESS, process_field, block_70)
    check.equal(
        "I2CC-048", process_with_pec.data, block_70 + bytes([pec]), "data, process call with PEC"
    )


# TS-WIRE-I2CC-016  PEC byte passes through unchanged  [Mandatory when present]
# Covers: I2CC-007, I2CC-046
# Run: manual
# Needs: usb-host, i2c-fixture
def test_pec_byte_passes_through_unchanged(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).
    #   The i2c-fixture plays a target at 0x50 in place of the memory target.  It takes any write
    #   and answers command code 30 with 77 and a PEC byte.
    frame = bytes([0x50, 0x02, 0xCA, 0xFE])
    right_pec = pec_of_write(MEMORY_ADDRESS, frame)
    right_read_pec = pec_of_read(MEMORY_ADDRESS, bytes([0x30]), bytes([0x77]))
    i2c_fixture.add_target(MEMORY_ADDRESS)

    # Steps
    # 1. Send command 1 to 0x50 with write data 50 02 CA FE and the CRC-8 PEC byte of the frame.
    #    Repeat with the PEC byte XOR 0xFF.
    i2c_fixture.clear_transfers()
    writes = {
        pec: i2c_write(link, i2c, MEMORY_ADDRESS, frame + bytes([pec]))
        for pec in (right_pec, right_pec ^ 0xFF)
    }
    received = [transfer.write for transfer in i2c_fixture.transfers()]

    # 2. Send command 3 with write data 30 and Read Length 2. The target returns 77 and a
    #    correct PEC byte. Repeat with the PEC byte XOR 0xFF.
    reads = {}
    for pec in (right_read_pec, right_read_pec ^ 0xFF):
        i2c_fixture.answer_with(MEMORY_ADDRESS, 0x30, bytes([0x77, pec]))
        reads[pec] = i2c_write_read(link, i2c, MEMORY_ADDRESS, bytes([0x30]), 2)

    # Checks
    for pec, response in writes.items():
        check.equal(
            "I2CC-007", response.status, Status.SUCCESS, f"status of the write with PEC {pec:#04x}"
        )
    check.equal("I2CC-007", [len(write) for write in received], [5, 5], "bytes the target received")
    check.equal(
        "I2CC-007",
        [write[-1] for write in received],
        list(writes),
        "last byte the target received against the PEC byte the Host sent",
    )
    for pec, response in reads.items():
        check.equal(
            "I2CC-046", response.status, Status.SUCCESS, f"status of the read with PEC {pec:#04x}"
        )
        check.equal(
            "I2CC-046", response.data, bytes([0x77, pec]), f"data of the read with PEC {pec:#04x}"
        )
