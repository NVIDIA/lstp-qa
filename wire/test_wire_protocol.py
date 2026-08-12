# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Phase 3 -- LSTP protocol framing, ordering, and negatives over the wire.
#
# These are wire-only by definition: the kernel driver never emits malformed
# frames, short headers, or bad lengths. Covers MGMT-001..009 (framing/order/
# status), RAS-007/015 (short/bad-length), MGMT-002/RAS-002/RAS-010 partials,
# USB-008/010/011 (bulk packing / absent host-role paths), and USB-005/STRS-002
# (USB reset recovery + reset cycling via the transport's reset_and_reclaim).
# Tracker note: old RAS-016/017 (invalid channel / unsupported-cmd skip) were
# folded into MGMT-008/007, and USB-012 was merged into USB-008.
#
# The recurring invariant for every negative is "reject or ignore deterministic-
# ally, and stay synced" -- so each negative is followed by a valid exchange to
# prove the link did not desync.

from __future__ import annotations

import statistics
import time

import pytest

import helpers
import _deviations
import lstp_proto as proto
from ops import ch0

pytestmark = pytest.mark.transport("libusb")

# STRS-002 reset cycling: SADD specifies 500 cycles. Re-enumeration is slow
# (seconds each), so the default ('smoke') profile does a small fixed count and
# the 'soak' profile (marked slow+stress) runs the full SADD count (or
# --soak-cycles when set).
_STRS002_SOAK_CYCLES = 500
_STRS002_SMOKE_CYCLES = 3


def _ch0_read_frame(target_ch: int = 0) -> bytes:
    """A well-formed ch0 READ_CONFIG request for *target_ch*'s config."""
    req = proto.pack_ch0_read_req(target_ch, 0, proto.READ_CONFIG_MAX)
    return proto.build_request(0, proto.Ch0Cmd.READ_CONFIG, req)


def _valid_ch0_read_frame() -> bytes:
    """A well-formed ch0 READ_CONFIG request for ch0's own config."""
    return _ch0_read_frame(0)


def _assert_still_synced(wire_transport):
    """A valid ch0 read must still work (proves no desync)."""
    wire_transport.drain()
    res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
    assert res.desc.ch_type == proto.ChannelType.MGMT


class TestFraming:
    """Header encode/decode and basic framing (MGMT-001)."""

    def test_response_header_shape(self, wire_transport):
        """MGMT-001: response is a 4-byte LE header, response bit set, len matches."""
        wire_transport.send_raw(_valid_ch0_read_frame())
        resp = wire_transport.recv_raw()
        assert len(resp) >= proto.HEADER_SIZE
        hdr = proto.parse_header(resp)
        assert hdr.is_response, "response bit (7) not set on reply"
        assert hdr.ch_id == 0
        assert hdr.code == proto.Status.SUCCESS
        body = resp[proto.HEADER_SIZE :]
        assert len(body) >= hdr.length, "declared length exceeds bytes returned"

    def test_length_is_little_endian(self, wire_transport):
        """MGMT-001: the header length field decodes as little-endian u16."""
        wire_transport.send_raw(_valid_ch0_read_frame())
        resp = wire_transport.recv_raw()
        raw_len = resp[2] | (resp[3] << 8)
        assert proto.parse_header(resp).length == raw_len


