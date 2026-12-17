# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""STRS-006 and STRS-016 measure accepted Serial characters, not offered traffic."""

from __future__ import annotations

from itertools import count
from types import SimpleNamespace

import pytest
from simulator.bench import DEFAULT_CONFIG, SimulatorBench
from simulator.uart import SerialChannel as SimulatedSerial
from unit.fake_device import FakeTransport
from utils.checks import Checks
from utils.device_config import load_device_config
from utils.obmf import traffic
from utils.obmf.channel0 import write_default_configuration
from utils.obmf.errors import ObmfError
from utils.obmf.messages import Status, short_read
from utils.obmf.multichannel import find_data_channels
from utils.obmf.serial import SerialChannel, transmit_request
from utils.usb.usb import WireInterface
from wire.stress import test_benchmarks, test_combined_load

SERIAL = SerialChannel(number=5, base=0, max_request=11, max_response=3)
REQUEST = transmit_request(SERIAL, b"abcdefgh")


@pytest.fixture(autouse=True)
def measurement_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Advance only the benchmark clock, leaving USB timeouts on real time."""
    ticks = count()
    monkeypatch.setattr(traffic, "time", SimpleNamespace(monotonic=lambda: next(ticks) / 1000))
    monkeypatch.setattr(test_benchmarks, "MEASUREMENT_TIME_S", 0.01)
    monkeypatch.setattr(test_combined_load, "MEASUREMENT_TIME_S", 0.01)


@pytest.fixture
def hub():
    bench = SimulatorBench()
    with bench.open() as link:
        write_default_configuration(link)
        channels = find_data_channels(link, load_device_config(DEFAULT_CONFIG))
        yield link, channels, bench.device().channel_of_type(SimulatedSerial)


def test_aggregate_counts_serial_by_channel_even_when_replies_arrive_reversed() -> None:
    transport = FakeTransport(mps=64)
    transport.in_packets.append(b"\x05\x80\x03\x00\x01\x03\x00")  # NACK, three accepted
    transport.in_packets.append(b"\x00\x80\x04\x00\x00\x00AB")
    with WireInterface(transport) as link:
        requests = [short_read(0, 2), REQUEST]
        rate = traffic.throughput(link, requests, serial_channel=5, seconds=0.002)
    # One round: the Channel 0 request and reply payloads, plus three Serial characters.
    assert rate.payload_bytes_per_second == pytest.approx((8 + 4 + 3) / 0.003)


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (b"\x05\x83\x00\x00", "status 0x03"),
        (b"\x05\x80\x02\x00\x01\x00", "require 3 bytes"),
        (b"\x05\x80\x03\x00\x01\x09\x00", "only 8 sent"),
        (b"\x05\x80\x03\x00\x00\x02\x00", "ACK accepted only"),
        (b"\x05\x80\x03\x00\x01\x08\x00", "NACK accepted all"),
        (b"\x04\x80\x03\x00\x00\x08\x00", "unexpected response"),
    ],
)
def test_invalid_reply_cannot_earn_bandwidth(reply: bytes, error: str) -> None:
    transport = FakeTransport(mps=64)
    transport.in_packets.append(reply)
    with WireInterface(transport) as link, pytest.raises(ObmfError, match=error):
        traffic.throughput(link, [REQUEST], serial_channel=5, seconds=0.002)


@pytest.mark.parametrize("together", [False, True])
def test_partial_acceptance_counts_only_accepted_bytes(
    hub, monkeypatch: pytest.MonkeyPatch, together: bool
) -> None:
    link, channels, serial = hub
    monkeypatch.setattr(serial, "handle", lambda payload: (Status.SUCCESS, b"\x01\x03\x00"))
    result = traffic.channel_rates(link, channels, together=together, seconds=0.01)

    assert not result.mismatches
    rate = result.rates["serial"]
    assert rate.requests_per_second > 0
    assert rate.payload_bytes_per_second == pytest.approx(3 * rate.requests_per_second)


def test_error_status_is_a_mismatch_not_a_count(hub, monkeypatch: pytest.MonkeyPatch) -> None:
    link, channels, serial = hub
    monkeypatch.setattr(serial, "handle", lambda payload: (Status.NOT_READY, b""))
    result = traffic.channel_rates(link, channels, together=True, seconds=0.01)
    assert set(result.mismatches) == {"serial: status 0x03"}
    assert result.rates["serial"].payload_bytes_per_second == 0


@pytest.mark.parametrize("on_simulator", [False, True])
def test_zero_acceptance_fails_both_benchmarks(
    hub, monkeypatch: pytest.MonkeyPatch, on_simulator: bool
) -> None:
    link, channels, serial = hub
    monkeypatch.setattr(serial, "handle", lambda payload: (Status.SUCCESS, b"\x01\x00\x00"))
    check = Checks()
    rates = {}
    test_benchmarks.test_bandwidth_benchmark(link, channels, check, rates.__setitem__)
    test_combined_load.test_throughput_alone_and_under_combined_load(
        link, channels, on_simulator, check, rates.__setitem__
    )

    assert rates["serial_requests_per_second"] > test_benchmarks.MIN_REQUESTS_PER_SECOND
    assert rates["serial_payload_bytes_per_second"] == 0
    assert rates["serial_alone_payload_bytes_per_second"] == 0
    assert rates["serial_loaded_payload_bytes_per_second"] == 0
    assert [result.req for result in check.results if not result.ok] == [
        "STRS-006",
        "STRS-016",
        "STRS-016",
    ]
