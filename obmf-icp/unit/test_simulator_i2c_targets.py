# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Targets that a test plays on the simulated I2C bus: SMBus block read, PEC that passes through,
targets added, answered, refused and removed, from the channel, the I2C fixture and the control
channel (``i2c-target``, ``i2c-log``)."""

from __future__ import annotations


import pytest
from simulator.bench import SimulatorBench
from simulator.control import FaultCommands
from simulator.i2c import BLOCK_READ, NACK, READ, RESPONSE, WRITE, WRITE_READ, I2cControllerChannel
from simulator.messages import Status
from simulator.testing import ManualClock, send_i2c_request as send
from utils.obmf.i2c import find_i2c_controller_channel, i2c_request
from utils.obmf.messages import parse_message
from utils.smbus import pec_of_read, pec_of_write
from utils.stimulus import I2cFixture
from utils.usb.usb import WireInterface

EEPROM, LAB, ALERT_RESPONSE = 0x50, 0x44, 0x0C
BLOCK = bytes([0x03, 0xA1, 0xB2, 0xC3])


def block_response(data: bytes) -> bytes:
    return RESPONSE.pack(BLOCK_READ, len(data), 0) + data


# ------------------------------------------------------------------------- SMBus block read
def test_block_read_returns_the_count_byte_and_the_data(i2c: I2cControllerChannel) -> None:
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x60, BLOCK)
    assert send(i2c, BLOCK_READ, EEPROM, bytes([0x60])) == (Status.SUCCESS, block_response(BLOCK))


def test_block_read_with_pec_returns_the_pec_the_target_computes(i2c: I2cControllerChannel) -> None:
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x60, BLOCK)
    status, payload = send(i2c, BLOCK_READ, EEPROM, bytes([0x60]), read=1)
    assert (status, payload) == (Status.SUCCESS, block_response(BLOCK + bytes([0xCC])))


def test_the_pec_of_a_block_process_call_covers_the_written_data(i2c: I2cControllerChannel) -> None:
    answer = bytes([0x02, 0x11, 0x22])
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x70, answer)
    write = bytes([0x70, 0x02, 0x11, 0x22])
    _, payload = send(i2c, BLOCK_READ, EEPROM, write, read=1)
    assert payload[-1] == pec_of_read(EEPROM, write, answer)


def test_a_wrong_pec_is_the_complement_and_can_be_made_right_again(
    i2c: I2cControllerChannel,
) -> None:
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x60, BLOCK)
    i2c.target(EEPROM).wrong_pec = True
    assert send(i2c, BLOCK_READ, EEPROM, bytes([0x60]), read=1)[1][-1] == 0xCC ^ 0xFF
    i2c.target(EEPROM).wrong_pec = False
    assert send(i2c, BLOCK_READ, EEPROM, bytes([0x60]), read=1)[1][-1] == 0xCC


def test_a_block_process_call_writes_the_block_and_returns_the_answer(
    i2c: I2cControllerChannel,
) -> None:
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x70, bytes([0x02, 0x11, 0x22]))
    status, payload = send(i2c, BLOCK_READ, EEPROM, bytes([0x70, 0x02, 0x11, 0x22]))
    assert (status, payload) == (Status.SUCCESS, block_response(bytes([0x02, 0x11, 0x22])))
    assert i2c.target(EEPROM).memory[0x70:0x73] == bytes([0x02, 0x11, 0x22])
    assert i2c.bus_log[-1].write == bytes([0x70, 0x02, 0x11, 0x22])


def test_a_memory_target_answers_a_block_read_from_its_memory(
    i2c: I2cControllerChannel, clock: ManualClock
) -> None:
    assert send(i2c, WRITE, EEPROM, bytes([0x60]) + BLOCK)[0] == Status.SUCCESS
    clock.now += 1  # the write cycle ends
    assert send(i2c, BLOCK_READ, EEPROM, bytes([0x60])) == (Status.SUCCESS, block_response(BLOCK))


def test_a_read_past_the_answer_returns_the_undriven_bus(i2c: I2cControllerChannel) -> None:
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x60, bytes([0x04, 0x01]))  # announces 4 bytes, sends 1
    _, payload = send(i2c, BLOCK_READ, EEPROM, bytes([0x60]))
    assert payload == block_response(bytes([0x04, 0x01, 0xFF, 0xFF, 0xFF]))


@pytest.mark.parametrize(
    ("write", "read"),
    [(b"", 0), (b"", 1), (bytes([0x60]), 2), (bytes([0x60]), 255)],
    ids=["no command code", "no command code, PEC", "read length 2", "read length 255"],
)
def test_a_block_read_that_the_specification_does_not_define_is_invalid(
    i2c: I2cControllerChannel, write: bytes, read: int
) -> None:
    assert send(i2c, BLOCK_READ, EEPROM, write, read) == (Status.INVALID, b"")


def test_a_block_that_does_not_fit_the_response_is_refused(i2c: I2cControllerChannel) -> None:
    i2c.add_target(EEPROM)
    i2c.target(EEPROM).answer(0x60, bytes([255]))  # 256 bytes with the count byte
    assert send(i2c, BLOCK_READ, EEPROM, bytes([0x60])) == (Status.SIZE_NOT_SUPPORTED, b"")
    assert i2c.bus_log[-1].outcome == "block does not fit the response"


def test_a_block_read_of_an_absent_target_is_not_acknowledged(i2c: I2cControllerChannel) -> None:
    assert send(i2c, BLOCK_READ, 0x33, bytes([0x60])) == (NACK, b"")


# --------------------------------------------------------------------------------------- PEC
def test_a_pec_byte_on_a_write_reaches_the_target_unchanged(i2c: I2cControllerChannel) -> None:
    body = bytes([0x50, 0x02, 0xCA, 0xFE])
    i2c.add_target(EEPROM)
    for pec in (pec_of_write(EEPROM, body), pec_of_write(EEPROM, body) ^ 0xFF):
        assert send(i2c, WRITE, EEPROM, body + bytes([pec]))[0] == Status.SUCCESS
        assert i2c.bus_log[-1].write == body + bytes([pec])
        assert i2c.target(EEPROM).memory[0x50:0x54] == bytes([0x02, 0xCA, 0xFE, pec])


def test_a_pec_byte_on_a_read_comes_back_unchanged_right_or_wrong(
    i2c: I2cControllerChannel,
) -> None:
    right = pec_of_read(EEPROM, bytes([0x30]), bytes([0x77]))
    i2c.add_target(EEPROM)
    for pec in (right, right ^ 0xFF):
        i2c.target(EEPROM).answer(0x30, bytes([0x77, pec]))
        status, payload = send(i2c, WRITE_READ, EEPROM, bytes([0x30]), read=2)
        assert (status, payload[RESPONSE.size :]) == (Status.SUCCESS, bytes([0x77, pec]))


# ---------------------------------------------------------------------------- lab targets
def test_a_lab_target_answers_at_a_new_address_and_holds_its_data(
    i2c: I2cControllerChannel,
) -> None:
    assert send(i2c, READ, LAB, read=1)[0] == NACK
    i2c.add_target(LAB, bytes([0xDE, 0xAD]))
    assert send(i2c, WRITE_READ, LAB, bytes([0x00]), read=2)[1][RESPONSE.size :] == bytes(
        [0xDE, 0xAD]
    )


def test_a_lab_target_replaces_the_target_of_the_config(i2c: I2cControllerChannel) -> None:
    i2c.add_target(EEPROM, bytes([0x99]))
    assert send(i2c, WRITE_READ, EEPROM, bytes([0x00]), read=1)[1][RESPONSE.size :] == b"\x99"
    i2c.restore_targets()
    assert send(i2c, WRITE_READ, EEPROM, bytes([0x00]), read=1)[1][RESPONSE.size :] == b"\x00"


def test_a_removed_target_is_not_acknowledged(i2c: I2cControllerChannel) -> None:
    i2c.remove_target(EEPROM)
    assert send(i2c, READ, EEPROM, read=1)[0] == NACK
    with pytest.raises(ValueError, match="no I2C target"):
        i2c.remove_target(EEPROM)


@pytest.mark.parametrize("address", [0x03, 0x0C, 0x78, 0x80])
def test_an_address_that_no_target_can_have_is_refused(
    i2c: I2cControllerChannel, address: int
) -> None:
    with pytest.raises(ValueError, match=r"[Aa]ddress"):
        i2c.add_target(address)


def test_preloading_beyond_the_memory_is_refused(i2c: I2cControllerChannel) -> None:
    with pytest.raises(ValueError, match="do not fit"):
        i2c.target(EEPROM).preload(250, bytes(10))


def test_a_lab_target_can_raise_an_alert_when_it_is_made_to(i2c: I2cControllerChannel) -> None:
    i2c.add_target(LAB)
    with pytest.raises(ValueError, match="cannot raise SMBALERT#"):
        i2c.raise_alert(LAB)
    i2c.add_target(LAB, alert=True)
    i2c.raise_alert(LAB)
    assert send(i2c, READ, ALERT_RESPONSE, read=1)[1][RESPONSE.size :] == bytes([LAB << 1])


def test_removing_the_alerting_target_lets_smbalert_go_high(i2c: I2cControllerChannel) -> None:
    levels: list[int] = []
    i2c.alert_line = levels.append
    i2c.raise_alert(0x48)
    i2c.remove_target(0x48)
    assert levels == [0, 1]


# ------------------------------------------------------------------------- a refused byte
def test_a_target_that_refuses_a_data_byte_gives_a_nack_and_stops_there(
    i2c: I2cControllerChannel,
) -> None:
    i2c.add_target(LAB)
    i2c.target(LAB).nack_at = 2
    assert send(i2c, WRITE, LAB, bytes([0x10, 0xAA, 0xBB, 0xCC])) == (NACK, b"")
    assert i2c.target(LAB).memory[0x10:0x13] == bytes([0xAA, 0, 0])  # the byte before was kept
    assert i2c.bus_log[-1].write == bytes([0x10, 0xAA, 0xBB])  # what was on the bus
    assert i2c.bus_log[-1].outcome == "data nack"


def test_a_refused_pointer_byte_leaves_the_memory_alone(i2c: I2cControllerChannel) -> None:
    i2c.add_target(LAB, bytes([0x55]))
    i2c.target(LAB).nack_at = 0
    assert send(i2c, WRITE, LAB, bytes([0x00, 0x01]))[0] == NACK
    assert i2c.target(LAB).memory[0] == 0x55


def test_a_refused_write_in_a_write_read_gives_no_read(i2c: I2cControllerChannel) -> None:
    i2c.add_target(LAB)
    i2c.target(LAB).nack_at = 0
    assert send(i2c, WRITE_READ, LAB, bytes([0x00]), read=2) == (NACK, b"")
    assert i2c.bus_log[-1].read == b""


def test_a_target_acknowledges_every_byte_again_when_the_refusal_is_lifted(
    i2c: I2cControllerChannel,
) -> None:
    i2c.add_target(LAB)
    i2c.target(LAB).nack_at = 1
    assert send(i2c, WRITE, LAB, bytes([0x00, 0x01, 0x02]))[0] == NACK
    i2c.target(LAB).nack_at = None
    assert send(i2c, WRITE, LAB, bytes([0x00, 0x01, 0x02]))[0] == Status.SUCCESS


# ----------------------------------------------------------- the fixture and the control channel
@pytest.fixture
def fixture(bench: SimulatorBench, link: WireInterface) -> I2cFixture:
    fixture = bench.i2c_fixture()
    assert fixture is not None
    return fixture


def wire_exchange(link: WireInterface, request: bytes) -> tuple[int, bytes]:
    """Status and payload of the response to one request, over the wire."""
    reply = link.exchange(request)
    assert reply is not None
    message = parse_message(reply.data)
    return message.status, message.payload


def test_the_fixture_plays_a_block_target_and_shows_the_bus(
    link: WireInterface, fixture: I2cFixture
) -> None:
    channel = find_i2c_controller_channel(link)
    pec = pec_of_read(EEPROM, bytes([0x60]), BLOCK)
    fixture.add_target(EEPROM)
    fixture.answer_with(EEPROM, 0x60, BLOCK)
    fixture.clear_transfers()
    request = i2c_request(channel, BLOCK_READ, EEPROM, b"\x60", 1)
    status, payload = wire_exchange(link, request)
    assert status == Status.SUCCESS
    assert payload[RESPONSE.size :] == BLOCK + bytes([pec])
    fixture.send_wrong_pec(EEPROM)
    status, payload = wire_exchange(link, request)
    assert status == Status.SUCCESS  # the Device cannot tell: the PEC is the target's to check
    assert payload[-1] == pec ^ 0xFF
    [first, second] = fixture.transfers()
    assert (first.address, first.write, first.read) == (
        EEPROM, b"\x60", BLOCK + bytes([pec]),
    )  # fmt: skip
    assert second.read[-1] == pec ^ 0xFF


def test_the_fixture_refuses_a_data_byte_and_writes_memory(
    link: WireInterface, fixture: I2cFixture
) -> None:
    channel = find_i2c_controller_channel(link)
    fixture.add_target(LAB)
    fixture.nack_data_byte(LAB, 1)
    assert wire_exchange(link, i2c_request(channel, WRITE, LAB, b"\x00\x01\x02"))[0] == NACK
    fixture.nack_data_byte(LAB, None)
    fixture.write_target_memory(LAB, 0x20, b"\x07\x08")
    status, payload = wire_exchange(link, i2c_request(channel, WRITE_READ, LAB, b"\x20", 2))
    assert (status, payload[RESPONSE.size :]) == (Status.SUCCESS, b"\x07\x08")


def test_release_all_puts_the_targets_back(link: WireInterface, fixture: I2cFixture) -> None:
    channel = find_i2c_controller_channel(link)
    fixture.remove_target(EEPROM)
    fixture.add_target(LAB)
    fixture.release_all()
    assert (
        wire_exchange(link, i2c_request(channel, READ, EEPROM, read_length=1))[0] == Status.SUCCESS
    )
    assert wire_exchange(link, i2c_request(channel, READ, LAB, read_length=1))[0] == NACK


def test_the_control_channel_programs_a_block_target(
    link: WireInterface, commands: FaultCommands
) -> None:
    channel = find_i2c_controller_channel(link)
    assert commands.execute("i2c-target add 0x50").startswith("ok")
    assert commands.execute("i2c-target answer 0x50 0x60 03 a1 b2 c3").startswith("ok")
    commands.execute("i2c-log-clear")
    status, payload = wire_exchange(link, i2c_request(channel, BLOCK_READ, EEPROM, b"\x60", 1))
    assert (status, payload[RESPONSE.size :]) == (Status.SUCCESS, BLOCK + b"\xcc")
    assert commands.execute("i2c-log 1") == "ok 0x50 W[60] R[03 a1 b2 c3 cc] 400kHz ok"
    assert commands.execute("i2c-target pec 0x50 wrong").startswith("ok")
    status, payload = wire_exchange(link, i2c_request(channel, BLOCK_READ, EEPROM, b"\x60", 1))
    assert payload[-1] == 0xCC ^ 0xFF
    assert commands.execute("i2c-target pec 0x50 sideways").startswith("error")


def test_the_control_channel_refuses_a_byte_and_lifts_the_refusal(
    link: WireInterface, commands: FaultCommands
) -> None:
    channel = find_i2c_controller_channel(link)
    commands.execute("i2c-target add 0x44")
    commands.execute("i2c-target nack-byte 0x44 1")
    assert wire_exchange(link, i2c_request(channel, WRITE, LAB, b"\x00\x01\x02"))[0] == NACK
    assert "data nack" in commands.execute("i2c-log 1")
    commands.execute("i2c-target nack-byte 0x44 off")
    assert wire_exchange(link, i2c_request(channel, WRITE, LAB, b"\x00\x01\x02"))[0] == 0


def test_the_control_channel_loads_memory_lists_removes_and_restores(
    link: WireInterface, commands: FaultCommands
) -> None:
    channel = find_i2c_controller_channel(link)
    commands.execute("i2c-target add 0x44")
    commands.execute("i2c-target memory 0x44 0x10 aa bb")
    status, payload = wire_exchange(link, i2c_request(channel, WRITE_READ, LAB, b"\x10", 2))
    assert payload[RESPONSE.size :] == b"\xaa\xbb"
    assert "0x44 lab target" in commands.execute("i2c-target list")
    commands.execute("i2c-target remove 0x44")
    assert wire_exchange(link, i2c_request(channel, READ, LAB, read_length=1))[0] == NACK
    commands.execute("i2c-target remove 0x50")
    assert commands.execute("i2c-target restore").startswith("ok")
    assert "0x50 scratch EEPROM" in commands.execute("i2c-target list")


def test_i2c_release_also_restores_the_targets(commands: FaultCommands) -> None:
    commands.execute("i2c-target add 0x44")
    commands.execute("i2c-release")
    assert "0x44" not in commands.execute("i2c-target list")


def test_the_bus_log_command_is_empty_after_it_is_cleared(commands: FaultCommands) -> None:
    commands.execute("i2c-log-clear")
    assert commands.execute("i2c-log") == "ok the bus log is empty"


@pytest.mark.parametrize(
    "line",
    [
        "i2c-target",
        "i2c-target nonsense",
        "i2c-target add",
        "i2c-target add 0x0c",  # the Alert Response Address
        "i2c-target add 0x44 zz",
        "i2c-target remove 0x44",  # nothing there
        "i2c-target remove",
        "i2c-target memory 0x50 0x10",
        "i2c-target memory 0x50 0xF8 00 01 02 03 04 05 06 07 08 09 0a 0b",
        "i2c-target answer 0x50",
        "i2c-target answer 0x44 0x60 03",  # nothing there
        "i2c-target nack-byte 0x50",
        "i2c-target restore now",
        "i2c-log 1 2",
        "i2c-log-clear now",
    ],
)
def test_a_bad_target_command_is_refused(commands: FaultCommands, line: str) -> None:
    assert commands.execute(line).startswith("error")