class TestOrderingAndBackpressure:
    """Sequential processing and overload behavior (MGMT-004/005/006)."""

    def test_sequential_ordering(self, wire_transport, wire_discovery):
        """MGMT-004: serialized requests each get their *own* reply, matched by content.

        LSTP serializes requests per channel id (one outstanding at a time). To
        prove each reply belongs to its request -- not merely that "a response
        arrived" -- every read targets a *distinct* channel and the reply's
        descriptor type is checked against the channel that was asked for. A run
        of identical ch0 reads could not detect a stale or swapped reply; a
        sequence of distinct targets can.
        """
        targets = [0] + [c.ch_id for c in wire_discovery.channels]
        expected = [proto.ChannelType.MGMT] + [c.ch_type for c in wire_discovery.channels]
        wire_transport.drain()
        for target, want_type in zip(targets, expected):
            wire_transport.send_raw(_ch0_read_frame(target))
            resp = wire_transport.recv_raw()
            hdr = proto.parse_header(resp)
            assert hdr.is_response and hdr.ch_id == 0
            assert hdr.code == proto.Status.SUCCESS
            desc = proto.parse_ch_desc(resp[proto.HEADER_SIZE :])
            assert desc.ch_type == want_type, (
                f"ch{target}: reply describes type {desc.ch_type}, expected {want_type}"
            )

    def test_never_returns_busy(self, wire_transport):
        """MGMT-005: rapid back-to-back requests never yield LSTP_BUSY."""
        for _ in range(64):
            status, _ = wire_transport.request(
                0,
                proto.Ch0Cmd.READ_CONFIG,
                proto.pack_ch0_read_req(0, 0, proto.READ_CONFIG_MAX),
                raise_on_error=False,
            )
            assert status != proto.Status.BUSY, "device returned LSTP_BUSY"

    def test_command_latency_bounded(self, wire_transport):
        """MGMT-006: ch0 exchanges meet the latency *policy*, not just the timeout.

        Asserts against the product target (``LSTP_LATENCY_TARGET_MS``) rather
        than only the hard give-up ceiling (``USB_RESPONSE_TIMEOUT_MS``). A few
        exchanges are timed and the *median* is checked, so an isolated USB
        scheduling hiccup does not flake the test, while every single sample is
        still required to stay under the transport timeout.
        """
        wire_transport.drain()
        samples_ms: list[float] = []
        for _ in range(10):
            start = time.monotonic()
            ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
            elapsed_ms = (time.monotonic() - start) * 1000
            assert elapsed_ms < proto.USB_RESPONSE_TIMEOUT_MS, (
                f"ch0 read took {elapsed_ms:.1f} ms (>= timeout {proto.USB_RESPONSE_TIMEOUT_MS} ms)"
            )
            samples_ms.append(elapsed_ms)
        median_ms = statistics.median(samples_ms)
        assert median_ms < proto.LSTP_LATENCY_TARGET_MS, (
            f"median ch0 latency {median_ms:.2f} ms exceeds the "
            f"{proto.LSTP_LATENCY_TARGET_MS} ms policy target "
            f"(samples={[f'{s:.1f}' for s in samples_ms]})"
        )


