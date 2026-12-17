# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The I2C helpers that the wire tests are written with: the text of a bus sequence, the
configuration record, and the response to a Host Notify.

A test compares the bus with a string such as ``START 0x50W 20 STOP``.  If the helper that writes
that string were wrong in the same way as the one that reads the analyser, every test would pass
and none would show anything, so the strings are pinned here.
"""

from __future__ import annotations

import struct

from utils.obmf.i2c import answer_host_notify
from utils.obmf.i2c_memory import bus_read, bus_write, bus_write_read, describe_bus, pattern_of
from utils.obmf.i2c_registers import CONFIG_SIZE, I2cConfiguration
from utils.obmf.messages import Message, Status, parse_message
from utils.stimulus import BusTransfer


def transfer(**fields: object) -> BusTransfer:
    defaults = {
        "address": 0x50,
        "write": b"",
        "read": b"",
        "scl_khz": 400,
        "outcome": "ok",
        "reads": False,
        "no_stop": False,
    }
    return BusTransfer(**{**defaults, **fields})


def test_a_write_is_start_address_bytes_stop() -> None:
    assert bus_write(0x50, b"\x20\xa5") == "START 0x50W 20 A5 STOP"
    assert describe_bus(transfer(write=b"\x20\xa5")) == bus_write(0x50, b"\x20\xa5")


def test_a_read_is_start_address_bytes_stop() -> None:
    assert bus_read(0x50, b"\x00\x01") == "START 0x50R 00 01 STOP"
    assert describe_bus(transfer(read=b"\x00\x01", reads=True)) == bus_read(0x50, b"\x00\x01")


def test_a_write_read_has_a_stop_between_the_phases() -> None:
    expected = "START 0x50W 20 STOP START 0x50R 20 21 STOP"
    assert bus_write_read(0x50, b"\x20", b"\x20\x21") == expected
    assert describe_bus(transfer(write=b"\x20", read=b"\x20\x21", reads=True)) == expected


def test_a_write_read_without_stop_has_a_repeated_start() -> None:
    expected = "START 0x50W 20 RSTART 0x50R 20 STOP"
    assert bus_write_read(0x50, b"\x20", b"\x20", repeated_start=True) == expected
    record = transfer(write=b"\x20", read=b"\x20", reads=True, no_stop=True)
    assert describe_bus(record) == expected


def test_an_address_only_write_has_no_data_byte() -> None:
    assert describe_bus(transfer()) == "START 0x50W STOP"


def test_an_address_nack_shows_nack_after_the_address() -> None:
    assert describe_bus(transfer(address=0x33, outcome="nack", reads=True)) == (
        "START 0x33R NACK STOP"
    )


def test_a_data_nack_shows_nack_after_the_bytes_that_went_out() -> None:
    record = transfer(write=b"\x10\x20", outcome="data nack")
    assert describe_bus(record) == "START 0x50W 10 20 NACK STOP"


def test_a_request_that_never_reached_the_bus_shows_why() -> None:
    assert describe_bus(transfer(outcome="timeout: SDA held low")) == "timeout: SDA held low"


def test_the_configuration_record_round_trips() -> None:
    record = I2cConfiguration(
        speed_code=1,
        options=0x0F,
        glitch_filter_ns=50,
        scl_timeout_ms=10,
        sda_timeout_ms=20,
        arbitration_retries=3,
    )
    packed = record.pack()
    assert len(packed) == CONFIG_SIZE
    assert I2cConfiguration.parse(packed) == record


def test_the_configuration_record_uses_the_field_offsets_of_the_spec() -> None:
    record = I2cConfiguration(1, 2, 0x0403, 5, 6, 7)
    assert record.pack() == struct.pack("<BBHBBB", 1, 2, 0x0403, 5, 6, 7)


def test_a_pattern_of_one_seed_differs_from_the_memory_pattern_and_from_another_seed() -> None:
    assert pattern_of(16) != bytes(range(16))
    assert pattern_of(16, seed=1) != pattern_of(16, seed=2)
    assert len(pattern_of(200)) == 200


class RecordingLink:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def send_message(self, data: bytes) -> None:
        self.sent.append(data)


def test_the_host_notify_response_is_command_4_with_read_length_0() -> None:
    link = RecordingLink()
    request = Message(channel=3, rq_resp=0, status=0, size=6, payload=b"", raw=b"")
    answer_host_notify(link, request)  # type: ignore[arg-type]
    (raw,) = link.sent
    response = parse_message(raw)
    assert response.channel == 3
    assert response.rq_resp == 1
    assert response.status == Status.SUCCESS
    # The command byte and the response bit are the spec's numbers, written out: a wrong constant
    # in the helper must not change the expectation with it.
    assert response.payload == bytes([4, 0, 0, 0])
    assert raw[1] & 0x80
