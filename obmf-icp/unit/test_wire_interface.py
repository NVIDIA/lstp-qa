# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``WireInterface``: how it cuts messages into packets and finds where a message ends."""

from __future__ import annotations

import inspect

import pytest
from simulator.bench import SimulatorBench
from unit.fake_device import FakeTransport
from utils.checks import Checks
from utils.obmf.errors import ObmfError
from utils.obmf.messages import HEADER, RESPONSE_BIT, send_request, short_read
from utils.params import RESPONSE_BOUND_S
from utils.usb.usb import (
    RESPONSE_READ_TIMEOUT_S,
    Packet,
    UsbError,
    UsbTimeout,
    WireInterface,
    iter_messages,
)
from wire.reliability import test_usb_faults

MPS = 8


@pytest.fixture
def transport() -> FakeTransport:
    return FakeTransport(mps=MPS)


@pytest.fixture
def link(transport: FakeTransport):
    with WireInterface(transport) as wire_interface:
        yield wire_interface


def test_entering_claims_and_leaving_releases(transport: FakeTransport) -> None:
    with WireInterface(transport):
        assert transport.opened
    assert not transport.opened


def test_max_packet_size_is_that_of_bulk_in(link: WireInterface) -> None:
    assert link.max_packet_size == MPS


def test_a_message_of_whole_packets_is_ended_by_a_zlp(link, transport) -> None:
    link.send_message(bytes(2 * MPS))
    assert [len(p) for p in transport.out_packets] == [MPS, MPS, 0]


def test_a_message_ending_in_a_short_packet_has_no_zlp(link, transport) -> None:
    link.send_message(bytes(MPS + 3))
    assert [len(p) for p in transport.out_packets] == [MPS, 3]


@pytest.mark.parametrize(("size", "zlp", "sent"), [(MPS, False, [MPS]), (3, True, [3, 0])])
def test_zlp_can_be_forced_either_way(link, transport, size, zlp, sent) -> None:
    link.send_message(bytes(size), zlp=zlp)
    assert [len(p) for p in transport.out_packets] == sent


def test_send_zlp_sends_one_empty_packet(link, transport) -> None:
    link.send_zlp()
    assert transport.out_packets == [b""]


def test_read_message_ends_at_a_short_packet(link, transport) -> None:
    transport.in_packets.extend([bytes(MPS), b"abc"])
    message = link.read_message()
    assert (len(message.data), message.ended_by_zlp, len(message.packets)) == (MPS + 3, False, 2)


def test_read_message_ends_at_a_zlp_after_full_packets(link, transport) -> None:
    transport.in_packets.extend([bytes(MPS), b""])
    message = link.read_message()
    assert (len(message.data), message.ended_by_zlp) == (MPS, True)
    assert message.packets[-1].is_zlp


def test_read_message_fails_when_the_ending_packet_never_comes(link, transport) -> None:
    transport.in_packets.append(bytes(MPS))
    with pytest.raises(UsbTimeout):
        link.read_message()


def test_an_unfinished_message_can_be_returned_for_a_check_to_report(link, transport) -> None:
    transport.in_packets.append(bytes(MPS))
    message = link.read_message(allow_unfinished=True)
    assert (message.unfinished, message.ended_by_zlp, len(message.data)) == (True, False, MPS)


def test_read_message_fails_when_nothing_arrives(link) -> None:
    with pytest.raises(UsbTimeout):
        link.read_message(timeout_s=0.01)


def test_idle_bulk_in_gives_no_messages(link) -> None:
    assert link.bulk_in_messages(window_s=0.01) == []


def test_bulk_in_messages_splits_back_to_back_messages(link, transport) -> None:
    transport.in_packets.extend([b"one", b"two"])
    assert [m.data for m in link.bulk_in_messages(window_s=0.05)] == [b"one", b"two"]


def test_exchange_gives_none_when_there_is_no_response(link) -> None:
    assert link.exchange(b"x", timeout_s=0.01) is None


def test_exchange_returns_the_response(link, transport) -> None:
    transport.in_packets.append(b"reply")
    assert link.exchange(b"x").data == b"reply"