class TestNegatives:
    """Malformed / out-of-range requests reject and stay synced."""

    def test_invalid_channel_id(self, wire_transport, wire_discovery):
        """MGMT-008: a command to a channel past max is rejected.

        The spec requires a deterministic reject (LSTP_NOT_SUPP). A part that
        instead *silently drops* the request leaves the host to infer the refusal
        from a timeout, which is deviation E4131-11 -- named for the only part
        currently known to do it. The spec-correct assertion is kept, and a
        no-response timeout reports the deviation instead of hard-failing.
        """
        import transport as tr

        bad = wire_discovery.num_channels + 50
        try:
            helpers.expect_reject(wire_transport, bad, 0x00)
        except tr.TransportError:
            _deviations.xfail(
                "finding E4131-11: out-of-range channel id is silently dropped "
                "(no reject response); host must rely on timeout"
            )
        _assert_still_synced(wire_transport)

    def test_short_header(self, wire_transport):
        """RAS-007: a sub-header (<4 byte) bulk-OUT is discarded silently, no desync.

        SADD RAS-007 requires an incomplete header to be discarded without a
        response and without desynchronizing the link. Spec-correct: no frame
        comes back for the runt (it is dropped, not answered) and a valid
        exchange still works afterwards. This hub instead answers the runt with an
        error response (finding F14); when it does, the test verifies the reply is
        a *defined error* frame (not a stale/valid reply) and that the link stays
        synced, then xfails citing F14 rather than passing on a silent discard it
        did not perform.
        """
        wire_transport.drain()
        wire_transport.send_raw(b"\x00\x00")
        stray = wire_transport.try_recv_raw(timeout_ms=300)
        if stray is not None:
            hdr = proto.parse_header(stray)
            assert hdr.is_response and hdr.code != proto.Status.SUCCESS, (
                f"sub-header runt drew a non-error reply ({stray.hex()}); a runt "
                "must never be answered as a successful command"
            )
            _assert_still_synced(wire_transport)
            _deviations.xfail(
                "finding F14: a sub-header (<4 byte) bulk-OUT is answered with an "
                f"error response (0x{stray.hex()}); RAS-007 requires a silent discard"
            )
        _assert_still_synced(wire_transport)

    def test_payload_shorter_than_declared(self, wire_transport, wire_discovery):
        """RAS-015/MGMT-009: a header whose declared length exceeds the delivered
        bytes must be deterministically rejected -- never satisfied from a buffer
        still holding the *previous* request's bytes.

        Spec-correct assertion: prime the device with a distinctive named-channel
        read, then send a header-only READ_CONFIG that declares 32 payload bytes
        but carries none. The reply must NOT echo the primed channel's descriptor
        (which would prove the stale buffer was re-parsed and re-executed). On this
        firmware it does echo it (finding F9: declared-vs-delivered length is not
        validated), so the test xfails citing F9; it flips to a hard pass once the
        device validates the length / rejects. The link stays synced either way
        (always drained afterward).
        """
        sub = next(
            (c for c in wire_discovery.channels if c.ch_type != proto.ChannelType.MGMT), None
        )
        target = sub.ch_id if sub else 0
        want_type = sub.ch_type if sub else proto.ChannelType.MGMT

        # Prime the device's request buffer with a distinctive read, capture its
        # reply, then drain (draining is host-side; it does not reset the device
        # buffer -- see finding F9).
        wire_transport.drain()
        wire_transport.send_raw(_ch0_read_frame(target))
        primed = wire_transport.recv_raw()
        assert proto.parse_ch_desc(primed[proto.HEADER_SIZE :]).ch_type == want_type

        # Header-only READ_CONFIG: declares 32 payload bytes, delivers none.
        wire_transport.drain()
        wire_transport.send_raw(proto.pack_header(0, proto.Ch0Cmd.READ_CONFIG, 32))
        resp = wire_transport.try_recv_raw(timeout_ms=proto.USB_RESPONSE_TIMEOUT_MS)
        try:
            assert resp is not None, "no response to short-payload frame (silent drop)"
            hdr = proto.parse_header(resp)
            stale_reparse = (
                hdr.is_response
                and hdr.code == proto.Status.SUCCESS
                and len(resp) >= proto.HEADER_SIZE + proto.CH_DESC_SIZE
                and proto.parse_ch_desc(resp[proto.HEADER_SIZE :]).ch_type == want_type
            )
            if stale_reparse:
                _deviations.xfail(
                    "finding F9: the under-length frame re-parsed the previous "
                    "request's stale buffer instead of being rejected "
                    f"(code=0x{hdr.code:02x}); SADD RAS-015/MGMT-009 require "
                    "deterministic rejection"
                )
            # Spec-correct: the under-length frame is not answered from stale
            # buffer contents (rejected / not re-parsed).
            assert not stale_reparse
        finally:
            wire_transport.drain(timeout_ms=200)
        _assert_still_synced(wire_transport)

    def test_payload_longer_than_declared(self, wire_transport):
        """MGMT-009: extra trailing bytes past the declared length are ignored; the
        declared-length request is honored normally (deterministic, no desync).

        A valid READ_CONFIG with 4 junk bytes appended still returns the normal
        ch0 descriptor (SUCCESS): the device frames on the declared length and
        drops the trailing bytes. The reply body is required to be identical
        across repeats so the trailing bytes provably have no effect.
        """
        req = proto.pack_ch0_read_req(0, 0, proto.READ_CONFIG_MAX)
        frame = proto.build_request(0, proto.Ch0Cmd.READ_CONFIG, req) + b"\xde\xad\xbe\xef"
        bodies: list[bytes] = []
        for _ in range(4):
            wire_transport.drain()
            wire_transport.send_raw(frame)
            resp = wire_transport.try_recv_raw(timeout_ms=proto.USB_RESPONSE_TIMEOUT_MS)
            assert resp is not None, "no response to trailing-bytes frame"
            hdr = proto.parse_header(resp)
            assert hdr.is_response and hdr.code == proto.Status.SUCCESS
            desc = proto.parse_ch_desc(resp[proto.HEADER_SIZE :])
            assert desc.ch_type == proto.ChannelType.MGMT
            bodies.append(resp[proto.HEADER_SIZE :])
        assert len(set(bodies)) == 1, "response to trailing-bytes frame not deterministic"
        _assert_still_synced(wire_transport)

    def test_unsupported_command_skips_payload(self, wire_transport):
        """MGMT-007: an unsupported cmd's N-byte payload is skipped, next cmd parsed.

        SADD MGMT-007 requires the device to skip *exactly* the declared payload
        of an unsupported command and then parse the following command correctly.
        To prove the skip (not just "no desync"), a reserved command 0x7E with an
        8-byte payload is packed *immediately before* a valid ch0 READ_CONFIG in a
        single bulk-OUT. If the N-byte skip works, the trailing valid read is
        parsed and answered with a SUCCESS MGMT descriptor.

        On this firmware the trailing frame sharing the USB packet is dropped
        (finding F2: per-USB-packet framing), so the valid reply never appears
        and the test xfails citing F2; it flips to a hard pass once the device
        skips the payload and parses the next command within the packet. The link
        is drained and re-synced afterwards regardless.
        """
        payload = b"\x11" * 8
        packed = proto.build_request(0, 0x7E, payload) + _valid_ch0_read_frame()

        wire_transport.drain()
        wire_transport.send_raw(packed)
        responses: list[bytes] = []
        try:
            r = wire_transport.try_recv_raw(timeout_ms=proto.USB_RESPONSE_TIMEOUT_MS)
            while r is not None:
                responses.append(r)
                r = wire_transport.try_recv_raw(timeout_ms=200)
        finally:
            wire_transport.drain(timeout_ms=200)

        def _is_valid_read_reply(resp: bytes) -> bool:
            if len(resp) < proto.HEADER_SIZE + proto.CH_DESC_SIZE:
                return False
            hdr = proto.parse_header(resp)
            if not (hdr.is_response and hdr.code == proto.Status.SUCCESS):
                return False
            return proto.parse_ch_desc(resp[proto.HEADER_SIZE :]).ch_type == proto.ChannelType.MGMT

        if not any(_is_valid_read_reply(r) for r in responses):
            _deviations.xfail(
                "finding F2: the command following an unsupported cmd in the same "
                "bulk-OUT was dropped; SADD MGMT-007 requires the N-byte payload "
                "to be skipped and the next command parsed "
                f"(responses={[r.hex() for r in responses]})"
            )
        _assert_still_synced(wire_transport)


