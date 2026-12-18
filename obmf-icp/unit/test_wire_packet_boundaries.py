# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exercise the wire cases on a full-speed link with different Bulk IN and OUT sizes."""

from __future__ import annotations

from dataclasses import replace

import pytest
from unit.fake_device import FakeTransport
from utils.checks import Checks
from utils.obmf.faults import Fault, cut_write_short, inject, send_oversized_write
from utils.obmf.messages import HEADER, MMIO_SHORT_WRITE, RESPONSE_BIT, parse_message
from utils.usb.usb import Speed, WireInterface
from wire.stress import test_packet_boundaries as sweep
from wire.usb import test_packet_size as packets


class ScratchTransport(FakeTransport):
    """Channel 0 scratch storage that can ACK and silently drop a chosen write."""

    def __init__(self, out_size: int = 32) -> None:
        super().__init__(mps=64, out_mps=out_size, speed=Speed.FULL)
        self.out_size = out_size
        self.pending = bytearray()
        self.storage = bytearray(1024)
        self.write_sizes: list[int] = []
        self.read_sizes: list[int] = []
        self.drop_write: int | None = None

    def bulk_out(self, endpoint: int, data: bytes) -> None:
        super().bulk_out(endpoint, data)
        self.pending.extend(data)
        if len(data) == self.out_size:
            return
        request = parse_message(bytes(self.pending))
        self.pending.clear()
        offset = int.from_bytes(request.payload[2:6], "little")
        payload = request.payload[:2]
        if request.command == MMIO_SHORT_WRITE:
            self.write_sizes.append(len(request.raw))
            if len(self.write_sizes) != self.drop_write:
                written = request.payload[6:]
                self.storage[offset : offset + len(written)] = written
        else:
            length = int.from_bytes(request.payload[6:8], "little")
            self.read_sizes.append(length)
            payload += self.storage[offset : offset + length]
        reply = HEADER.pack(0, RESPONSE_BIT, len(payload)) + payload
        for start in range(0, len(reply) + 1, 64):
            self.in_packets.append(reply[start : start + 64])


@pytest.mark.parametrize("out_size", [8, 32])
def test_exact_multiples_use_the_out_endpoint(
    monkeypatch: pytest.MonkeyPatch, out_size: int
) -> None:
    transport = ScratchTransport(out_size)
    monkeypatch.setattr(packets, "find_writable_region", lambda link, size: 0x40)
    transport.storage[:2] = b"\x00\x01"
    check = Checks()
    with WireInterface(transport) as link:
        packets.test_zero_length_packet_ends_an_exact_multiple_request(link, check)
    check.assert_all()
    assert transport.write_sizes == [max(16, out_size), 2 * out_size]


def test_multi_packet_read_uses_in_and_write_uses_out(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = ScratchTransport()
    monkeypatch.setattr(packets, "find_writable_region", lambda link, size: 0x40)
    check = Checks()
    with WireInterface(transport) as link:
        packets.test_messages_longer_than_one_packet(link, check)
    check.assert_all()
    assert transport.read_sizes[0] == 64 + 7 - 6
    assert transport.write_sizes == [2 * 32 + 1]


def test_sweep_detects_a_lost_shorter_write_in_the_next_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = ScratchTransport()
    transport.drop_write = 6
    monkeypatch.setattr(sweep, "find_writable_region", lambda link, size: 0x40)
    monkeypatch.setattr(sweep, "ROUND_COUNT", 2)
    monkeypatch.setattr(sweep, "SILENCE_WINDOW_S", 0.001)
    check = Checks()
    with WireInterface(transport) as link:
        descriptor = replace(link.functional(), w_max_wr_transfer_size=64)
        monkeypatch.setattr(link, "functional", lambda: descriptor)
        sweep.test_packet_boundary_sweep_host_to_device(link, check)
    assert transport.write_sizes == [31, 32, 33, 63, 64] * 2
    assert len(check.failures()) == 1
    assert "actual [31]" in check.failures()[0]


def test_unfinished_packet_is_one_full_out_packet_without_a_zlp() -> None:
    transport = ScratchTransport()
    with WireInterface(transport) as link:
        assert not inject(link, Fault.UNFINISHED_PACKET)
    assert transport.out_packets == [bytes(32)]


def test_cut_write_stops_after_two_out_packets() -> None:
    transport = ScratchTransport()
    with WireInterface(transport) as link:
        cut_write_short(link, 0x40, packets=2.5)
    assert [len(packet) for packet in transport.out_packets] == [32, 32]


def test_oversized_write_exceeds_the_limit_by_one_out_packet() -> None:
    transport = FakeTransport(mps=64, out_mps=32, speed=Speed.FULL)
    with WireInterface(transport) as link:
        send_oversized_write(link, 0x40, b"test")
    assert [len(packet) for packet in transport.out_packets] == [32] * 33 + [0]