def test_a_tap_sees_the_packets_both_ways(link, transport) -> None:
    seen = []
    assert link.max_packet_size == MPS  # reads the descriptors first: only bulk traffic is left
    link.add_tap(lambda kind, packet: seen.append((kind, packet.data)))
    transport.in_packets.append(b"in")
    link.exchange(b"out")
    assert seen == [("bulk_out", b"out"), ("bulk_in", b"in")]


def test_interface_string_is_read_by_index(link) -> None:
    raw = link.string_descriptor(1)
    assert raw[0] == len(raw) and raw[1] == 3


def test_stale_bulk_in_data_is_discarded_on_entering_when_asked_to(
    transport: FakeTransport,
) -> None:
    transport.in_packets.extend([b"stale"])
    with WireInterface(transport, discard_stale=True) as link:
        assert [m.data for m in link.discarded] == [b"stale"]
        assert link.bulk_in_messages() == []


def test_a_session_on_a_used_device_starts_with_a_flush(transport: FakeTransport) -> None:
    with WireInterface(transport, discard_stale=True):
        pass

    assert sorted(transport.halts_cleared) == [0x01, 0x81]


def test_a_plain_session_does_not_flush(transport: FakeTransport) -> None:
    with WireInterface(transport):
        pass

    assert transport.halts_cleared == []


def test_stale_bulk_in_data_is_kept_by_default(transport: FakeTransport) -> None:
    transport.in_packets.extend([b"stale"])
    with WireInterface(transport) as link:
        assert link.discarded == []
        assert link.read_message().data == b"stale"


def test_stale_data_is_discarded_until_bulk_in_is_quiet(transport: FakeTransport) -> None:
    transport.in_packets.extend([b"one", b"two", b"three"])
    with WireInterface(transport, discard_stale=True) as link:
        assert [m.data for m in link.discarded] == [b"one", b"two", b"three"]


# ---------------------------------------------------------- entering, leaving and unfinished data


class HaltRefusingTransport(FakeTransport):
    """A transport whose CLEAR_FEATURE(ENDPOINT_HALT) fails, as on a Device that went away."""

    def clear_halt(self, endpoint: int) -> None:
        raise UsbError("the Device does not answer")


def test_a_failed_start_releases_the_transport() -> None:
    transport = HaltRefusingTransport(mps=MPS)

    with pytest.raises(UsbError, match="does not answer"):
        with WireInterface(transport, discard_stale=True):
            raise ObmfError("the body must not run when entering failed")

    assert not transport.opened


def test_a_message_the_device_never_ended_is_unfinished_when_it_is_the_last_one() -> None:
    packets = [Packet(b"ab", 0.0), Packet(bytes(MPS), 0.1), Packet(bytes(MPS), 0.2)]

    short, unended = iter_messages(packets, MPS)

    assert (short.data, short.unfinished) == (b"ab", False)
    assert (len(unended.data), unended.ended_by_zlp, unended.unfinished) == (2 * MPS, False, True)


def test_full_packets_followed_by_a_zlp_are_not_unfinished() -> None:
    [message] = iter_messages([Packet(bytes(MPS), 0.0), Packet(b"", 0.1)], MPS)

    assert (message.ended_by_zlp, message.unfinished) == (True, False)


def test_bulk_in_messages_can_keep_a_message_that_was_never_ended(link, transport) -> None:
    transport.in_packets.append(bytes(MPS))

    [message] = link.bulk_in_messages(window_s=0.05, allow_unfinished=True)

    assert message.unfinished is True


def test_bulk_in_messages_reports_a_message_that_was_never_ended_by_default(
    link, transport
) -> None:
    transport.in_packets.append(bytes(MPS))

    with pytest.raises(UsbTimeout, match="no ending packet"):
        link.bulk_in_messages(window_s=0.05)


def test_stale_data_that_was_never_ended_is_dropped_without_failing_the_claim(
    transport: FakeTransport,
) -> None:
    transport.in_packets.append(bytes(MPS))

    with WireInterface(transport, discard_stale=True) as link:
        assert [m.unfinished for m in link.discarded] == [True]


@pytest.mark.parametrize("discard_stale", [False, True])
@pytest.mark.parametrize("reset", [WireInterface.reset_port, WireInterface.reclaim])
def test_reset_preserves_even_unfinished_bulk_in_evidence(transport, discard_stale, reset) -> None:
    with WireInterface(transport, discard_stale=discard_stale) as link:
        before = link.obmf_interface()
        transport.in_packets.append(b"old")
        link.passed_over.append(link.read_message())
        transport.halts_cleared.clear()
        transport.in_packets.extend([b"tail", bytes(MPS)])

        reset(link)

        assert link.obmf_interface() is not before
        assert link.passed_over == []
        assert transport.halts_cleared == []
        assert link.discarded == []
        assert link.read_message().data == b"tail"
        assert link.read_message(allow_unfinished=True).unfinished