class TestStatusMapping:
    """Status -> errno mapping for producible statuses (MGMT-002, partial)."""

    def test_success_maps_to_zero(self, wire_transport):
        status, _ = wire_transport.request(
            0,
            proto.Ch0Cmd.READ_CONFIG,
            proto.pack_ch0_read_req(0, 0, proto.READ_CONFIG_MAX),
            raise_on_error=False,
        )
        assert status == proto.Status.SUCCESS
        assert proto.status_to_errno(status) == 0

    def test_rejection_maps_to_negative_errno(self, wire_transport, wire_discovery):
        """A produced rejection maps to a negative errno (non-zero)."""
        bad = wire_discovery.num_channels + 50
        status, _ = ch0.request_read_config(wire_transport, bad, 0, proto.READ_CONFIG_MAX)
        assert status != proto.Status.SUCCESS
        assert proto.status_to_errno(status) < 0


class TestBulkPacking:
    """Multiple LSTP packets in one bulk transfer (USB-008)."""

    def test_two_packets_one_bulk_out(self, wire_transport):
        """USB-008: two requests packed in one bulk-OUT get two responses.

        Distinct from per-channel serialization (F-note in the findings doc):
        bulk packing is a USB-transport feature. A firmware that answers only the
        first frame and drops the rest is deviation F2, reported per target via
        the deviation registry rather than a blanket xfail marker, so a part that
        does implement packing is still held to it. The link is drained afterward
        to recover from the unanswered frame.
        """
        import transport as tr

        wire_transport.drain()
        packed = _valid_ch0_read_frame() + _valid_ch0_read_frame()
        wire_transport.send_raw(packed)
        try:
            answered = 0
            for _ in range(2):
                try:
                    hdr = proto.parse_header(wire_transport.recv_raw())
                except tr.TransportError:
                    break
                assert hdr.is_response and hdr.code == proto.Status.SUCCESS
                answered += 1
            if answered < 2:
                _deviations.xfail(
                    f"finding F2: only {answered} of 2 frames packed into one "
                    "bulk-OUT were answered; the remainder is dropped instead "
                    "of being processed"
                )
        finally:
            wire_transport.drain(timeout_ms=200)

    def test_large_payload_spanning_packets_reassembled(self, wire_transport, wire_discovery):
        """USB-008 (large payload): a single LSTP frame whose payload spans more
        than one USB packet must be reassembled and parsed as one frame, not
        executed per USB packet.

        Spec-correct assertion: a *distinctive* request -- a read of a named
        subsystem channel -- is planted so it begins exactly at the overflow
        packet boundary of one large ``READ_CONFIG`` frame. If the device honors
        USB-008 (reassembles), that planted read is never executed as its own
        command, so its standalone reply must NOT appear among the responses. On
        this firmware the overflow packet IS executed as the planted read
        (finding F2: per-USB-packet framing), so the test xfails citing F2; it
        flips to a hard pass once the device reassembles spanning payloads. All
        reads; no ``WRITE_CONFIG`` (would risk ch0, finding F6). The link is
        always drained afterwards to recover.
        """
        sub = next(
            (c for c in wire_discovery.channels if c.ch_type != proto.ChannelType.MGMT), None
        )
        target = sub.ch_id if sub else 0
        planted = proto.build_request(
            0, proto.Ch0Cmd.READ_CONFIG, proto.pack_ch0_read_req(target, 0, proto.READ_CONFIG_MAX)
        )

        # Standalone response for the planted request: the signature to find.
        wire_transport.drain()
        wire_transport.send_raw(planted)
        baseline = wire_transport.recv_raw()

        # One frame whose declared payload overflows a full USB packet; the
        # planted read is positioned to start exactly at the overflow boundary.
        tx = wire_transport.bulk_tx_size
        filler = b"\x00" * (tx - proto.HEADER_SIZE)
        big = len(filler) + len(planted)
        frame = proto.pack_header(0, proto.Ch0Cmd.READ_CONFIG, big) + filler + planted
        assert len(frame) > tx

        responses: list[bytes] = []
        wire_transport.drain()
        wire_transport.send_raw(frame)
        try:
            r = wire_transport.try_recv_raw(timeout_ms=proto.USB_RESPONSE_TIMEOUT_MS)
            while r is not None:
                responses.append(r)
                r = wire_transport.try_recv_raw(timeout_ms=250)
        finally:
            wire_transport.drain(timeout_ms=300)

        # The big frame's own reply is a rejection with an empty body; the planted
        # channel descriptor appears only if the overflow packet was executed as
        # our distinct request -> per-USB-packet framing (USB-008 not honored).
        if baseline in responses:
            _deviations.xfail(
                "finding F2: the overflow packet was executed as the planted "
                "request (per-USB-packet framing); SADD USB-008 requires the "
                "spanning payload to be reassembled and parsed as one frame "
                f"(responses={[r.hex() for r in responses]})"
            )
        # Spec-correct: the spanning payload was consumed as one frame, so the
        # planted request never ran on its own.
        assert baseline not in responses


