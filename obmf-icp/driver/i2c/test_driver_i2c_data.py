# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, I2C Controller channel: sizes, data integrity and bus faults through i2c-tools.

Test spec: TS-DRV-I2CC-008, 009, 010, 012.  (011, throughput, is in `manual/driver/i2c`: it
needs a logic analyser to know the bus clock.)

The Device's request limits come from the wire (fixture `i2c_limits`), because a tool cannot
ask for them.

The driver chooses the error number a failed request reaches the user as, so these cases look at
the exit status of the tool, not at the Status of the response.  The bus faults of 010 and 012
are the simulator's: a real Device cannot be made to lose arbitration or stretch the clock, so
those two cases skip on one.
"""

from __future__ import annotations

import pytest
from simulator.control_i2c import ControlI2cBus
from utils.checks import Checks
from utils.device_i2c import I2cDevice
from utils.i2c.adapter import I2cLimits
from utils.i2c.memory_reads import read_from_pointer_0
from utils.i2c.tools import (
    TIMED_OUT,
    ToolResult,
    i2cget,
    i2ctransfer,
    wait_for_write_cycle,
    write_message,
)
from utils.obmf.i2c_memory import MEMORY_ADDRESS, pattern_of

SUCCESS = 0


def failed_without_data(result: ToolResult) -> bool:
    """The tool exited with an error by itself, and printed no data byte."""
    return result.exit_status not in (SUCCESS, TIMED_OUT) and result.data == b""


# TS-DRV-I2CC-008  Write size bound through i2ctransfer  [Mandatory when present]
# Covers: I2CC-011
# Needs: linux-driver, i2c-tools
# The driver may refuse the oversized request before it reaches the Device. The check looks at
# what the user sees, not at status 0x06.
# Assumption: the memory target takes the whole write in one transaction.  An EEPROM that wraps
# inside a page (``page_size`` of its device-config entry) would hold the bytes in another order,
# so the read-back check needs a target whose page covers the write; the simulator ignores
# ``page_size``.  A target smaller than the write skips.
def test_write_size_bound_through_i2ctransfer(
    adapter: int, i2c_limits: I2cLimits, memory: I2cDevice, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).  M is MAX_REQUEST_PAYLOAD_SIZE of the channel, read from
    #   the Device on the wire (fixture `i2c_limits`); the largest write is M - 4 bytes.
    largest_write = i2c_limits.max_write_length
    if largest_write - 1 > memory.size:  # the first byte is the pointer
        pytest.skip(f"the memory target holds {memory.size} bytes, less than the largest write")
    fits = bytes([0]) + pattern_of(largest_write - 1)
    too_long = bytes([0]) + pattern_of(largest_write, seed=1)

    # Steps
    # 1. Run i2ctransfer -y with a write of M - 4 bytes to 0x50. Wait for the write cycle.
    accepted = i2ctransfer(adapter, write_message(MEMORY_ADDRESS, fits))
    wait_for_write_cycle(adapter, MEMORY_ADDRESS)
    held_after_accepted = read_from_pointer_0(adapter, len(fits) - 1)

    # 2. Run i2ctransfer -y with a write of M - 3 bytes to 0x50. Read the target back.
    refused = i2ctransfer(adapter, write_message(MEMORY_ADDRESS, too_long))
    held_after_refused = read_from_pointer_0(adapter, len(fits) - 1)

    # Checks
    check.equal("I2CC-011", accepted.exit_status, SUCCESS, "exit status of the M - 4 write")
    check.equal("I2CC-011", held_after_accepted, fits[1:], "bytes the target holds after M - 4")
    check.true("I2CC-011", refused.exit_status != SUCCESS, "the M - 3 write fails")
    check.equal("I2CC-011", held_after_refused, held_after_accepted, "target after M - 3")


# TS-DRV-I2CC-009  Data integrity through i2ctransfer  [Mandatory when present]
# Covers: I2CC-012
# Needs: linux-driver, i2c-tools
# The speed is the one the driver configured; a tool cannot choose it.
# Assumption: as in I2CC-008, the memory target takes each write in one transaction, whatever
# its ``page_size``.
@pytest.mark.usefixtures("memory")
def test_data_integrity_through_i2ctransfer(adapter: int, check: Checks) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).

    for length in (1, 2, 7, 32, 100, 200):
        # Steps
        # 1. For each length: run i2ctransfer -y with a write of a pattern of that length to 0x50
        #    from pointer 0. Wait for the write cycle.
        pattern = pattern_of(length, seed=length)
        written = i2ctransfer(adapter, write_message(MEMORY_ADDRESS, bytes([0]) + pattern))
        wait_for_write_cycle(adapter, MEMORY_ADDRESS)

        # 2. Run i2ctransfer -y with w1@0x50 0x00 and a read of the same length.
        read_back = read_from_pointer_0(adapter, length)

        # Checks
        check.equal("I2CC-012", written.exit_status, SUCCESS, f"exit status, {length} bytes")
        check.equal("I2CC-012", read_back, pattern, f"bytes read back, {length} bytes")


# TS-DRV-I2CC-010  Arbitration loss reaches the user as an error  [Mandatory when present]
# Covers: I2CC-010
# Needs: linux-driver, i2c-tools, device-simulator
# The driver chooses the error number; the case does not assert it.
@pytest.mark.requires("multi_controller")
@pytest.mark.usefixtures("memory", "no_arbitration_retries")
def test_arbitration_loss_reaches_the_user_as_an_error(
    adapter: int, simulated_i2c_bus: ControlI2cBus, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).  ARBITRATION_RETRIES is 0 (fixture `no_arbitration_retries`)
    #   and the simulated bus can be made to lose arbitration (fixture `simulated_i2c_bus`).

    # Steps
    # 1. Make another controller win arbitration on every attempt. Run i2cget -y for 0x50.
    simulated_i2c_bus.lose_arbitration()
    while_losing = i2cget(adapter, MEMORY_ADDRESS)

    # 2. Stop it. Run i2cget -y for 0x50 again.
    simulated_i2c_bus.release_all()
    after_it_stopped = i2cget(adapter, MEMORY_ADDRESS)

    # Checks
    check.true("I2CC-010", failed_without_data(while_losing), "i2cget while arbitration is lost")
    check.equal("I2CC-010", after_it_stopped.exit_status, SUCCESS, "exit status after the stop")
    check.equal("I2CC-010", len(after_it_stopped.data), 1, "data bytes printed after the stop")


# TS-DRV-I2CC-012  Bus timeout reaches the user as an error  [Mandatory when present]
# Covers: I2CC-009
# Needs: linux-driver, i2c-tools, device-simulator
@pytest.mark.requires("bus_timeouts")
@pytest.mark.usefixtures("memory", "short_bus_timeouts")
def test_bus_timeout_reaches_the_user_as_an_error(
    adapter: int, simulated_i2c_bus: ControlI2cBus, check: Checks
) -> None:
    # Setup
    #   The driver has registered the adapter and the bus carries the memory target
    #   (fixtures `adapter`, `memory`).  The SCL and SDA timeouts are 10 ms
    #   (fixture `short_bus_timeouts`).  The simulated bus can hold its lines (`simulated_i2c_bus`).

    # Steps
    # 1. Make a target stretch SCL without end. Run i2cget -y for 0x50. Release SCL.
    simulated_i2c_bus.hold_scl_low()
    while_scl_held = i2cget(adapter, MEMORY_ADDRESS)
    simulated_i2c_bus.release_all()

    # 2. Make a target hold SDA low. Run i2cget -y for 0x50. Release SDA. Run it again.
    simulated_i2c_bus.hold_sda_low(recoverable=False)
    while_sda_held = i2cget(adapter, MEMORY_ADDRESS)
    simulated_i2c_bus.release_all()
    after_the_release = i2cget(adapter, MEMORY_ADDRESS)

    # Checks
    check.true("I2CC-009", failed_without_data(while_scl_held), "i2cget while SCL is held")
    check.true("I2CC-009", failed_without_data(while_sda_held), "i2cget while SDA is held")
    check.equal("I2CC-009", after_the_release.exit_status, SUCCESS, "exit status after release")
    check.equal("I2CC-009", len(after_the_release.data), 1, "data bytes printed after release")