def test_reclaim_opens_the_transport_again(link, transport) -> None:
    link.reclaim()

    assert transport.reopened == 1


def test_reset_port_leaves_the_claiming_to_the_transport(link, transport) -> None:
    link.reset_port()

    assert transport.reopened == 0  # the transport claims the interface itself after a reset


def test_reset_case_detects_a_reply_already_waiting_at_reclaim(
    bench: SimulatorBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks = Checks()
    with bench.open() as link:
        reset = link.transport.reset

        def reset_with_leftover() -> None:
            reset()
            # A duplicate OBMF_VER reply could pass the first check. The real reply must
            # still be counted in the silence window, even if the two are byte-identical.
            link.transport.function.send_raw(b"\x00\x80\x04\x00\x00\x00\x00\x01")

        monkeypatch.setattr(link.transport, "reset", reset_with_leftover)
        monkeypatch.setattr(test_usb_faults, "SILENCE_WINDOW_S", 0.01)
        test_usb_faults.test_usb_reset_during_an_active_transfer(link, checks)

    [failure] = checks.failures()
    assert "RAS-015" in failure and "interrupted message" in failure


# ---------------------------------------------------------- reading a response


class LateAnswerTransport(FakeTransport):
    """A Device whose answers to ``late`` arrive just after the Host has given up waiting.

    ``bulk_in_timeouts`` is what each read of Bulk IN was told to wait.
    """

    def __init__(self, late: list[bytes]) -> None:
        super().__init__(mps=MPS)
        self.late = late
        self.bulk_in_timeouts: list[float] = []

    def bulk_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        self.bulk_in_timeouts.append(timeout_s)
        data = super().bulk_in(endpoint, length, timeout_s)
        if data is None and self.late:
            self.in_packets.append(self.late.pop(0))
        return data


def test_a_response_is_waited_for_longer_than_the_bound_the_tests_check(link) -> None:
    for method in (link.read_packet, link.read_message, link.exchange):
        timeout_s = inspect.signature(method).parameters["timeout_s"].default
        assert timeout_s > RESPONSE_BOUND_S, method.__name__
    assert inspect.signature(send_request).parameters["timeout_s"].default > RESPONSE_BOUND_S


def test_exchange_waits_for_the_default_response_time() -> None:
    transport = LateAnswerTransport(late=[])
    with WireInterface(transport) as link:
        link.exchange(b"request")

    assert transport.bulk_in_timeouts[0] == RESPONSE_READ_TIMEOUT_S


def test_a_late_response_is_not_taken_for_the_answer_to_the_next_request() -> None:
    transport = LateAnswerTransport(late=[b"late answer"])
    with WireInterface(transport) as link:
        assert link.exchange(b"first request", timeout_s=0.01) is None
        transport.in_packets.append(b"second answer")

        reply = link.exchange(b"second request", timeout_s=0.01)

    assert reply is not None and reply.data == b"second answer"
    assert [message.data for message in link.discarded] == [b"late answer"]


def test_every_late_response_is_kept_in_discarded() -> None:
    transport = LateAnswerTransport(late=[b"late one", b"late two"])
    with WireInterface(transport) as link:
        link.exchange(b"first request", timeout_s=0.01)
        link.exchange(b"second request", timeout_s=0.01)

    assert [message.data for message in link.discarded] == [b"late one", b"late two"]


def test_send_request_that_gets_no_response_drops_the_late_one() -> None:
    transport = LateAnswerTransport(late=[HEADER.pack(0, RESPONSE_BIT, 0)])
    with WireInterface(transport) as link:
        with pytest.raises(ObmfError, match="no complete response"):
            send_request(link, short_read(0, 2), timeout_s=0.01)
        transport.in_packets.append(HEADER.pack(0, RESPONSE_BIT, 0))

        answer = send_request(link, short_read(0, 2), timeout_s=0.01)

    assert answer.status == 0
    assert len(link.discarded) == 1