class TestUsbReset:
    """USB reset recovery and repeated reset cycling (USB-005, STRS-002).

    These re-enumerate the device (seconds each) via the transport's
    ``reset_and_reclaim`` and are marked ``slow`` so the fast suite skips them.
    Each asserts the device comes back with the same channel set and answers a
    valid ch0 exchange -- i.e. a bus-level reset is fully recoverable over the
    wire path.
    """

    @staticmethod
    def _channel_ids(disc) -> list[tuple[int, int]]:
        return [(c.ch_id, c.ch_type) for c in disc.channels]

    @pytest.mark.slow
    def test_hub_reset_recovery(self, wire_transport, wire_discovery):
        """USB-005: the hub re-enumerates and LSTP works after a USB reset."""
        before = self._channel_ids(wire_discovery)
        wire_transport.reset_and_reclaim()
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        assert res.desc.ch_type == proto.ChannelType.MGMT
        after = ch0.discover(wire_transport)
        assert self._channel_ids(after) == before, "channel set changed across a USB reset"

    @pytest.mark.parametrize(
        "profile", ["smoke", pytest.param("soak", marks=[pytest.mark.slow, pytest.mark.stress])]
    )
    def test_reset_cycling(self, wire_transport, wire_discovery, profile, soak_cycles):
        """STRS-002: repeated USB reset cycles all recover cleanly.

        Re-enumeration is slow (seconds each). Two profiles: ``smoke`` (default,
        unconditional) runs a small fixed cycle count to prove reset recovery is
        *repeatable*; ``soak`` (marked slow+stress) runs the full SADD 500-cycle
        count (or ``--soak-cycles``), the wire-observable half of STRS-002 (SADD
        explicitly allows programmatic USB resets). Every cycle must re-claim,
        answer a valid ch0 read, and preserve the channel set. The "no stale
        Linux device nodes" clause stays in the driver suite.
        """
        before = self._channel_ids(wire_discovery)
        cycles = (
            (soak_cycles or _STRS002_SOAK_CYCLES) if profile == "soak" else _STRS002_SMOKE_CYCLES
        )
        for i in range(cycles):
            wire_transport.reset_and_reclaim()
            res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
            assert res.desc.ch_type == proto.ChannelType.MGMT, f"cycle {i}: bad ch0 read"
            after = ch0.discover(wire_transport)
            assert self._channel_ids(after) == before, (
                f"cycle {i}: channel set changed across reset"
            )


