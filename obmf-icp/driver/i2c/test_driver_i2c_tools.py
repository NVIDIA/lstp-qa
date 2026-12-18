# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, I2C Controller channel: reads, writes and SMBus operations through i2c-tools.

Test spec: TS-DRV-I2CC-001, 002, 003, 004, 005, 006, 007.

The user's commands are the steps: `i2cdetect`, `i2cget`, `i2cset`, `i2ctransfer`.  What the bus
carried is read from the capture of the driver's requests (`i2c_transactions`): the Device puts a
request on the bus as it is, so no analyser is needed.  Cases 006 and 007 need a target that
answers in a particular way or sees the PEC byte, which only the simulator can play.
"""

from __future__ import annotations

import fcntl
from array import array
from pathlib import Path

import pytest
from simulator.control_i2c import ControlI2cBus
from utils.checks import Checks
from utils.driver import i2c_transactions
from utils.i2c.tools import (
    i2cdetect,
    i2cget,
    i2cset,
    i2ctransfer,
    parse_i2cdetect,
    read_message,
    wait_for_write_cycle,
    write_message,
)
from utils.obmf.i2c_memory import EEPROM_PATTERN, MEMORY_ADDRESS
from utils.smbus import pec_of_write
from utils.usb.usb import UsbCapture

ABSENT_ADDRESS = 0x33
SUCCESS = 0
I2C_FUNCS = 0x0705  # linux/i2c-dev.h: fetch the adapter's unsigned long functionality mask
I2C_FUNC_SMBUS_READ_BLOCK_DATA = 0x01000000  # linux/i2c.h


def supports_block_read(adapter: int) -> bool:
    """An unsuccessful i2cget alone does not show that the adapter lacks block reads."""
    functions = array("L", [0])
    with Path(f"/dev/i2c-{adapter}").open("rb", buffering=0) as bus:
        fcntl.ioctl(bus, I2C_FUNCS, functions)
    return bool(functions[0] & I2C_FUNC_SMBUS_READ_BLOCK_DATA)


# TS-DRV-I2CC-001  Absent target through i2cdetect and i2cget  [Mandatory when present]
# Covers: I2CC-008
# Needs: linux-driver, i2c-tools
@pytest.mark.usefixtures("memory")
def test_absent_target_through_i2cdetect_and_i2cget(adapter: int, check: Checks) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).

    # Steps
    # 1. Run i2cdetect -y on the adapter.
    table = parse_i2cdetect(i2cdetect(adapter).output)

    # 2. Run i2cget -y on the adapter for address 0x33, then for address 0x50.
    absent = i2cget(adapter, ABSENT_ADDRESS)
    present = i2cget(adapter, MEMORY_ADDRESS)

    # Checks
    check.true("I2CC-008", table.get(MEMORY_ADDRESS, False), "0x50 is listed by i2cdetect")
    check.true("I2CC-008", not table.get(ABSENT_ADDRESS, True), "0x33 is shown as -- by i2cdetect")
    check.true("I2CC-008", absent.exit_status != SUCCESS, "i2cget of 0x33 fails")
    check.equal("I2CC-008", absent.data, b"", "bytes i2cget printed for 0x33")
    check.equal("I2CC-008", present.exit_status, SUCCESS, "exit status of i2cget of 0x50")


# TS-DRV-I2CC-002  Reads through i2ctransfer  [Mandatory when present]
# Covers: I2CC-002
# Needs: linux-driver, i2c-tools, usb-capture
@pytest.mark.usefixtures("memory_pattern")
def test_reads_through_i2ctransfer(
    adapter: int, i2c_channel: int, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target, holding byte
    #   n = n (fixtures `adapter`, `memory_pattern`).  A USB capture shows the driver's requests.

    for length in (1, 2, 16, 100):
        # Steps
        # 1. Run i2ctransfer -y with w1@0x50 0x00 to set the pointer to 0.
        # 2. For N = 1, 2, 16 and 100: set the pointer to 0, then run i2ctransfer -y with rN@0x50.
        i2ctransfer(adapter, write_message(MEMORY_ADDRESS, b"\x00"))
        with usb_capture as capture:
            result = i2ctransfer(adapter, read_message(MEMORY_ADDRESS, length))
        on_bus = i2c_transactions(capture, i2c_channel, MEMORY_ADDRESS)

        # Checks
        expected = EEPROM_PATTERN[:length]
        where = f"N = {length}"
        check.equal("I2CC-002", result.exit_status, SUCCESS, f"exit status, {where}")
        check.equal("I2CC-002", result.data, expected, f"bytes printed, {where}")
        check.equal("I2CC-002", [t.read_data for t in on_bus], [expected], f"bytes read, {where}")
        check.equal("I2CC-002", [t.write for t in on_bus], [b""], f"write phase, {where}")


# TS-DRV-I2CC-003  Writes through i2ctransfer  [Mandatory when present]
# Covers: I2CC-003
# Needs: linux-driver, i2c-tools, usb-capture
@pytest.mark.usefixtures("memory")
def test_writes_through_i2ctransfer(
    adapter: int, i2c_channel: int, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).  A USB capture shows the driver's requests.
    data = bytes([0x10, 0xDE, 0xAD, 0xBE, 0xEF])

    # Steps
    # 1. Run i2ctransfer -y with w5@0x50 0x10 0xDE 0xAD 0xBE 0xEF. Wait for the write cycle.
    with usb_capture as capture:
        written = i2ctransfer(adapter, write_message(MEMORY_ADDRESS, data))
    on_bus = i2c_transactions(capture, i2c_channel, MEMORY_ADDRESS)
    wait_for_write_cycle(adapter, MEMORY_ADDRESS)

    # 2. Run i2ctransfer -y with w1@0x50 0x10 r4.
    read_back = i2ctransfer(
        adapter, write_message(MEMORY_ADDRESS, b"\x10"), read_message(MEMORY_ADDRESS, 4)
    )

    # Checks
    check.equal("I2CC-003", written.exit_status, SUCCESS, "exit status of the write")
    check.equal("I2CC-003", read_back.data, data[1:], "bytes read back")
    check.equal("I2CC-003", [t.write for t in on_bus][:1], [data], "bytes the driver wrote")


# TS-DRV-I2CC-004  Write-read through i2ctransfer  [Mandatory when present]
# Covers: I2CC-004
# Needs: linux-driver, i2c-tools, usb-capture
@pytest.mark.usefixtures("memory_pattern")
def test_write_read_through_i2ctransfer(
    adapter: int, i2c_channel: int, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target, holding byte
    #   n = n (fixtures `adapter`, `memory_pattern`).  A USB capture shows the driver's requests.

    # Steps
    # 1. Run i2ctransfer -y with w1@0x50 0x20 r3.
    with usb_capture as capture:
        result = i2ctransfer(
            adapter, write_message(MEMORY_ADDRESS, b"\x20"), read_message(MEMORY_ADDRESS, 3)
        )
    on_bus = i2c_transactions(capture, i2c_channel, MEMORY_ADDRESS)

    # Checks
    # One request holds the write phase and the read phase of the transfer.
    check.equal("I2CC-004", result.exit_status, SUCCESS, "exit status")
    check.equal("I2CC-004", result.data, bytes([0x20, 0x21, 0x22]), "bytes printed")
    check.equal("I2CC-004", [t.write for t in on_bus], [b"\x20"], "write phase")
    check.equal(
        "I2CC-004", [t.read_data for t in on_bus], [bytes([0x20, 0x21, 0x22])], "read phase"
    )


# TS-DRV-I2CC-005  SMBus Write Byte through i2cset  [Mandatory when present]
# Covers: I2CC-005
# Needs: linux-driver, i2c-tools, usb-capture
@pytest.mark.usefixtures("memory")
def test_smbus_write_byte_through_i2cset(
    adapter: int, i2c_channel: int, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).  A USB capture shows the driver's requests.

    # Steps
    # 1. Run i2cset -y on the adapter for 0x50 with command code 0x20 and value 0xA5.
    #    Wait for the write cycle.
    with usb_capture as capture:
        set_result = i2cset(adapter, MEMORY_ADDRESS, 0x20, 0xA5)
    from_the_bus = i2c_transactions(capture, i2c_channel, MEMORY_ADDRESS)
    wait_for_write_cycle(adapter, MEMORY_ADDRESS)

    # 2. Run i2cget -y for 0x50 with command code 0x20.
    get_result = i2cget(adapter, MEMORY_ADDRESS, 0x20)

    # Checks
    check.equal("I2CC-005", set_result.exit_status, SUCCESS, "exit status of i2cset")
    check.equal("I2CC-005", get_result.data, b"\xa5", "value i2cget printed")
    check.equal(
        "I2CC-005", [t.write for t in from_the_bus][:1], [b"\x20\xa5"], "bytes the driver wrote"
    )


# TS-DRV-I2CC-006  SMBus block read through i2cget  [Mandatory when present]
# Covers: I2CC-006
# Needs: linux-driver, i2c-tools, device-simulator
# i2c-tools 4.1 or later is needed for mode s.  The simulator plays a target that answers
# the block; a real Device has no such target on its bus, so the case skips there.
@pytest.mark.known_issue("KI-8", reason="the driver has no SMBus block read")
def test_smbus_block_read_through_i2cget(
    adapter: int, simulated_i2c_bus: ControlI2cBus, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter (fixture `adapter`).  The simulator plays a target
    #   at 0x50 that answers command code 60 with 03 A1 B2 C3 (fixture `simulated_i2c_bus`).
    block = bytes([0x03, 0xA1, 0xB2, 0xC3])
    simulated_i2c_bus.add_target(MEMORY_ADDRESS)
    simulated_i2c_bus.answer_with(MEMORY_ADDRESS, 0x60, block)

    # Steps
    # 1. Run i2cget -y on the adapter for 0x50 with command code 0x60 and mode s.
    result = i2cget(adapter, MEMORY_ADDRESS, 0x60, "s")

    # Checks
    unsupported = result.exit_status == 1 and not result.output and not supports_block_read(adapter)
    check.equal("I2CC-006", result.exit_status, SUCCESS, "exit status", known_issue=unsupported)
    check.equal("I2CC-006", result.data, block, "bytes printed", known_issue=unsupported)


# TS-DRV-I2CC-007  PEC byte through i2cset  [Mandatory when present]
# Covers: I2CC-007
# Needs: linux-driver, i2c-tools, usb-capture
@pytest.mark.usefixtures("memory")
def test_pec_byte_through_i2cset(
    adapter: int, i2c_channel: int, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target, which takes
    #   any write (fixtures `adapter`, `memory`).  A USB capture shows the driver's requests.

    # Steps
    # 1. Run i2cset -y on the adapter for 0x50 with command code 0x50, data 0xCA 0xFE, block mode
    #    with PEC (mode sp).
    with usb_capture as capture:
        result = i2cset(adapter, MEMORY_ADDRESS, 0x50, 0xCA, 0xFE, mode="sp")
    received = [t.write for t in i2c_transactions(capture, i2c_channel, MEMORY_ADDRESS)]

    # Checks
    frame = bytes([0x50, 0x02, 0xCA, 0xFE])
    expected = frame + bytes([pec_of_write(MEMORY_ADDRESS, frame)])
    check.equal("I2CC-007", result.exit_status, SUCCESS, "exit status")
    check.equal("I2CC-007", received, [expected], "bytes the driver wrote, PEC byte last")
