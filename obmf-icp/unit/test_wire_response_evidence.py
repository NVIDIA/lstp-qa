# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reject ambiguous replies and unsupported claims in the wire cases."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from simulator.bench import DEFAULT_CONFIG, SimulatorBench
from unit.fake_device import FakeTransport
from utils.checks import Checks
from utils.device_config import load_device_config
from utils.obmf.channel0 import write_default_configuration
from utils.obmf.configuration import SERIAL_9600, read_configuration
from utils.obmf.errors import ObmfError
from utils.obmf.gpio import find_gpio_channel
from utils.obmf.messages import frame, parse_message
from utils.obmf.multichannel import find_data_channels
from utils.obmf.serial import accepted_character_count, find_serial_channel
from utils.obmf.serial_line import parse_serial_request
from utils.usb.usb import UsbTimeout, WireInterface
from utils.vendor import VendorDesign
from wire.msg import test_flow
from wire.security import test_isolation, test_manufacturing_lock, test_vendor_documents


@pytest.mark.parametrize(
    "raw",
    [
        b"\x03\x80\x01\x00\x01",  # NACK without a count
        b"\x03\x80\x02\x00\x01\x00",  # missing the high byte
        b"\x03\x80\x03\x00\x01\x00",  # declared Size exceeds the actual payload
        b"\x03\x80\x02\x00\x01\x00\x00",  # Size does not cover both count bytes
        b"\x03\x83\x03\x00\x01\x00\x00",  # Busy is not a Serial NACK
    ],
)
def test_missing_or_invalid_count_cannot_mean_zero_accepted(raw: bytes) -> None:
    with pytest.raises(ObmfError, match="Serial"):
        accepted_character_count(parse_message(raw))


def test_retry_offset_must_fit_the_request_and_agree_with_ack() -> None:
    ack = parse_message(b"\x03\x80\x03\x00\x00\x01\x01")
    nack = parse_message(b"\x03\x80\x03\x00\x01\x01\x01")
    assert accepted_character_count(ack, sent=257) == 257
    assert accepted_character_count(nack, sent=258) == 257
    with pytest.raises(ObmfError, match="only 256 sent"):
        accepted_character_count(nack, sent=256)
    with pytest.raises(ObmfError, match="ACK accepted only"):
        accepted_character_count(ack, sent=258)
    with pytest.raises(ObmfError, match="NACK accepted all"):
        accepted_character_count(nack, sent=257)


def test_host_does_not_ack_more_characters_than_it_received() -> None:
    request = frame(3, b"\x00\x02\x00A")
    with pytest.raises(ObmfError, match="Character Count 2, received 1"):
        parse_serial_request(parse_message(request))


def test_binding_is_required_but_not_evidence_of_an_spdm_session(tmp_path: Path) -> None:
    path = tmp_path / "vendor.yaml"
    path.write_text("whole_payload_encapsulation: true\n")
    check = Checks()
    case = test_vendor_documents.test_spdm_session_for_whole_payload_protection
    case(VendorDesign(path), check)
    assert check.failures() and "SEC-013" in check.failures()[0]

    path.write_text("whole_payload_encapsulation: true\nspdm_binding: vendor-specific\n")
    check = Checks()
    with pytest.raises(pytest.skip.Exception, match="power-on capture"):
        case(VendorDesign(path), check)
    assert not check.results


def test_identity_read_is_inside_the_burst_and_ignores_other_channel_replies() -> None:
    transport = FakeTransport(mps=64)
    error = b"\x03\x81\x00\x00"
    version = b"\x00\x80\x04\x00\x00\x00\x00\x01"
    transport.in_packets.extend([error, version, error])
    with WireInterface(transport) as link:
        assert len(test_isolation.version_read_times(link, target=3, samples=1)) == 1
    assert [packet[0] for packet in transport.out_packets] == [3, 0, 3]
    assert not transport.in_packets