class TestHostRolePathsAbsent:
    """No host-role / recovery control paths exposed (USB-010/011)."""

    def test_single_bulk_interface(self, wire_transport):
        """USB-010: exactly one bulk-in + one bulk-out on the LSTP interface.

        Asserts the endpoint *count* (one bulk-IN, one bulk-OUT) -- the single
        bidirectional bulk pipe pair the LSTP host-role contract mandates, not
        merely that the pipes are >= the minimum packet size.
        """
        assert wire_transport.bulk_in_count == 1, (
            f"expected exactly one bulk-IN endpoint, found {wire_transport.bulk_in_count}"
        )
        assert wire_transport.bulk_out_count == 1, (
            f"expected exactly one bulk-OUT endpoint, found {wire_transport.bulk_out_count}"
        )
        assert wire_transport.bulk_tx_size >= proto.USB_EP_MIN_SIZE
        assert wire_transport.bulk_rx_size >= proto.USB_EP_MIN_SIZE

    def test_no_reserved_recovery_channel(self, wire_discovery):
        """USB-011: discovery exposes no undefined 'recovery'/FlexConnect channel."""
        known = tuple(proto.ChannelType)
        unknown = [ch for ch in wire_discovery.channels if ch.ch_type not in known]
        assert not unknown, (
            "unexpected channel types (possible undocumented host-role path): "
            + ", ".join(f"ch{ch.ch_id}=0x{ch.ch_type:02x}" for ch in unknown)
        )
