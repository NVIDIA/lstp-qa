# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The logic analyser decoders, on waveforms that the tests draw sample by sample.

Nothing here was captured from a bus: the drawings follow the I2C-bus specification (UM10204) and
the UART frame format.  They show that the decoder reads what the drawing says; whether an
analyser samples cleanly enough is for the bench.
"""

from __future__ import annotations

import pytest
from utils.analyser.decode import decode_i2c, uart_bit_time_s
from utils.analyser.waveform import Waveform, channel_bit_order

SAMPLERATE_HZ = 4_000_000
PERIOD = 40  # samples in one SCL period: 100 kHz at 4 MS/s
HALF = PERIOD // 2
SCL, SDA = "D0", "D1"


class Drawing:
    """An I2C bus drawn one state at a time: SCL is bit 0 and SDA is bit 1 of each sample."""

    def __init__(self) -> None:
        self.samples = bytearray()
        self.scl, self.sda = 1, 1

    def hold(self, samples: int) -> None:
        self.samples += bytes([self.scl | self.sda << 1]) * samples

    def idle(self, samples: int = 20) -> None:
        self.scl, self.sda = 1, 1
        self.hold(samples)

    def start(self) -> None:
        self.sda = 0  # SDA falls while SCL is high
        self.hold(HALF)
        self.scl = 0
        self.hold(HALF // 2)

    def bit(self, level: int) -> None:
        self.sda = level
        self.hold(HALF // 2)
        self.scl = 1
        self.hold(HALF)
        self.scl = 0
        self.hold(HALF // 2)

    def byte(self, value: int, acknowledge: bool = True) -> None:
        for position in range(7, -1, -1):
            self.bit(value >> position & 1)
        self.bit(0 if acknowledge else 1)

    def repeated_start(self) -> None:
        self.sda = 1
        self.hold(HALF // 2)
        self.scl = 1  # the clock pulse that carries no data
        self.hold(HALF)
        self.sda = 0
        self.hold(HALF)
        self.scl = 0
        self.hold(HALF // 2)

    def stop(self) -> None:
        self.sda = 0
        self.hold(HALF // 2)
        self.scl = 1  # the clock pulse that carries no data
        self.hold(HALF)
        self.sda = 1  # SDA rises while SCL is high
        self.hold(HALF)

    def waveform(self) -> Waveform:
        return Waveform(SAMPLERATE_HZ, bytes(self.samples), (SCL, SDA))


def write_transfer(address: int, data: bytes, *, acknowledge_address: bool = True) -> Drawing:
    drawing = Drawing()
    drawing.idle()
    drawing.start()
    drawing.byte(address << 1, acknowledge_address)
    if acknowledge_address:
        for value in data:
            drawing.byte(value)
    drawing.stop()
    drawing.idle()
    return drawing


def test_a_write_to_a_target_that_answers() -> None:
    decoded = decode_i2c(write_transfer(0x50, b"\x00\xaa").waveform(), SCL, SDA)

    (transfer,) = [item.transfer for item in decoded.transfers]
    assert (transfer.address, transfer.write, transfer.read) == (0x50, b"\x00\xaa", b"")
    assert (transfer.outcome, transfer.reads, transfer.no_stop) == ("ok", False, False)


def test_a_write_to_an_address_that_nobody_answers_is_a_nack() -> None:
    drawing = write_transfer(0x51, b"\x00", acknowledge_address=False)

    (transfer,) = [item.transfer for item in decode_i2c(drawing.waveform(), SCL, SDA).transfers]

    assert (transfer.address, transfer.outcome) == (0x51, "nack")


def test_a_data_byte_that_is_refused_is_a_data_nack() -> None:
    drawing = Drawing()
    drawing.idle()
    drawing.start()
    drawing.byte(0x50 << 1)
    drawing.byte(0x10)
    drawing.byte(0x11, acknowledge=False)
    drawing.stop()
    drawing.idle()

    (transfer,) = [item.transfer for item in decode_i2c(drawing.waveform(), SCL, SDA).transfers]

    assert (transfer.write, transfer.outcome) == (b"\x10\x11", "data nack")


def test_a_write_then_a_read_joined_by_a_repeated_start_is_one_transfer() -> None:
    drawing = Drawing()
    drawing.idle()
    drawing.start()
    drawing.byte(0x50 << 1)
    drawing.byte(0x20)
    drawing.repeated_start()
    drawing.byte(0x50 << 1 | 1)
    drawing.byte(0xC3)
    drawing.byte(0x7E, acknowledge=False)  # the controller refuses the last byte it reads
    drawing.stop()
    drawing.idle()

    (decoded,) = decode_i2c(drawing.waveform(), SCL, SDA).transfers

    transfer = decoded.transfer
    assert (transfer.write, transfer.read) == (b"\x20", b"\xc3\x7e")
    assert (transfer.reads, transfer.no_stop, transfer.outcome) == (True, True, "ok")


def test_two_transfers_come_out_in_order() -> None:
    drawing = write_transfer(0x50, b"\x01")
    drawing.start()
    drawing.byte(0x51 << 1 | 1)
    drawing.byte(0x99, acknowledge=False)
    drawing.stop()
    drawing.idle()

    transfers = [item.transfer for item in decode_i2c(drawing.waveform(), SCL, SDA).transfers]

    assert [(t.address, t.write, t.read) for t in transfers] == [
        (0x50, b"\x01", b""),
        (0x51, b"", b"\x99"),
    ]


def test_the_clock_is_measured_from_the_edges() -> None:
    (decoded,) = decode_i2c(write_transfer(0x50, b"\x00\x01").waveform(), SCL, SDA).transfers

    assert decoded.transfer.scl_khz == 100


def test_a_transfer_has_nine_clock_pulses_for_each_byte() -> None:
    (decoded,) = decode_i2c(write_transfer(0x50, b"\x00\x01").waveform(), SCL, SDA).transfers

    assert (
        decoded.scl_pulses == 3 * 9
    )  # the address and two data bytes; the pulse before STOP carries nothing


def test_clock_pulses_outside_a_transfer_are_counted_apart() -> None:
    drawing = Drawing()
    drawing.idle()
    for _ in range(9):  # a bus recovery: nine clocks with SDA released
        drawing.scl = 0
        drawing.hold(HALF)
        drawing.scl = 1
        drawing.hold(HALF)
    drawing.idle()

    decoded = decode_i2c(drawing.waveform(), SCL, SDA)

    assert decoded.transfers == []
    assert decoded.clock_pulses().count == 9
    assert decoded.clock_pulses().khz == 100


def test_the_idle_levels_are_the_levels_at_the_end() -> None:
    drawing = Drawing()
    drawing.idle()
    drawing.scl = 0  # a controller that holds SCL low at the end of the capture
    drawing.hold(50)

    decoded = decode_i2c(drawing.waveform(), SCL, SDA)

    assert (decoded.scl_high_at_end, decoded.sda_high_at_end) == (False, True)


def uart_waveform(bit_samples: float, frames: int = 16) -> Waveform:
    """TX sending 0x55 at 8N1 ``frames`` times, a bit lasting ``bit_samples`` samples."""
    bits = [1] * 4
    for _ in range(frames):
        bits += [0] + [1, 0, 1, 0, 1, 0, 1, 0] + [1]
    bits += [1] * 4
    samples = bytearray()
    for index, level in enumerate(bits):
        wanted = round((index + 1) * bit_samples) - len(samples)
        samples += bytes([level]) * wanted
    return Waveform(SAMPLERATE_HZ, bytes(samples), ("D4",))


@pytest.mark.parametrize("baud", [9600, 115200, 230400])
def test_the_bit_time_of_a_0x55_stream_is_found_within_a_percent(baud: int) -> None:
    waveform = uart_waveform(SAMPLERATE_HZ / baud)

    measured = uart_bit_time_s(waveform, "D4")

    assert measured == pytest.approx(1 / baud, rel=0.01)


def test_a_line_that_never_moved_has_no_bit_time() -> None:
    waveform = Waveform(SAMPLERATE_HZ, b"\x01" * 1000, ("D4",))

    with pytest.raises(ValueError, match="nothing was transmitted"):
        uart_bit_time_s(waveform, "D4")


def test_channels_are_bit_positions_by_their_number() -> None:
    assert channel_bit_order(["D7", "D2", "D10"]) == ("D2", "D7", "D10")
    with pytest.raises(ValueError, match="no number"):
        channel_bit_order(["SCL"])


def test_edges_and_levels_of_a_waveform() -> None:
    waveform = Waveform(1_000_000, bytes([0, 0, 1, 1, 1, 0, 1]), ("A0",))

    assert [(edge.sample, edge.level) for edge in waveform.edges("A0")] == [(2, 1), (5, 0), (6, 1)]
    assert waveform.levels_seen("A0") == [0, 1, 0, 1]
    assert waveform.final_level("A0") == 1
    assert waveform.run_lengths("A0") == [3, 1]
