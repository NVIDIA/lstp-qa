# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run, I2C Controller channel: what the Device reports when the bus does not behave.

Test spec: TS-WIRE-I2CC-020, 021, 022, 023, 024, 026, 028, 029, 030, 031, 033.

Status codes (OBMF-ICP 1.0.0 Table 25): 0x40 bus timeout, 0x41 arbitration lost, 0x42 bus busy,
0x43 NACK.  A failed request has an empty payload.  The i2c-fixture does what the lab does to the
bus; the simulated one acts at once, so the cases that measure a wait carry ``timed_faults``.
"""

from __future__ import annotations

import time

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cDevice
from utils.obmf.channel0 import OBMF_VER, read_register
from utils.obmf.i2c import (
    ARBITRATION_LOST,
    BUS_BUSY,
    BUS_TIMEOUT,
    I2C_READ,
    I2C_WRITE,
    I2C_WRITE_READ,
    NACK,
    I2cControllerChannel,
    i2c_read,
    send_i2c,
)
from utils.obmf.i2c_memory import (
    EEPROM_PATTERN,
    MEMORY_ADDRESS,
    describe_bus,
    last_transfer_on_bus,
    point_at,
    restore_pattern,
)
from utils.obmf.i2c_registers import (
    STATUS_SCL_LOW_TIMEOUT,
    STATUS_SDA_LOW_TIMEOUT,
    clear_i2c_status,
    configure_i2c,
    read_i2c_status,
)
from utils.obmf.messages import Status
from utils.stimulus import I2cAnalyser, I2cFixture, I2cInjector
from utils.usb.usb import WireInterface

FREE_ADDRESS = 0x33  # no target answers here
NACKING_ADDRESS = 0x44  # the fixture's target that refuses its second data byte
TIMEOUT_MS = 10  # SCL and SDA low timeout of the cases that need a short one
LONG_TIMEOUT_MS = 20  # of the cases that time the wait
LONGEST_REPORT_S = 0.5  # a timeout is reported within this time of the timeout limit
GLITCH_WIDTH_NS = 100
SPIKE_NS = 50
PULSES_OF_A_4_BYTE_READ = 45  # 9 for the address byte and 9 for each data byte


# TS-WIRE-I2CC-020  Address NACK returns 0x43  [Mandatory when present]
# Covers: I2CC-008
# Run: manual
# Needs: usb-host, i2c-analyser
@pytest.mark.usefixtures("memory")
def test_address_nack_returns_0x43(
    link: WireInterface, i2c: I2cControllerChannel, i2c_analyser: I2cAnalyser, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  Nothing answers at 0x33.
    requests = {
        "command 0": dict(command=I2C_READ, write=b"", read_length=1),
        "command 3": dict(command=I2C_WRITE_READ, write=bytes([0x00]), read_length=1),
        "command 1": dict(command=I2C_WRITE, write=bytes([0x00, 0x01]), read_length=0),
    }
    on_bus_of = {}
    responses = {}

    # Steps
    # 1. Send command 0 to 0x33 with Read Length 1.
    # 2. Send command 3 to 0x33 with write data 00 and Read Length 1.
    # 3. Send command 1 to 0x33 with write data 00 01.
    for name, request in requests.items():
        i2c_analyser.clear()
        responses[name] = send_i2c(link, i2c, address=FREE_ADDRESS, **request)
        on_bus_of[name] = i2c_analyser.transfers()

    # Checks
    # Only the address byte goes on the bus: with a W when the request starts with a write.
    expected_bus = {
        "command 0": "START 0x33R NACK STOP",
        "command 3": "START 0x33W NACK STOP",
        "command 1": "START 0x33W NACK STOP",
    }
    for name, response in responses.items():
        check.equal("I2CC-008", response.status, NACK, f"status, {name}")
        check.equal("I2CC-008", response.payload, b"", f"payload, {name}")
        check.equal(
            "I2CC-008",
            [describe_bus(t) for t in on_bus_of[name]],
            [expected_bus[name]],
            f"bus, {name}",
        )


# TS-WIRE-I2CC-021  Data NACK returns 0x43 and the bus is idle  [Mandatory when present]
# Covers: I2CC-044, I2CC-045
# Run: manual
# Needs: usb-host, i2c-fixture, i2c-analyser
def test_data_nack_returns_0x43_and_the_bus_is_idle(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_fixture: I2cFixture,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled (fixtures `i2c`, `memory`).  The i2c-fixture plays a
    #   target at 0x44; it acknowledges its address and NACKs the second data byte.  The memory
    #   target is at 0x50 and holds byte n = n.
    i2c_fixture.add_target(NACKING_ADDRESS)
    i2c_fixture.nack_data_byte(NACKING_ADDRESS, 1)
    clear_i2c_status(link, i2c)

    # Steps
    # 1. Send command 1 to 0x44 with write data 00 01 02.
    i2c_analyser.clear()
    data_nack = send_i2c(link, i2c, I2C_WRITE, NACKING_ADDRESS, bytes([0x00, 0x01, 0x02]))
    data_nack_on_bus = last_transfer_on_bus(i2c_analyser)
    lines_after_data_nack = (i2c_analyser.sda_is_high(), i2c_analyser.scl_is_high())
    status_after_data_nack = read_i2c_status(link, i2c)

    # 2. Send command 0 to 0x33 (no target) with Read Length 1.
    send_i2c(link, i2c, I2C_READ, FREE_ADDRESS, read_length=1)
    lines_after_address_nack = (i2c_analyser.sda_is_high(), i2c_analyser.scl_is_high())
    status_after_address_nack = read_i2c_status(link, i2c)

    # 3. After each, read I2C_CONTROLLER_STATUS and the line levels. Then restore the memory
    #    target and send command 0 to 0x50 with Read Length 4.
    i2c_fixture.restore_targets()
    restore_pattern(link, i2c, memory)
    point_at(link, i2c, memory, 0)
    final_read = i2c_read(link, i2c, MEMORY_ADDRESS, 4)

    # Checks
    check.equal("I2CC-044", data_nack.status, NACK, "status of the write to 0x44")
    check.equal("I2CC-044", data_nack.payload, b"", "payload of the write to 0x44")
    check.equal("I2CC-044", data_nack_on_bus, "START 0x44W 00 01 NACK STOP", "bus")
    check.equal(
        "I2CC-045", lines_after_data_nack, (True, True), "SDA and SCL high after the data NACK"
    )
    check.equal(
        "I2CC-045",
        lines_after_address_nack,
        (True, True),
        "SDA and SCL high after the address NACK",
    )
    check.equal(
        "I2CC-045", status_after_data_nack, 0x00, "I2C_CONTROLLER_STATUS after the data NACK"
    )
    check.equal(
        "I2CC-045", status_after_address_nack, 0x00, "I2C_CONTROLLER_STATUS after the address NACK"
    )
    check.equal("I2CC-045", final_read.status, Status.SUCCESS, "status of the final read")
    check.equal("I2CC-045", final_read.data, EEPROM_PATTERN[:4], "data of the final read")


# TS-WIRE-I2CC-022  Arbitration lost returns 0x41  [Mandatory when present]
# Covers: I2CC-010
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("multi_controller")
def test_arbitration_lost_returns_0x41(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_fixture: I2cFixture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   The hub supports multi-controller arbitration (decision 2026-11-26).  A part that does
    #   not has no ARBITRATION_RETRIES to write.

    # Steps
    # 1. Write ARBITRATION_RETRIES 0 and apply.
    configure_i2c(link, i2c, arbitration_retries=0)
    point_at(link, i2c, memory, 0)

    # 2. Make the fixture win arbitration on every attempt. Send command 0 to 0x50 with Read
    #    Length 1.
    i2c_fixture.lose_arbitration()
    lost = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # 3. Stop the fixture and send command 0 again.
    i2c_fixture.lose_arbitration(0)
    after = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    check.equal("I2CC-010", lost.status, ARBITRATION_LOST, "status while the fixture wins")
    check.equal("I2CC-010", lost.payload, b"", "payload while the fixture wins")
    check.equal("I2CC-010", after.status, Status.SUCCESS, "status after the fixture stops")
    check.equal("I2CC-010", after.data, EEPROM_PATTERN[:1], "data after the fixture stops")


# TS-WIRE-I2CC-023  Bus busy returns 0x42  [Mandatory when present]
# Covers: I2CC-040
# Run: manual
# Needs: usb-host, i2c-fixture
def test_bus_busy_returns_0x42(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_fixture: I2cFixture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    point_at(link, i2c, memory, 0)

    # Steps
    # 1. Make the fixture issue START and keep the bus held, with no STOP.
    i2c_fixture.hold_bus()

    # 2. Send command 0 to 0x50 with Read Length 1, twice.
    busy = [i2c_read(link, i2c, MEMORY_ADDRESS, 1) for _ in range(2)]

    # 3. Release the bus and send command 0 again.
    i2c_fixture.release_bus()
    after = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    for number, response in enumerate(busy, start=1):
        check.equal("I2CC-040", response.status, BUS_BUSY, f"status of request {number}")
        check.equal("I2CC-040", response.payload, b"", f"payload of request {number}")
    check.equal("I2CC-040", after.status, Status.SUCCESS, "status after the release")
    check.equal("I2CC-040", after.data, EEPROM_PATTERN[:1], "data after the release")


# TS-WIRE-I2CC-024  Channel 0 answers after a bus timeout  [Mandatory when present]
# Covers: I2CC-041
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_timeouts")
def test_channel_0_answers_after_a_bus_timeout(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_fixture: I2cFixture,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   The SCL and SDA timeouts are 10 ms.
    configure_i2c(link, i2c, scl_timeout_ms=TIMEOUT_MS, sda_timeout_ms=TIMEOUT_MS)
    point_at(link, i2c, memory, 0)

    # Steps
    # 1. Hold SCL low with the fixture and send command 0 to 0x50 with Read Length 1.
    i2c_fixture.hold_scl_low()
    timed_out = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # 2. Send a Channel 0 Short Read of OBMF_VER (offset 0x00, 2 bytes).
    obmf_version = read_register(link, OBMF_VER, 2)

    # 3. Release the line and send command 0 again.
    i2c_fixture.release_scl()
    after = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # Checks
    check.equal("I2CC-041", timed_out.status, BUS_TIMEOUT, "status of the first read")
    check.equal("I2CC-041", obmf_version, bytes([0x00, 0x01]), "OBMF_VER read on Channel 0")
    check.equal("I2CC-041", after.status, Status.SUCCESS, "status of the final read")
    check.equal("I2CC-041", after.data, EEPROM_PATTERN[:1], "data of the final read")


# TS-WIRE-I2CC-026  Bus timeout returns 0x40  [Mandatory when present]
# Covers: I2CC-009
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_timeouts")
@pytest.mark.usefixtures("memory")
def test_bus_timeout_returns_0x40(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   SCL_LOW_TIMEOUT_MS and SDA_LOW_TIMEOUT_MS are written as 10 and applied.
    configure_i2c(link, i2c, scl_timeout_ms=TIMEOUT_MS, sda_timeout_ms=TIMEOUT_MS)
    runs = {
        "a target stretches SCL without end": (i2c_fixture.hold_scl_low, i2c_fixture.release_scl),
        "a target holds SDA low after the transaction": (
            lambda: i2c_fixture.hold_sda_low(recoverable=True),
            i2c_fixture.release_sda,
        ),
        "SDA is stuck low": (
            lambda: i2c_fixture.hold_sda_low(recoverable=False),
            i2c_fixture.release_sda,
        ),
    }

    for run, (hold, release) in runs.items():
        # Steps
        # 1. Run three times: a target stretches SCL without end; a target holds SDA low after
        #    the transaction; SDA is stuck low.
        hold()

        # 2. In each run send command 0 to 0x50 with Read Length 1, twice.
        responses = [i2c_read(link, i2c, MEMORY_ADDRESS, 1) for _ in range(2)]
        release()

        # Checks
        for number, response in enumerate(responses, start=1):
            check.equal(
                "I2CC-009", response.status, BUS_TIMEOUT, f"status of request {number}, {run}"
            )
            check.equal("I2CC-009", response.payload, b"", f"payload of request {number}, {run}")


# TS-WIRE-I2CC-028  SCL low timeout limit  [Mandatory when present]
# Covers: I2CC-033
# Run: manual
# Needs: usb-host, i2c-fixture, i2c-analyser
@pytest.mark.requires("bus_timeouts", "timed_faults")
@pytest.mark.usefixtures("memory")
def test_scl_low_timeout_limit(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   SCL_LOW_TIMEOUT_MS is written as 20 and applied.
    configure_i2c(link, i2c, scl_timeout_ms=LONG_TIMEOUT_MS)

    # Steps
    # 1. Make the fixture stretch SCL without end.
    i2c_fixture.hold_scl_low()

    # 2. Send command 0 to 0x50 with Read Length 1. Time the response from the START on the bus.
    #    (The START is the moment the Host sent the request, to within the USB round trip.)
    started = time.monotonic()
    response = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
    seconds = time.monotonic() - started

    # Checks
    check.equal("I2CC-033", response.status, BUS_TIMEOUT, "status")
    check.equal("I2CC-033", response.payload, b"", "payload")
    check.in_range(
        "I2CC-033", seconds, LONG_TIMEOUT_MS / 1000, LONGEST_REPORT_S, "seconds to the response"
    )


# TS-WIRE-I2CC-029  SDA low timeout limit  [Mandatory when present]
# Covers: I2CC-034
# Run: manual
# Needs: usb-host, i2c-fixture, i2c-analyser
@pytest.mark.requires("bus_timeouts", "timed_faults")
@pytest.mark.usefixtures("memory")
def test_sda_low_timeout_limit(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   SDA_LOW_TIMEOUT_MS is written as 20 and applied.
    configure_i2c(link, i2c, sda_timeout_ms=LONG_TIMEOUT_MS)
    clear_i2c_status(link, i2c)

    # Steps
    # 1. Send command 0 to 0x50 with Read Length 1, which completes.
    completed = i2c_read(link, i2c, MEMORY_ADDRESS, 1)

    # 2. Make the fixture hold SDA low. Send the same request and time the response from SDA low.
    #    The clock starts before the fixture call, so the time is never shorter than the real
    #    interval and the lower-bound check below stays valid.
    started = time.monotonic()
    i2c_fixture.hold_sda_low()
    response = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
    seconds = time.monotonic() - started

    # 3. Read I2C_CONTROLLER_STATUS.
    status = read_i2c_status(link, i2c)

    # Checks
    check.equal("I2CC-034", completed.status, Status.SUCCESS, "status of the first read")
    check.equal("I2CC-034", response.status, BUS_TIMEOUT, "status of the affected request")
    check.equal(
        "I2CC-034", status & STATUS_SDA_LOW_TIMEOUT, STATUS_SDA_LOW_TIMEOUT, "SDA_LOW_TIMEOUT"
    )
    check.at_least(
        "I2CC-034", seconds, LONG_TIMEOUT_MS / 1000, "seconds from SDA low to the response"
    )


# TS-WIRE-I2CC-030  Timeout status bits stay set until cleared  [Mandatory when present]
# Covers: I2CC-017, I2CC-035
# Run: manual
# Needs: usb-host, i2c-fixture
@pytest.mark.requires("bus_timeouts")
@pytest.mark.usefixtures("memory")
def test_timeout_status_bits_stay_set_until_cleared(
    link: WireInterface, i2c: I2cControllerChannel, i2c_fixture: I2cFixture, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   SDA_LOW_TIMEOUT_MS and SCL_LOW_TIMEOUT_MS are written as 10 and applied.
    configure_i2c(link, i2c, scl_timeout_ms=TIMEOUT_MS, sda_timeout_ms=TIMEOUT_MS)
    runs = {
        "SDA": (
            "I2CC-017",
            i2c_fixture.hold_sda_low,
            i2c_fixture.release_sda,
            STATUS_SDA_LOW_TIMEOUT,
            STATUS_SCL_LOW_TIMEOUT,
        ),
        "SCL": (
            "I2CC-035",
            i2c_fixture.hold_scl_low,
            i2c_fixture.release_scl,
            STATUS_SCL_LOW_TIMEOUT,
            STATUS_SDA_LOW_TIMEOUT,
        ),
    }

    for line, (requirement, hold, release, own_bit, other_bit) in runs.items():
        # Steps
        # 1. Make the fixture hold SDA low. Send command 0 (status 0x40). Read the status.
        #    Release SDA, send a healthy read, read the status. Write 1 to CLEAR_STATUS, read it.
        # 2. Repeat with SCL held low in place of SDA.
        clear_i2c_status(link, i2c)
        hold()
        timed_out = i2c_read(link, i2c, MEMORY_ADDRESS, 1)
        status_after_timeout = read_i2c_status(link, i2c)
        release()
        i2c_read(link, i2c, MEMORY_ADDRESS, 1)
        status_after_healthy_read = read_i2c_status(link, i2c)
        clear_i2c_status(link, i2c)
        status_after_clear = read_i2c_status(link, i2c)

        # Checks
        check.equal(requirement, timed_out.status, BUS_TIMEOUT, f"status of the read, {line} run")
        trail = (status_after_timeout, status_after_healthy_read, status_after_clear)
        check.equal(
            requirement,
            [bool(status & own_bit) for status in trail],
            [True, True, False],
            f"{line}_LOW_TIMEOUT after the timeout, the healthy read and the clear",
        )
        check.equal(
            requirement,
            [bool(status & other_bit) for status in trail],
            [False, False, False],
            f"the other timeout bit, {line} run",
        )


# TS-WIRE-I2CC-031  Arbitration retries  [Mandatory when present]
# Covers: I2CC-036, I2CC-037
# Run: manual
# Needs: usb-host, i2c-fixture, i2c-analyser
@pytest.mark.requires("multi_controller")
def test_arbitration_retries(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_fixture: I2cFixture,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-fixture is connected to the bus.
    #   ARBITRATION_RETRIES is written as 2 and applied.
    configure_i2c(link, i2c, arbitration_retries=2)

    # Steps
    # 1. Make the fixture win the first two attempts only. Send command 0 to 0x50 with Read
    #    Length 2.
    point_at(link, i2c, memory, 0)
    i2c_fixture.lose_arbitration(2)
    i2c_analyser.clear()
    completes = i2c_read(link, i2c, MEMORY_ADDRESS, 2)
    attempts_that_complete = len(i2c_analyser.transfers())

    # 2. Make the fixture win the first three attempts (one try and two retries). Send the same
    #    request.
    i2c_fixture.lose_arbitration(3)
    i2c_analyser.clear()
    gives_up = i2c_read(link, i2c, MEMORY_ADDRESS, 2)
    attempts_that_give_up = len(i2c_analyser.transfers())

    # Checks
    check.equal("I2CC-037", completes.status, Status.SUCCESS, "status, fixture wins twice")
    check.equal("I2CC-037", completes.data, EEPROM_PATTERN[:2], "data, fixture wins twice")
    check.equal("I2CC-037", attempts_that_complete, 3, "attempts on the bus, fixture wins twice")
    check.equal("I2CC-036", gives_up.status, ARBITRATION_LOST, "status, fixture wins three times")
    check.equal("I2CC-036", gives_up.payload, b"", "payload, fixture wins three times")
    check.equal(
        "I2CC-036", attempts_that_give_up, 3, "attempts on the bus, fixture wins three times"
    )


# TS-WIRE-I2CC-033  Glitch filter suppresses narrow spikes  [Mandatory when present]
# Covers: I2CC-038
# Run: manual
# Needs: usb-host, i2c-injector, logic-analyser
@pytest.mark.requires("glitch_filter")
def test_glitch_filter_suppresses_narrow_spikes(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    i2c_injector: I2cInjector,
    i2c_analyser: I2cAnalyser,
    check: Checks,
) -> None:
    # Setup
    #   An I2C Controller channel is enabled; the memory target is at 0x50 and holds byte n = n
    #   (fixtures `i2c`, `memory`).  The i2c-injector injects the spikes.  The logic analyser is
    #   on SDA and SCL.

    # Steps
    # 1. Write GLITCH_FILTER_WIDTH_NS 100 and apply.
    configure_i2c(link, i2c, glitch_filter_ns=GLITCH_WIDTH_NS)

    # 2. Inject a 50 ns spike on SCL during a read of 4 bytes from 0x50 (command 0, Read
    #    Length 4). Repeat with the spike on SDA.
    reads = {}
    for line, inject in (("SCL", i2c_injector.spike_on_scl), ("SDA", i2c_injector.spike_on_sda)):
        # The target's pointer sits after the previous read. Point it back before the spike is
        # armed, because a spike acts on the next transfer.
        point_at(link, i2c, memory, 0)
        i2c_analyser.clear()
        inject(SPIKE_NS)
        response = i2c_read(link, i2c, MEMORY_ADDRESS, 4)
        reads[line] = (response, i2c_analyser.scl_pulses_in_last_transfer())

    # Checks
    for line, (response, pulses) in reads.items():
        check.equal("I2CC-038", response.status, Status.SUCCESS, f"status, spike on {line}")
        check.equal("I2CC-038", response.data, EEPROM_PATTERN[:4], f"data, spike on {line}")
        check.equal("I2CC-038", pulses, PULSES_OF_A_4_BYTE_READ, f"SCL pulses, spike on {line}")