def test_an_error_on_channel_zero_is_not_a_latency_sample() -> None:
    transport = FakeTransport(mps=64)
    transport.in_packets.append(b"\x00\x83\x00\x00")
    with WireInterface(transport) as link, pytest.raises(ObmfError, match="OBMF_VER"):
        test_isolation.version_read_times(link, target=None, samples=1)


def test_power_cycle_recovers_nondefault_image_distinct_from_override() -> None:
    bench = SimulatorBench()
    device = load_device_config(DEFAULT_CONFIG)
    with bench.open() as link:
        channels = find_data_channels(link, device)
        boot = read_configuration(link, channels.serial)
        image = test_manufacturing_lock.lock_nondefault_image(link, channels, device)
        assert image[channels.serial.number] not in (boot, SERIAL_9600)
        bench.power_switch().cycle()
        assert read_configuration(link, channels.serial) == image[channels.serial.number]


def test_duplicate_reply_is_reported_against_its_round(monkeypatch: pytest.MonkeyPatch) -> None:
    check = Checks()
    device = load_device_config(DEFAULT_CONFIG)
    with SimulatorBench().open() as link:
        gpio = find_gpio_channel(link)
        serial = find_serial_channel(link)
        duplicate = parse_message(bytes([gpio.number, 0x80, 0, 0]))
        monkeypatch.setattr(test_flow, "ORDER_ROUNDS", 1)
        monkeypatch.setattr(test_flow, "send_back_to_back", lambda *args: [duplicate, duplicate])
        test_flow.test_responses_arrive_in_order_none_lost_or_repeated(
            link, gpio, serial, device, check
        )
    assert len(check.failures()) == 1
    assert "MSG-014: round 1: one response per channel" in check.failures()[0]


@pytest.mark.parametrize("busy", [False, True])
def test_ignored_second_write_can_be_silent_or_busy(monkeypatch, busy):
    monkeypatch.setattr(test_flow, "RESPONSE_WAIT_S", 0.01)
    check = Checks()
    with SimulatorBench().open() as link:
        write_default_configuration(link)
        gpio = find_gpio_channel(link)
        send = link.send_message

        def discard_second_write(request):
            if not request.endswith(b"\x22" * 8):
                send(request)

        receive = link.bulk_in_messages

        def replies(window):
            messages = receive(window)
            if busy and len(messages) == 1:
                messages.append(SimpleNamespace(data=b"\x00\x83\x00\x00"))
            return messages

        monkeypatch.setattr(link, "send_message", discard_second_write)
        monkeypatch.setattr(link, "bulk_in_messages", replies)
        properties = {}
        test_flow.test_one_outstanding_request_per_channel(
            link, gpio, check, properties.__setitem__
        )
    check.assert_all()
    assert properties["exercised: CHANNEL_NAME writes"]


def test_silent_second_write_must_not_change_the_name(monkeypatch):
    monkeypatch.setattr(test_flow, "RESPONSE_WAIT_S", 0.01)
    check = Checks()
    with SimulatorBench().open() as link:
        write_default_configuration(link)
        gpio = find_gpio_channel(link)
        receive = link.bulk_in_messages
        monkeypatch.setattr(link, "bulk_in_messages", lambda window: receive(window)[:1])
        test_flow.test_one_outstanding_request_per_channel(link, gpio, check, lambda *_: None)
    assert any("CHANNEL_NAME holds" in failure for failure in check.failures())


@pytest.mark.parametrize(
    "packets, error",
    [
        ([], ObmfError),
        ([b"\x02\x80\x00\x00"], ObmfError),
        ([b"\x01\x80\x01\x00"], ObmfError),
        ([b"\x01\x80\x00\x00"] * 3, ObmfError),
        ([b"\x01\x80\x00\x00", bytes(8)], UsbTimeout),
    ],
)
def test_only_an_absent_second_reply_counts_as_silence(monkeypatch, packets, error):
    monkeypatch.setattr(test_flow, "RESPONSE_WAIT_S", 0.01)
    transport = FakeTransport()
    transport.in_packets.extend(packets)
    with WireInterface(transport) as link, pytest.raises(error):
        test_flow.same_channel_pair(link, frame(1, b"A"), frame(1, b"B"))
