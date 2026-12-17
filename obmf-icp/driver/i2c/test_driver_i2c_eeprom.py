# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, I2C Controller channel: the EEPROM through the at24 driver and its nvmem file.

Test spec: TS-DRV-I2CC-013, 014.

The at24 driver is bound to the memory target with `bind_at24` (`utils/i2c/adapter.py`).
"""

from __future__ import annotations

from pathlib import Path

from utils.checks import Checks
from utils.device_i2c import I2cDevice
from utils.driver import i2c_statuses_for
from utils.i2c.adapter import nvmem_read, nvmem_write
from utils.obmf.i2c import NACK
from utils.obmf.i2c_memory import MEMORY_ADDRESS, pattern_of
from utils.obmf.messages import Status
from utils.usb.usb import UsbCapture

WRITTEN_LENGTH = 16


# TS-DRV-I2CC-013  EEPROM write cycle through the at24 driver  [Mandatory when present]
# Covers: I2CC-069
# Needs: linux-driver, i2c-tools, usb-capture
def test_eeprom_write_cycle_through_the_at24_driver(
    eeprom: Path, i2c_channel: int, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the at24 driver is bound to the EEPROM at 0x50
    #   (fixture `eeprom`).  The EEPROM takes 5 ms to write.  A USB capture is running.
    #
    #   This test does not require a NACK in the capture.  The at24 driver polls the EEPROM only
    #   after the write has come back over USB, which takes longer than the 5 ms write cycle, and
    #   it gives up 25 ms after its first poll: a write cycle long enough to be seen as a NACK
    #   fails the write with ETIMEDOUT.  The NACK itself is checked on the wire
    #   (wire/i2c/test_i2c_data_commands.py, I2CC-069); here the user-visible result is checked.
    data = pattern_of(WRITTEN_LENGTH)

    with usb_capture as capture:
        # Steps
        # 1. Write 16 bytes to the nvmem file of the EEPROM at offset 0.
        written = nvmem_write(eeprom, 0, data)

        # 2. Read 16 bytes from the nvmem file at offset 0.
        read_back = nvmem_read(eeprom, 0, WRITTEN_LENGTH)

    # 3. From the capture, list the status of every I2C response for 0x50 after the write.
    statuses = i2c_statuses_for(capture, i2c_channel, MEMORY_ADDRESS)
    first_success = statuses.index(Status.SUCCESS) if Status.SUCCESS in statuses else None

    # Checks
    check.equal("I2CC-069", written, WRITTEN_LENGTH, "bytes the write returned")
    check.equal("I2CC-069", read_back, data, "bytes read back")
    check.true("I2CC-069", first_success is not None, "a response with status 0x00")
    if first_success is not None:
        check.equal(
            "I2CC-069", NACK in statuses[first_success:], False, "NACK after the first 0x00"
        )


# TS-DRV-I2CC-014  Whole EEPROM image through the at24 driver  [Mandatory when present]
# Covers: I2CC-070
# Needs: linux-driver, i2c-tools
def test_whole_eeprom_image_through_the_at24_driver(
    eeprom: Path, memory: I2cDevice, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the at24 driver is bound to the EEPROM at 0x50
    #   (fixture `eeprom`).
    image = pattern_of(memory.size, seed=3)

    # Steps
    # 1. Write a known 256-byte pattern to the nvmem file of the EEPROM at offset 0.
    written = nvmem_write(eeprom, 0, image)

    # 2. Read the whole nvmem file in one read.
    read_back = nvmem_read(eeprom, 0, memory.size)

    # Checks
    check.equal("I2CC-070", written, len(image), "bytes the write returned")
    check.equal("I2CC-070", read_back, image, "bytes read back")
