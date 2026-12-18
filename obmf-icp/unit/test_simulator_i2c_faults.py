# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""I2C faults, end to end: a command line (or the I2C fixture) arms the fault, and a request on
the wire gets the status that the fault is meant to produce."""

from __future__ import annotations

import pytest
from simulator.bench import SimulatorBench
from simulator.control import FaultCommands
from utils.obmf.i2c import I2cControllerChannel, find_i2c_controller_channel, read_request
from utils.obmf.messages import parse_message
from utils.stimulus import I2cFixture
from utils.usb.usb import WireInterface

EEPROM = 0x50
TIMEOUT, BUS_TIMEOUT, ARBITRATION_LOST, BUS_BUSY, NACK = 0x02, 0x40, 0x41, 0x42, 0x43
SUCCESS = 0x00


@pytest.fixture
def controller(link: WireInterface) -> I2cControllerChannel:
    return find_i2c_controller_channel(link)


@pytest.fixture
def fixture(bench: SimulatorBench, link: WireInterface) -> I2cFixture:
    fixture = bench.i2c_fixture()
    assert fixture is not None
    return fixture


def read_status(
    link: WireInterface, controller: I2cControllerChannel, address: int = EEPROM
) -> int:
    reply = link.exchange(read_request(controller, address, 1))
    assert reply is not None
    return parse_message(reply.data).status


# ---- the command lines
def test_a_command_holds_scl_low_until_every_fault_is_released(
    link: WireInterface, controller: I2cControllerChannel, commands: FaultCommands
) -> None:
    assert commands.execute("i2c-fault scl-low").startswith("ok")
    assert read_status(link, controller) == TIMEOUT
    assert commands.execute("i2c-release").startswith("ok every I2C fault is released")
    assert read_status(link, controller) == SUCCESS


def test_a_command_makes_the_bus_busy(
    link: WireInterface, controller: I2cControllerChannel, commands: FaultCommands
) -> None:
    commands.execute("i2c-fault bus-busy")
    assert read_status(link, controller) == BUS_BUSY


def test_a_command_refuses_a_number_of_requests(
    link: WireInterface, controller: I2cControllerChannel, commands: FaultCommands
) -> None:
    commands.execute("i2c-fault nack 2")
    assert [read_status(link, controller) for _ in range(3)] == [NACK, NACK, SUCCESS]


def test_a_command_loses_arbitration_and_the_default_has_no_retries(
    link: WireInterface, controller: I2cControllerChannel, commands: FaultCommands
) -> None:
    commands.execute("i2c-fault arbitration 1")
    assert read_status(link, controller) == ARBITRATION_LOST
    assert read_status(link, controller) == SUCCESS


def test_status_lists_the_i2c_faults_that_are_armed(commands: FaultCommands) -> None:
    commands.execute("i2c-fault sda-stuck")
    commands.execute("i2c-fault nack")
    status = commands.execute("status")
    assert "I2C: SDA stuck low (permanent)" in status
    assert "I2C: every request(s) not acknowledged" in status
    commands.execute("i2c-release")
    assert commands.execute("status") == "ok armed: nothing"


@pytest.mark.parametrize(
    "line",
    [
        "i2c-fault",
        "i2c-fault nonsense",
        "i2c-fault nack 0",
        "i2c-fault nack many",
        "i2c-fault alert",
        "i2c-fault alert 0x50",  # an EEPROM cannot alert
        "i2c-release now",
    ],
)
def test_a_bad_i2c_command_is_refused(commands: FaultCommands, line: str) -> None:
    assert commands.execute(line).startswith("error")


def test_a_command_raises_an_alert_that_the_alert_response_address_answers(
    link: WireInterface, controller: I2cControllerChannel, commands: FaultCommands
) -> None:
    assert commands.execute("i2c-fault alert 0x48").startswith("ok")
    reply = link.exchange(read_request(controller, 0x0C, 1))
    assert reply is not None
    message = parse_message(reply.data)
    assert message.status == SUCCESS and message.payload[-1] == 0x48 << 1


# ---- the I2C fixture does the same for a test
def test_the_fixture_holds_and_releases_scl_and_sda(
    link: WireInterface, controller: I2cControllerChannel, fixture: I2cFixture
) -> None:
    fixture.hold_scl_low()
    assert read_status(link, controller) == TIMEOUT
    fixture.release_scl()
    fixture.hold_sda_low()
    assert read_status(link, controller) == TIMEOUT
    fixture.release_sda()
    assert read_status(link, controller) == SUCCESS


def test_the_fixture_claims_the_bus_and_gives_it_back(
    link: WireInterface, controller: I2cControllerChannel, fixture: I2cFixture
) -> None:
    fixture.hold_bus()
    assert read_status(link, controller) == BUS_BUSY
    fixture.release_bus()
    assert read_status(link, controller) == SUCCESS


def test_the_fixture_refuses_requests_and_release_all_ends_it(
    link: WireInterface, controller: I2cControllerChannel, fixture: I2cFixture
) -> None:
    fixture.nack_requests()
    fixture.lose_arbitration()
    assert read_status(link, controller) == NACK  # the NACK comes first
    fixture.release_all()
    assert read_status(link, controller) == SUCCESS
