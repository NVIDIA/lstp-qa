# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Phase 2 -- ch0 config read/write over the wire (libusb, driver detached).
#
# Covers the SADD config/provisioning cases the kernel driver cannot exercise:
# READ_CONFIG status + offsets (CFG-004/008/009, DISC-009), WRITE_CONFIG status
# (CFG-005), unsupported/invalid config rejection (CFG-002), serviceability
# trace (SVC-001/005), and lock (CFG-006/SVC-004, destructive/scaffolded).
#
# Safety: all writes here are either idempotent (descriptor written back
# unchanged) or malformed inputs the device must reject -- neither mutates
# persistent state. Lock is one-time-programmable and gated behind
# --allow-destructive.

from __future__ import annotations

import time

import pytest

import _deviations
import lstp_proto as proto
import softloop
from ops import ch0, gpio, uart
from test_wire_discovery import _display_name, _expected_name_types

pytestmark = pytest.mark.transport("libusb")

# LSTP subsystem channel types, used to parametrise the per-channel
# enable/disable tests so every channel reports its own status.
_SUBSYS_TYPES = [
    proto.ChannelType.MMIO,
    proto.ChannelType.GPIO,
    proto.ChannelType.I2C,
    proto.ChannelType.UART,
]


def _uart_disabled_write_status(transport, ch_id, timeout_ms=1500):
    """Return the Status of an empty UART TX WRITE, tolerant of the live console.

    The ``ehub`` UART is wired to a Linux serial console that emits unsolicited RX
    frames; an *empty* payload avoids a console echo, and any stray RX frame is
    acked and skipped so we read the WRITE's own response. Returns ``None`` if no
    response arrives (which would indicate a link stall).
    """
    softloop.flush_rx(transport, ch_id, quiet_ms=120, max_ms=1200)
    transport.send_raw(proto.build_request(ch_id, uart.UartCmd.WRITE, b""))
    deadline = time.monotonic() + timeout_ms / 1000.0
    status = None
    while time.monotonic() < deadline:
        frame = transport.try_recv_raw(timeout_ms=100)
        if frame is None:
            continue
        hdr = proto.parse_header(frame)
        if hdr.is_response and hdr.ch_id == ch_id:
            status = hdr.code
            break
        if not hdr.is_response:
            uart.send_rx_ack(transport, ch_id)
    softloop.flush_rx(transport, ch_id, quiet_ms=120, max_ms=600)
    transport.drain()
    return status


class TestReadConfig:
    """ch0 READ_CONFIG status, offsets, and framing (CFG-004/008/009, DISC-009)."""

    def test_read_ch0_succeeds(self, wire_transport):
        """CFG-004: a valid ch0 READ_CONFIG returns a parseable config."""
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        assert res.desc.ch_type == proto.ChannelType.MGMT
        cfg = proto.parse_ch0_config(res.config)
        assert cfg.lstp_version == proto.LSTP_VERSION
        assert 1 <= cfg.num_channels < proto.MAX_CHANNELS

    def test_read_invalid_channel_rejected(self, wire_transport, wire_discovery):
        """CFG-004: READ_CONFIG for a channel past the max is rejected."""
        bad = wire_discovery.num_channels + 50
        status, _ = ch0.request_read_config(wire_transport, bad, 0, proto.READ_CONFIG_MAX)
        assert status != proto.Status.SUCCESS, (
            f"READ_CONFIG for out-of-range channel {bad} unexpectedly succeeded"
        )

    def test_read_invalid_offset_rejected(self, wire_transport):
        """CFG-004/DISC-009: an out-of-range READ_CONFIG offset never corrupts the stream.

        SADD wording is "trim available data rather than corrupting the stream".
        On this hub an offset past the ch0 config is answered deterministically
        with LSTP_ERROR (or an empty SUCCESS body) -- a stricter form of "trim":
        zero bytes returned, never stale/among-frame data. Checked twice for
        determinism, and the link stays synced afterwards.
        """
        clen = len(ch0.read_all_config(wire_transport, 0).config)
        for _ in range(2):
            status, body = ch0.request_read_config(wire_transport, 0, clen + 0x1000, 16)
            if status == proto.Status.SUCCESS and body:
                _deviations.xfail(
                    "finding E4131-1: an out-of-range ch0 READ_CONFIG offset is neither "
                    f"trimmed nor rejected -- offset {clen + 0x1000} answered "
                    f"SUCCESS with {len(body)} byte(s), so the offset field is not "
                    "bounds-checked"
                )
            assert (status in (proto.Status.ERROR, proto.Status.TOO_LARGE)) or (
                status == proto.Status.SUCCESS and body == b""
            ), (
                f"out-of-range ch0 read offset not trimmed/rejected: "
                f"status={status!r} len={len(body)}"
            )
        # Still synced.
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        assert res.desc.ch_type == proto.ChannelType.MGMT

    def test_stays_synced_after_bad_read(self, wire_transport, wire_discovery):
        """CFG-004: a rejected read does not desync the next valid read."""
        bad = wire_discovery.num_channels + 50
        ch0.request_read_config(wire_transport, bad, 0, proto.READ_CONFIG_MAX)
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        assert res.desc.ch_type == proto.ChannelType.MGMT

    def test_partial_offset_consistency(self, wire_transport, wire_discovery):
        """CFG-009: a slice read at a nonzero offset matches the full read.

        Scoped to a channel that honors offset reads -- some channels (MMIO here,
        finding F3) reject offset>0 with LSTP_ERROR, which is a capability
        difference, not a failure of this assertion.
        """
        ch = ch0.first_partial_read_channel(wire_discovery, wire_transport)
        if ch is None:
            pytest.skip("no channel honors nonzero-offset reads (finding F3)")
        full = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX).config
        if len(full) < 2:
            pytest.skip("channel config too small to slice")
        offset, length = 1, min(len(full) - 1, 8)
        sliced = ch0.read_config(wire_transport, ch.ch_id, offset, length).config
        expected = full[offset : offset + length]
        if sliced != expected and sliced == full[: len(sliced)]:
            _deviations.xfail(
                f"finding E4131-1: ch{ch.ch_id} READ_CONFIG at offset {offset} replied "
                "with the config from offset 0, so the offset field is ignored "
                "rather than applied"
            )
        assert sliced == expected

    def test_response_never_exceeds_rx_capacity(self, wire_transport):
        """CFG-008: an over-large explicit read is clamped/rejected, never overruns."""
        cap = ch0.max_config_len(wire_transport)
        status, body = ch0.request_read_config(wire_transport, 0, 0, cap + 1024)
        if status == proto.Status.SUCCESS:
            assert len(body) <= wire_transport.bulk_rx_size
        else:
            assert status in (proto.Status.TOO_LARGE, proto.Status.ERROR)
        # And the device is still responsive afterwards.
        ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)

    def test_per_channel_read_bounds(self, wire_transport, wire_discovery):
        """RAS-002: every enumerated channel enforces READ_CONFIG bounds.

        Runs the bounds sweep over ch0 *and every discovered subsystem channel*
        -- on the 4-channel EVK image that now includes I2C and UART, not just
        MMIO/GPIO -- so the check is not ch0-only. For each channel three
        conditions must hold:

        * an over-large ``length`` is clamped or rejected and never returns more
          than the bulk-IN capacity (no buffer overrun);
        * a far out-of-range offset (``0xFFF0``) and an offset just past the
          channel's real config length are both rejected with an *empty* body --
          never stale bytes (cf. F9) -- and this is deterministic (checked
          twice); and
        * the link is still synced after the whole sweep.

        Confirmed uniform across MGMT/MMIO/GPIO/I2C/UART on ehub: oversized reads
        clamp to the descriptor and OOB offsets return ``LSTP_ERROR`` with no
        body.
        """
        cap = ch0.max_config_len(wire_transport)
        rx = wire_transport.bulk_rx_size
        reject = (proto.Status.ERROR, proto.Status.TOO_LARGE, proto.Status.NOT_SUPP)
        channels = [0] + [c.ch_id for c in wire_discovery.channels]
        for ch_id in channels:
            # Over-large length: clamped or rejected, never overruns the IN buffer.
            status, body = ch0.request_read_config(wire_transport, ch_id, 0, cap + 1024)
            if status == proto.Status.SUCCESS:
                assert len(body) <= rx, (
                    f"ch{ch_id}: oversized read returned {len(body)} B > rx cap {rx}"
                )
            else:
                assert status in reject, f"ch{ch_id}: oversized read status {status!r}"

            # Out-of-range offsets: rejected with no body, and deterministic (no
            # stale-buffer reply). One offset is far past any config; the other
            # is just past this channel's real config length.
            clen = len(ch0.read_all_config(wire_transport, ch_id).config)
            for offset in (0xFFF0, clen + 16):
                for _ in range(2):
                    status, body = ch0.request_read_config(wire_transport, ch_id, offset, 8)
                    if status not in reject:
                        _deviations.xfail(
                            f"finding E4131-1: ch{ch_id} accepted out-of-range "
                            f"READ_CONFIG offset {offset} (status {status!r}, "
                            f"{len(body)} byte(s)) instead of rejecting it"
                        )
                    assert status in reject, (
                        f"ch{ch_id}: offset {offset} not rejected (status {status!r})"
                    )
                    assert body == b"", (
                        f"ch{ch_id}: offset {offset} returned {len(body)} stale byte(s)"
                    )

        # The whole bounds sweep left the link synced.
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        assert res.desc.ch_type == proto.ChannelType.MGMT

    def test_chunked_read_reassembles(self, wire_transport, wire_discovery):
        """DISC-009: reading a channel in slices reassembles the whole config.

        Requires offset-read support, so it targets a partial-read-capable
        channel (finding F3) and skips if none is present.
        """
        target = ch0.first_partial_read_channel(wire_discovery, wire_transport)
        if target is None:
            pytest.skip("no channel honors nonzero-offset reads (finding F3)")
        whole = ch0.read_all_config(wire_transport, target.ch_id).config
        if len(whole) < 4:
            pytest.skip("channel config too small to chunk")
        half = len(whole) // 2
        a = ch0.read_config(wire_transport, target.ch_id, 0, half).config
        b = ch0.read_config(wire_transport, target.ch_id, half, len(whole) - half).config
        if a + b != whole and b[: len(a)] == a:
            _deviations.xfail(
                f"finding E4131-1: ch{target.ch_id} slice at offset {half} replayed the "
                "leading bytes instead of continuing, so chunked reads cannot "
                "reassemble a config larger than one response"
            )
        assert a + b == whole
        # DISC-009: a slice starting past the end trims to empty (or rejects) --
        # it must never splice stale bytes into the reassembled stream.
        status, tail = ch0.request_read_config(wire_transport, target.ch_id, len(whole) + 32, 16)
        assert (status in (proto.Status.ERROR, proto.Status.TOO_LARGE)) or tail == b"", (
            f"read past end returned {len(tail)} stale byte(s) (status {status!r})"
        )


class TestConfigMode:
    """Config-mode / lock-state read+set (CFG-006), the basis for non-destructive
    config-write tests.

    WRITE_CONFIG_MODE (0x0A) / READ_CONFIG_MODE (0x0B) select where WRITE_CONFIG
    lands: NON_VOLATILE (0x00 To-Flash/OTP), FUSED_LOCKED (0x01, irreversible),
    or VOLATILE (0x02 To-RAM, power-cycle reverts). The mutating config tests run
    in VOLATILE so their writes are non-destructive; this class confirms the
    mechanism up front. FUSED_LOCKED is never written here.
    """

    def test_config_mode_readable(self, wire_transport):
        """SVC-001/SVC-005: READ_CONFIG_MODE reports a known, non-fused state.

        A pure read -- it never sends WRITE_CONFIG_MODE. Must decode to a
        documented mode and, on a bring-up rig, must not be fused/locked (which
        would make the part unprovisionable).
        """
        mode = ch0.read_config_mode(wire_transport)
        assert mode is not None, "READ_CONFIG_MODE did not return a decodable mode"
        assert mode != proto.ConfigMode.FUSED_LOCKED, (
            f"device reports {mode.name}: config is fused/locked"
        )

    def test_volatile_mode_round_trips(self, wire_transport):
        """CFG-006: setting the config mode reads back the value that was written.

        Confirms the non-destructive-write mechanism the mutating tests rely on:
        write VOLATILE (0x02) then NON_VOLATILE (0x00) and check each reads back
        the exact value written (proving the response tracks the request, not a
        constant). Both are reversible; FUSED_LOCKED (0x01) is never written. The
        entry mode (the session default, VOLATILE) is restored, so the device is
        left ready for the other tests.
        """
        entry = ch0.read_config_mode(wire_transport)
        assert entry is not None and entry != proto.ConfigMode.FUSED_LOCKED, (
            f"unexpected entry config mode {entry!r}"
        )
        try:
            for mode in (proto.ConfigMode.VOLATILE, proto.ConfigMode.NON_VOLATILE):
                status = ch0.write_config_mode(wire_transport, mode)
                if status == proto.Status.NOT_SUPP:
                    _deviations.xfail(
                        f"finding E4131-3: WRITE_CONFIG_MODE({mode.name}) answers "
                        "NOT_SUPP -- the part offers no to-RAM config mode, so every "
                        "config write necessarily targets non-volatile storage"
                    )
                assert status == proto.Status.SUCCESS, (
                    f"WRITE_CONFIG_MODE({mode.name}) not accepted"
                )
                assert ch0.read_config_mode(wire_transport) == mode, (
                    f"config mode did not read back {mode.name} after writing it"
                )
        finally:
            # Restore the session default (VOLATILE) so writes stay non-destructive.
            ch0.write_config_mode(wire_transport, entry)
        # Link still synced.
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        assert res.desc.ch_type == proto.ChannelType.MGMT


class TestWriteConfig:
    """ch0 WRITE_CONFIG status and rejection (CFG-005/002).

    Every mutating test here uses :func:`ch0.config_restored`, which runs the
    body in VOLATILE (To-RAM) config mode and restores the snapshot afterwards,
    so no write persists to Flash/OTP -- the tests are non-destructive and a
    power cycle is a belt-and-braces reset, not a requirement.
    """

    def test_idempotent_write_succeeds(self, wire_transport, wire_discovery, volatile_writes):
        """CFG-005: writing each channel's own descriptor back is accepted.

        Exercises EVERY channel, not just the first writable one: a writable-config
        channel (GPIO/I2C/UART) accepts the idempotent descriptor write with
        SUCCESS and reads its descriptor back unchanged; a read-only-config channel
        (MMIO, finding F3) rejects it with NOT_SUPP. At least one channel must be
        writable. Config-body writes are covered by the Tier-4 tests below.
        """
        writable = 0
        for ch in wire_discovery.channels:
            before = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
            status, _ = ch0.write_desc(
                wire_transport,
                ch.ch_id,
                0,
                before.desc.ch_type,
                before.desc.ch_flags,
                before.desc.ch_name,
                raise_on_error=False,
            )
            if status == proto.Status.NOT_SUPP:
                continue  # read-only config channel (MMIO, finding F3)
            assert status == proto.Status.SUCCESS, (
                f"ch{ch.ch_id} ({ch.type_name}): idempotent descriptor write -> "
                f"{proto.Status(status).name} (expected SUCCESS or NOT_SUPP)"
            )
            after = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
            assert after.desc.ch_type == before.desc.ch_type
            assert after.desc.ch_name == before.desc.ch_name
            writable += 1
        assert writable, "no channel accepted an idempotent descriptor write (F3)"

    def test_reserved_flag_bits_ignored(self, wire_transport, wire_discovery):
        """RAS-010: reserved channel-flag bits must be ignored or rejected (all channels).

        Only bit 0 (ENABLE) is defined in the descriptor ``ch_flags``; the rest
        are reserved. SADD RAS-010 requires reserved bits to be ignored (masked
        off) or the write rejected -- never stored verbatim. For EVERY channel
        that accepts a descriptor write this sets reserved bit 1 (keeping ENABLE)
        and reads the flags back; a read-only channel (MMIO, finding F3) that
        rejects the write is compliant (the bit cannot be stored). Descriptor/flag
        writes *do* latch on this hub (unlike a partial config-body write, finding
        F12) -- confirmed by ENABLE toggling a channel's visibility -- and here the
        reserved bit is *stored* (flags 0x01 -> 0x03, finding F17), so the
        spec-correct assertion xfails. Runs in VOLATILE mode and restores each
        channel's original flags, so nothing persists.
        """
        stored: list[str] = []
        checked = 0
        with ch0.volatile_config(wire_transport):
            for ch in wire_discovery.channels:
                before = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
                orig = before.desc.ch_flags
                try:
                    status, _ = ch0.write_desc(
                        wire_transport,
                        ch.ch_id,
                        0,
                        before.desc.ch_type,
                        orig | 0x02,
                        before.desc.ch_name,
                        raise_on_error=False,
                    )
                    if status != proto.Status.SUCCESS:
                        continue  # read-only channel rejects the write (compliant)
                    checked += 1
                    got = ch0.read_config(
                        wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX
                    ).desc.ch_flags
                    if got & 0x02:
                        stored.append(f"{ch.type_name} 0x{orig:02x}->0x{got:02x}")
                    else:
                        assert (got & 0x02) == 0, f"ch{ch.ch_id}: flags 0x{got:02x}"
                finally:
                    ch0.write_desc(
                        wire_transport,
                        ch.ch_id,
                        0,
                        before.desc.ch_type,
                        orig,
                        before.desc.ch_name,
                        raise_on_error=False,
                    )
        if stored:
            _deviations.xfail(
                "finding F17: reserved channel-flag bit stored verbatim on "
                f"channels {', '.join(stored)}; SADD RAS-010 requires reserved "
                "bits be ignored (masked) or the write rejected"
            )
        assert checked, "no channel accepted a flag write to exercise reserved bits"

    def test_write_invalid_channel_rejected(self, wire_transport, wire_discovery, volatile_writes):
        """CFG-002/005: WRITE_CONFIG to an out-of-range channel is rejected."""
        bad = wire_discovery.num_channels + 50
        status, _ = ch0.write_desc(
            wire_transport, bad, 0, proto.ChannelType.GPIO, 0, "bad", raise_on_error=False
        )
        assert status != proto.Status.SUCCESS

    def test_write_reads_back_exact(self, wire_transport, wire_discovery):
        """CFG-001 (single image): a distinct config write reads back byte-exact (all channels).

        For EVERY channel with a writable, multi-byte config body, programs a
        *distinct* image (one mid-body byte flipped, via a full-body WRITE_CONFIG
        which applies in VOLATILE on GPIO and UART alike) and asserts READ_CONFIG
        returns the exact layout: the addressed byte holds the new value and every
        other byte is unchanged. This proves program->read-back fidelity for the
        running image, not just that a write is accepted. Channels with no writable
        body (MMIO, finding F3) or a single-byte body too small for a mid-byte flip
        (I2C speed) are skipped; at least one channel must be exercised. Runs in
        VOLATILE mode via :func:`ch0.config_restored`, so the write is reverted.
        The full NVPOR channel-type matrix still needs alternate firmware (Tier 8).
        """
        exercised = 0
        for ch in wire_discovery.channels:
            with ch0.config_restored(wire_transport, ch.ch_id) as snap:
                body = bytes(snap.config)
                if len(body) < 2:
                    continue  # read-only (MMIO) or single-byte (I2C speed) body
                off = len(body) // 2  # a nonzero, mid-body offset
                distinct = bytearray(body)
                distinct[off] ^= 0xFF
                distinct = bytes(distinct)
                status, _ = ch0.request_write_body(wire_transport, ch.ch_id, distinct, offset=0)
                if status != proto.Status.SUCCESS:
                    continue  # read-only config channel (finding F3)
                after = ch0.read_all_config(wire_transport, ch.ch_id).config
                assert after == distinct, (
                    f"ch{ch.ch_id} ({ch.type_name}): read-back body is not "
                    f"byte-exact after a distinct full-body write (only offset "
                    f"{off} should differ from the original)"
                )
                exercised += 1
        assert exercised, "no writable multi-byte channel to exercise read-back fidelity"

    def test_partial_write_preserves_neighbours(self, wire_transport, wire_discovery):
        """CFG-009: a partial (nonzero-offset) WRITE_CONFIG changes only the
        addressed byte and preserves its neighbours -- swept across all channels.

        For EVERY channel with a writable multi-byte body, a single *distinct* byte
        (current value XOR 0xFF) is written at a mid-body offset. The spec-correct
        readback requires exactly that offset to hold the new value (offset honored)
        with every other byte unchanged (neighbours preserved).

        Result on this hub is channel-split (finding F12): the **GPIO** body applies
        the partial write and reads it back exactly, but the **UART** body answers
        LSTP_SUCCESS and *drops* it -- only a full-body UART write latches
        ("ACK-and-drop"). A false success is a defect: SADD requires a partial write
        to either take effect or be rejected NOT_SUPP, never ACKed without effect.
        Neighbour-preservation is asserted as a hard invariant on every channel that
        ACKs the write (the dropped write corrupts nothing); the apply/read-back
        half xfails naming the ACK-and-drop channels. Runs in VOLATILE via
        ``config_restored`` (I2C's 1-byte body and MMIO's read-only body are too
        small / not writable and are skipped).
        """
        ack_dropped: list[str] = []
        applied = 0
        for ch in wire_discovery.channels:
            with ch0.config_restored(wire_transport, ch.ch_id) as snap:
                body = bytes(snap.config)
                if len(body) < 3:
                    continue  # MMIO (read-only) / I2C (1-byte speed) -- no mid offset
                off = len(body) // 2  # a nonzero, mid-body offset
                new = bytes([body[off] ^ 0xFF])
                status, _ = ch0.request_write_body(wire_transport, ch.ch_id, new, offset=off)
                if status != proto.Status.SUCCESS:
                    continue  # body read-only at a nonzero offset on this channel
                got = ch0.read_all_config(wire_transport, ch.ch_id).config
                # Hard invariant: a partial write must never corrupt neighbours,
                # whether or not the addressed byte is applied.
                assert got[:off] == body[:off] and got[off + 1 :] == body[off + 1 :], (
                    f"{ch.type_name}: partial write at {off} changed neighbouring bytes"
                )
                if got[off : off + 1] == new:
                    got2 = ch0.read_all_config(wire_transport, ch.ch_id).config
                    assert got2 == got, f"{ch.type_name}: nondeterministic partial-write readback"
                    applied += 1
                else:
                    ack_dropped.append(ch.type_name)
        if ack_dropped:
            _deviations.xfail(
                "finding F12: a partial (nonzero-offset) config-body write is "
                f"answered LSTP_SUCCESS but does not latch on channels "
                f"{', '.join(ack_dropped)} (neighbours preserved); SADD CFG-009 "
                "requires a partial write to take effect or be rejected NOT_SUPP, "
                "not a false success"
            )
        assert applied, "no channel accepted a nonzero-offset config-body write"

    def test_write_invalid_offset_rejected(self, wire_transport, wire_discovery):
        """CFG-005: a WRITE_CONFIG far past the config is rejected (all channels).

        SADD CFG-005 requires an out-of-range write offset to fail
        (LSTP_ERROR/LSTP_TOO_LARGE). For EVERY writable channel a write far past
        the config region (offset + 0x1000) must be rejected; a read-only channel
        (MMIO, F3) rejects it too. Both GPIO and UART reject a far offset (unlike
        the *near* boundary, which UART under-validates -- see
        ``test_write_size_boundary``). Each channel is snapshotted/restored.
        """
        checked = 0
        for ch in wire_discovery.channels:
            with ch0.config_restored(wire_transport, ch.ch_id) as snap:
                far = len(snap.config) + 0x1000
                status, _ = ch0.request_write_body(wire_transport, ch.ch_id, b"\x00", offset=far)
                assert status in (
                    proto.Status.ERROR,
                    proto.Status.TOO_LARGE,
                    proto.Status.NOT_SUPP,
                ), (
                    f"ch{ch.ch_id} ({ch.type_name}): WRITE_CONFIG at offset {far} "
                    f"(past the {len(snap.config)}-byte config) -> "
                    f"{proto.Status(status).name}, SADD requires reject"
                )
                checked += 1
        assert checked, "no channel to exercise the far-offset rejection"

    def test_write_too_large_rejected(self, wire_transport, wire_discovery):
        """CFG-005/CFG-008: a body larger than the channel config is rejected (all channels).

        A WRITE_CONFIG whose body exceeds the channel's config region must be
        answered LSTP_TOO_LARGE/LSTP_ERROR, never silently truncated-and-applied.
        For EVERY writable channel an oversized body (kept within one bulk-OUT so
        this exercises config-size validation, not USB packetization) is sent;
        GPIO rejects it, but UART accepts an over-region body (finding F12: UART
        config writes under-validate the region size), so the spec-correct
        assertion xfails naming the offending channels. Each channel is restored.
        """
        accepted: list[str] = []
        checked = 0
        for ch in wire_discovery.channels:
            if not ch0.supports_desc_write(wire_transport, ch.ch_id):
                continue  # read-only config channel (MMIO, finding F3)
            with ch0.config_restored(wire_transport, ch.ch_id) as snap:
                n = len(snap.config)
                headroom = wire_transport.bulk_tx_size - proto.HEADER_SIZE - 64
                over = min(n + 256, max(headroom, n + 1))
                if over <= n:
                    continue
                body = (bytes(snap.config) + b"\x00" * over)[:over]
                status, _ = ch0.request_write_body(wire_transport, ch.ch_id, body)
                checked += 1
                if status == proto.Status.SUCCESS:
                    accepted.append(f"{ch.type_name} ({over}B > {n}B)")
                else:
                    assert status in (proto.Status.ERROR, proto.Status.TOO_LARGE), (
                        f"ch{ch.ch_id} ({ch.type_name}): oversized write -> "
                        f"{proto.Status(status).name}"
                    )
        if accepted:
            _deviations.xfail(
                "finding F12: oversized WRITE_CONFIG accepted on channels "
                f"{', '.join(accepted)}; SADD CFG-005/008 require an over-region "
                "body be rejected"
            )
        assert checked, "no writable channel to exercise the oversized-body rejection"

    def test_write_size_boundary(self, wire_transport, wire_discovery):
        """CFG-008: WRITE_CONFIG honours the config-region size boundary (all channels).

        For EVERY writable multi-byte channel, a body of exactly the region length
        is accepted (the accept side), while a body one byte past the region --
        whether an oversized body at offset 0 or a single byte at the first
        out-of-region offset -- must be rejected (LSTP_ERROR/LSTP_TOO_LARGE),
        never silently accepted. GPIO enforces the boundary exactly; UART accepts
        both a +1 body and an at-end-offset write (finding F12: UART under-
        validates the region size), so the spec-correct reject side xfails naming
        the non-enforcing channels. (The multi-packet framing / re-sync behaviour
        above the bulk limit is tracked separately under RAS-015.) Runs in VOLATILE
        mode via :func:`ch0.config_restored`, so nothing persists.
        """
        reject = (proto.Status.ERROR, proto.Status.TOO_LARGE, proto.Status.NOT_SUPP)
        not_enforced: list[str] = []
        checked = 0
        for ch in wire_discovery.channels:
            with ch0.config_restored(wire_transport, ch.ch_id) as snap:
                n = len(snap.config)
                if n < 2:
                    continue  # read-only (MMIO) or single-byte (I2C speed) body
                # Accept side: an exact-length (idempotent) body is accepted.
                status, _ = ch0.request_write_body(wire_transport, ch.ch_id, snap.config, offset=0)
                if status != proto.Status.SUCCESS:
                    continue  # body not writable in this mode (finding F3)
                checked += 1
                # One byte past the boundary (oversized body at offset 0).
                over, _ = ch0.request_write_body(
                    wire_transport, ch.ch_id, snap.config + b"\x00", offset=0
                )
                ch0.request_write_body(wire_transport, ch.ch_id, snap.config, offset=0)
                # A single byte at the first out-of-region offset.
                off, _ = ch0.request_write_body(wire_transport, ch.ch_id, b"\x00", offset=n)
                if over not in reject or off not in reject:
                    not_enforced.append(
                        f"{ch.type_name} (+1={proto.Status(over).name}, "
                        f"end@{n}={proto.Status(off).name})"
                    )
        if not_enforced:
            _deviations.xfail(
                "finding F12: config-region size boundary not enforced on channels "
                f"{', '.join(not_enforced)}; SADD CFG-008 requires oversized / "
                "out-of-region writes be rejected"
            )
        assert checked, "no writable multi-byte channel to exercise the size boundary"

    def test_ch0_malformed_write_rejected(self, wire_transport):
        """CFG-005/DISC-005: a malformed/zero ch0 descriptor write must be rejected.

        The management descriptor governs discoverability, so a WRITE_CONFIG to
        ch0 carrying an all-zero descriptor (blank name, num_channels=0) must be
        rejected (spec-correct) rather than silently accepted. On this firmware it
        is accepted and blanks the interface (finding F6), so the test captures
        the good ch0 descriptor first, restores it unconditionally, re-verifies
        discovery, then xfails citing F6; it flips to a hard pass once ch0 writes
        are validated (or ch0 is write-protected).

        Non-destructive: the whole exchange runs in VOLATILE (To-RAM) config mode
        (:func:`ch0.volatile_config`), so even if the hub blanks the management
        descriptor it does so in RAM only -- the in-test restore returns it, and
        a power cycle would clear it regardless. No Flash/OTP write occurs, so
        this no longer needs ``--allow-destructive``.
        """
        with ch0.volatile_config(wire_transport):
            good = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
            status = None
            try:
                status, _ = ch0.write_desc(
                    wire_transport,
                    0,
                    0,
                    0,
                    0,
                    "",
                    config=b"\x00" * len(good.config),
                    raise_on_error=False,
                )
            finally:
                # Always restore the known-good management descriptor + config.
                ch0.write_desc(
                    wire_transport,
                    0,
                    0,
                    good.desc.ch_type,
                    good.desc.ch_flags,
                    good.desc.ch_name,
                    config=good.config,
                    raise_on_error=False,
                )
            restored = ch0.discover(wire_transport)
        assert restored.num_channels >= 1, "ch0 discovery not restored after malformed write"
        if status == proto.Status.SUCCESS:
            _deviations.xfail(
                "finding F6: ch0 accepted a malformed/zero descriptor write "
                "(blanks the management interface); SADD requires rejection"
            )
        assert status != proto.Status.SUCCESS, (
            f"malformed ch0 write -> {proto.Status(status).name} (expected rejection)"
        )

    def test_oversized_overflow_rejected_not_reparsed(self, wire_transport, wire_discovery):
        """CFG-008/RAS-015: an oversized bulk-OUT must be rejected as one frame and
        must NOT spawn a spurious second response from its overflow packet.

        Spec-correct assertion (SADD RAS-015/CFG-008): a frame whose total spills a
        *valid* request into a second USB packet is handled as a single unit; the
        trailing bytes must not be re-parsed and executed on their own.

        Method: capture the probe request's response when sent alone; then send
        ``[filler frame exactly one USB packet long][same probe request]`` as a
        single bulk-OUT, so the probe starts at the overflow-packet boundary. The
        probe's standalone reply must NOT reappear as a second, unsolicited
        response.

        The probe deliberately reads a *named subsystem channel*, so its reply
        carries that channel's name (e.g. ``MMIO``/``GPIO``) -- content the
        reserved filler or a zero-parsed packet could never produce, so a match
        unambiguously means the overflow packet was executed as our planted
        request.

        On this firmware that second response DOES appear (finding F1:
        per-USB-packet framing), so the test xfails citing F1; it flips to a hard
        pass once the device consumes the whole transfer as one frame. The link is
        always drained afterwards to recover.
        """
        sub = next(
            (c for c in wire_discovery.channels if c.ch_type != proto.ChannelType.MGMT), None
        )
        target = sub.ch_id if sub else 0
        probe = proto.build_request(
            0, proto.Ch0Cmd.READ_CONFIG, proto.pack_ch0_read_req(target, 0, proto.READ_CONFIG_MAX)
        )

        # Baseline: the probe request's response when sent by itself.
        wire_transport.drain()
        wire_transport.send_raw(probe)
        baseline = wire_transport.recv_raw()

        # Frame 1 is a NON-MUTATING reserved-command frame padded to exactly one
        # USB packet, so the appended probe request lands at the start of the
        # overflow packet (where F1 re-parses it). A WRITE_CONFIG filler must NOT
        # be used here: ch0 WRITE_CONFIG is accepted and would overwrite the
        # management descriptor. The reserved command is answered NOT_SUPP (a
        # reply distinct from the probe's), and its intra-packet padding is
        # dropped (finding F2).
        tx = wire_transport.bulk_tx_size
        reserved_cmd = 0x7E
        filler = proto.pack_header(0, reserved_cmd, 0)
        filler += b"\x00" * (tx - len(filler))
        assert len(filler) == tx

        # Send [filler][probe] as one bulk-OUT and collect every response,
        # always draining so a desync never leaks into later tests.
        responses: list[bytes] = []
        wire_transport.drain()
        wire_transport.send_raw(filler + probe)
        try:
            r = wire_transport.try_recv_raw(timeout_ms=proto.USB_RESPONSE_TIMEOUT_MS)
            while r is not None:
                responses.append(r)
                r = wire_transport.try_recv_raw(timeout_ms=200)
        finally:
            wire_transport.drain(timeout_ms=300)

        # The reserved filler never yields the probe's reply, so finding this
        # baseline among the responses means the trailing request was re-parsed
        # from the overflow packet and executed as if sent on its own.
        if baseline in responses:
            _deviations.xfail(
                "finding F1: the request injected into the overflow packet was "
                "re-parsed and executed as a separate frame; SADD RAS-015/CFG-008 "
                "require the oversized frame to be rejected as one unit "
                f"(responses={[r.hex() for r in responses]})"
            )
        # Spec-correct: the oversized transfer produced no spurious re-executed
        # response from its overflow packet.
        assert baseline not in responses


class TestChannelEnable:
    """Per-channel enable/disable via the descriptor ENABLE flag (DISC-010).

    Both tests are parametrised over every subsystem channel type so each channel
    reports its own status. Clearing bit 0 (``CH_FLAG_ENABLE``) in a channel's
    descriptor really takes the channel down: its ch0 config read then answers
    LSTP_ERROR and its data path stops serving. Every write runs in VOLATILE mode
    with the original flags restored, so the in-test restore (and a power cycle)
    bring the channel back.

    The data path when disabled is a clean rejection on GPIO and UART (both answer
    LSTP_NOT_SUPP), but on I2C the ENABLE flag write itself is destructive: a bare
    disable->re-enable toggle (nothing in between) leaves the channel reporting
    enabled with working config reads, yet the next bus transaction hangs the bulk
    link (finding F18, isolated 2026-07-23; sticky across USB reset, needs a power
    cycle). So *both* I2C cases are xfailed without being executed -- CI can never
    wedge the shared rig. MMIO cannot be disabled at all (its config is read-only,
    finding F3: the flag write is rejected NOT_SUPP).
    """

    @pytest.mark.parametrize("ch_type", _SUBSYS_TYPES, ids=lambda t: t.name)
    def test_disable_takes_channel_down(self, wire_transport, wire_discovery, ch_type):
        """DISC-010: clearing ENABLE disables this channel (config read -> ERROR).

        Captures the descriptor, clears ENABLE in VOLATILE, and asserts the channel
        is no longer usable, then restores it and re-checks it is usable again. The
        disabled-channel config read returning LSTP_ERROR -- rather than a readable
        descriptor with ENABLE=0 -- is itself a deviation (finding F19: a disabled
        channel should stay identifiable by name/type), so the test xfails on it
        while still confirming the disable by effect. MMIO is read-only config
        (finding F3):
        the flag write is rejected NOT_SUPP and the channel stays up -- asserted as
        the documented exception. I2C is xfailed *without executing*: the ENABLE
        toggle itself corrupts the I2C data path (finding F18), and since this test
        would restore ENABLE and pass on config reads alone, it would silently leave
        the bus wedged for every later I2C data test -- so it is not run.
        """
        ch = next((c for c in wire_discovery.channels if c.ch_type == ch_type), None)
        if ch is None:
            pytest.skip(f"no {ch_type.name} channel on this layout")
        if ch_type == proto.ChannelType.I2C:
            _deviations.unsafe_to_probe(
                "F18",
                "toggling the I2C ENABLE flag (clear then restore, even in VOLATILE) "
                "kills the I2C data path -- config reads still report the channel "
                "enabled, but the next bus transaction hangs the bulk link (sticky "
                "across USB reset; recovery needs a power cycle). Isolated to the "
                "ENABLE toggle itself, not to I/O while disabled",
            )
        before = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
        orig = before.desc.ch_flags
        # Baseline: the ENABLE bit starts set (so the round-trip below is a real
        # 1 -> 0 -> 1 toggle, not a no-op on an already-clear flag).
        assert before.desc.enabled, f"{ch_type.name} ENABLE not set at baseline"
        disabled_read_deviation = False
        with ch0.volatile_config(wire_transport):
            try:
                status, _ = ch0.write_desc(
                    wire_transport,
                    ch.ch_id,
                    0,
                    before.desc.ch_type,
                    orig & ~proto.CH_FLAG_ENABLE,
                    before.desc.ch_name,
                    raise_on_error=False,
                )
                if status == proto.Status.NOT_SUPP:
                    # Read-only config channel (MMIO, F3): cannot be disabled, so
                    # the flag is unchanged -- read it back and confirm still set.
                    still = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
                    assert still.desc.enabled, (
                        f"{ch_type.name} rejected the disable but is not enabled"
                    )
                    return
                assert status == proto.Status.SUCCESS, (
                    f"{ch_type.name}: disable -> {proto.Status(status).name}"
                )
                # DISC-010 / finding F19: the disabled channel SHOULD stay
                # descriptor-readable and report ENABLE=0 so the host can still
                # identify it (name/type). This hub instead answers LSTP_ERROR to a
                # config read of a disabled channel, so the clear can only be proven
                # by *effect* (see test_disabled_channel_rejects_io: the data path
                # answers NOT_SUPP). Keep the spec-correct assertion and xfail the
                # deviation so a firmware fix flips this green.
                try:
                    dis = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
                except proto.LstpStatusError as ei:
                    assert ei.status == proto.Status.ERROR, (
                        f"{ch_type.name}: disabled config read -> "
                        f"{proto.Status(ei.status).name}, expected a readable "
                        "ENABLE=0 descriptor (or LSTP_ERROR, finding F19)"
                    )
                    disabled_read_deviation = True
                else:
                    assert not dis.desc.enabled, (
                        f"{ch_type.name}: descriptor still reports ENABLE set after clearing it"
                    )
            finally:
                ch0.write_desc(
                    wire_transport,
                    ch.ch_id,
                    0,
                    before.desc.ch_type,
                    orig,
                    before.desc.ch_name,
                    raise_on_error=False,
                )
        # Re-enable direction *is* confirmed by reading the flag back: ENABLE is
        # set again and the descriptor {type, name} round-trips unchanged.
        after = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
        assert after.desc.enabled, f"{ch_type.name} not re-enabled after restore"
        assert after.desc.ch_flags == orig, (
            f"{ch_type.name}: flags not restored ({after.desc.ch_flags:#04x} != {orig:#04x})"
        )
        assert after.desc.ch_type == before.desc.ch_type
        assert after.desc.ch_name == before.desc.ch_name
        if disabled_read_deviation:
            _deviations.xfail(
                "finding F19: a disabled channel's ch0 config read returns "
                "LSTP_ERROR instead of a readable ENABLE=0 descriptor, so the host "
                "cannot identify a disabled channel by name/type. The disable itself "
                "is confirmed by effect (data path -> NOT_SUPP)."
            )

    @pytest.mark.parametrize("ch_type", _SUBSYS_TYPES, ids=lambda t: t.name)
    def test_disabled_channel_rejects_io(self, wire_transport, wire_discovery, ch_type):
        """DISC-010: a disabled channel rejects data-path I/O (not just its config).

        GPIO (`GET_VALUE`) and UART (`WRITE`) both answer LSTP_NOT_SUPP while
        disabled -- proving the data path is really down, not just the config view.
        MMIO has no disable path (read-only config, F3) so it is skipped. I2C is
        xfailed *without executing*: a data read to a disabled I2C channel gets no
        response and hangs the bulk link (finding F18), which would wedge the rig.
        The channel is restored to ENABLE afterwards.
        """
        ch = next((c for c in wire_discovery.channels if c.ch_type == ch_type), None)
        if ch is None:
            pytest.skip(f"no {ch_type.name} channel on this layout")
        if ch_type == proto.ChannelType.MMIO:
            pytest.skip("MMIO config is read-only (F3); the channel cannot be disabled")
        if ch_type == proto.ChannelType.I2C:
            _deviations.unsafe_to_probe(
                "F18",
                "on I2C the ENABLE flag write itself corrupts the data path -- "
                "clearing ENABLE (to reach this disabled-I/O check) already wedges "
                "the bulk link, and even a clean disable->re-enable toggle kills "
                "subsequent bus I/O (sticky across USB reset; needs a power cycle), "
                "unlike the clean LSTP_NOT_SUPP that GPIO/UART return",
            )
        before = ch0.read_config(wire_transport, ch.ch_id, 0, proto.READ_CONFIG_MAX)
        orig = before.desc.ch_flags
        with ch0.volatile_config(wire_transport):
            try:
                ch0.write_desc(
                    wire_transport,
                    ch.ch_id,
                    0,
                    before.desc.ch_type,
                    orig & ~proto.CH_FLAG_ENABLE,
                    before.desc.ch_name,
                    raise_on_error=False,
                )
                if ch_type == proto.ChannelType.GPIO:
                    status, _ = wire_transport.request(
                        ch.ch_id,
                        gpio.GpioCmd.GET_VALUE,
                        (0).to_bytes(2, "little"),
                        raise_on_error=False,
                    )
                else:  # UART
                    status = _uart_disabled_write_status(wire_transport, ch.ch_id)
                got = proto.Status(status).name if status is not None else "NO-RESPONSE"
                assert status == proto.Status.NOT_SUPP, (
                    f"disabled {ch_type.name} data I/O -> {got}, expected NOT_SUPP"
                )
            finally:
                ch0.write_desc(
                    wire_transport,
                    ch.ch_id,
                    0,
                    before.desc.ch_type,
                    orig,
                    before.desc.ch_name,
                    raise_on_error=False,
                )


class TestServiceability:
    """Security/serviceability over the wire (SVC-001/005)."""

    def test_no_production_fw_update(self, wire_transport):
        """SVC-001: production ROM exposes no firmware-update path on ch0.

        The protocol defines four management opcodes -- READ_CONFIG (0x08),
        WRITE_CONFIG (0x09), WRITE_CONFIG_MODE (0x0A) and READ_CONFIG_MODE (0x0B);
        none is a firmware-update or provisioning command. This test:

        * pins that documented set, so a future FW-update/mfg opcode added to the
          protocol layer trips this test rather than sneaking in; and
        * sweeps the *entire reserved request opcode space* (0x00..0x7F, i.e. the
          request half where bit 7 is clear) minus the documented opcodes, and
          asserts each reserved opcode is answered LSTP_NOT_SUPP/LSTP_ERROR (never
          LSTP_SUCCESS) and never desyncs the link.

        Safety: the sweep sends an *empty* payload and explicitly excludes the two
        state-changing documented opcodes -- WRITE_CONFIG (mutates config) and
        WRITE_CONFIG_MODE (can fuse/lock when given 0x01) -- so it cannot mutate
        or lock the device. (0x0B READ_CONFIG_MODE is a read; it only reports the
        lock state and is excluded as documented, not probed as reserved.) This is
        the authoritative reserved-opcode sweep the earlier single-opcode probe
        was gated on.
        """
        documented = {c.value for c in proto.Ch0Cmd}
        assert documented == {
            proto.Ch0Cmd.READ_CONFIG,
            proto.Ch0Cmd.WRITE_CONFIG,
            proto.Ch0Cmd.WRITE_CONFIG_MODE,
            proto.Ch0Cmd.READ_CONFIG_MODE,
        }, (
            "ch0 command set changed; review whether a firmware-update/provisioning "
            "opcode was added before trusting this SVC-001 sweep"
        )
        honored = []
        for cmd in range(0x00, 0x80):  # request half only (bit 7 == response flag)
            if cmd in documented:
                continue  # documented opcodes (WRITE_CONFIG/WRITE_CONFIG_MODE mutate)
            status, _ = wire_transport.request(0, cmd, b"", raise_on_error=False)
            if status == proto.Status.SUCCESS:
                honored.append(cmd)
            # The link must stay synced after every reserved opcode.
            res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
            if res.desc.ch_type != proto.ChannelType.MGMT:
                _deviations.xfail(
                    f"finding E4131-4: reserved ch0 opcode 0x{cmd:02X} desynced the "
                    f"management link -- the next READ_CONFIG came back as "
                    f"ch_type {res.desc.ch_type!r} instead of MGMT"
                )
            assert res.desc.ch_type == proto.ChannelType.MGMT, (
                f"reserved opcode 0x{cmd:02X} desynced the management link"
            )
        # Spec-correct: no undocumented ch0 opcode is honored (a honored reserved
        # opcode would be a possible undocumented FW-update/provisioning path).
        assert not honored, (
            "reserved ch0 opcode(s) honored (possible undocumented FW-update/"
            f"provisioning path): {[hex(c) for c in honored]}"
        )

    def test_manufacturing_trace(self, wire_transport, wire_discovery, board_cfg):
        """SVC-005: revision + version + layout are captured and matched to the image.

        SADD SVC-005 requires the trace fields to be matched to the programmed
        product image. The wire suite matches them to the board YAML that
        describes that flashed image: bcdDevice decodes as a u16 and the protocol
        version is the expected constant, and -- crucially -- the interface name
        equals the YAML ``device_name`` and the enumerated channel set (count +
        ``<intf>_<ch>`` names + types) equals the YAML ``init.*`` layout. A
        golden bcdDevice can be pinned via ``expected_bcd_device`` in the board
        YAML when the reference value is known.
        """
        assert 0 <= wire_transport.bcd_device <= 0xFFFF
        assert wire_discovery.lstp_version == proto.LSTP_VERSION
        assert wire_discovery.num_channels == len(wire_discovery.channels)
        # Every channel reports a decodable type/name triple.
        for ch in wire_discovery.channels:
            assert isinstance(ch.type_name, str) and ch.type_name

        # Match the captured trace to the programmed image described by the YAML.
        expected_name = str(board_cfg.get("device_name") or "")
        if expected_name:
            assert wire_discovery.intf_name.casefold() == expected_name.casefold(), (
                f"trace interface name {wire_discovery.intf_name!r} != programmed "
                f"image device_name {expected_name!r}"
            )
        expected = _expected_name_types(board_cfg)
        if expected:
            intf = wire_discovery.intf_name
            got = {_display_name(intf, ch): ch.ch_type for ch in wire_discovery.channels}
            problems = [
                f"{name}: type {proto.ChannelType(got[name]).name if name in got else '<missing>'}"
                f" != expected {t.name if t else '?'}"
                for name, t in expected.items()
                if name not in got or (t is not None and got[name] != t)
            ]
            assert not problems, (
                "manufacturing trace layout != programmed image (board YAML):\n  "
                + "\n  ".join(problems)
            )
        golden_bcd = board_cfg.get("expected_bcd_device")
        if golden_bcd:  # 0 / null / absent => not pinned
            assert wire_transport.bcd_device == int(golden_bcd), (
                f"bcdDevice 0x{wire_transport.bcd_device:04x} != golden 0x{int(golden_bcd):04x}"
            )


class TestConfigLock:
    """Config lock / fuse (SVC-004).

    The lock is expressed via WRITE_CONFIG_MODE (0x0A) with the FUSED_LOCKED
    (0x01) state. The *reversible* config-mode round-trip (CFG-006) is covered
    non-destructively by :class:`TestConfigMode`; the case below actually fuses
    the part, which is irreversible, so it stays gated behind --allow-destructive
    and is skipped on the shared bring-up rig even then.
    """

    @pytest.mark.destructive
    def test_write_after_lock_rejected(self, wire_transport, allow_destructive):
        """SVC-004: WRITE_CONFIG after a config fuse (WRITE_CONFIG_MODE=0x01) is
        rejected.

        The wire format is now known -- WRITE_CONFIG_MODE with FUSED_LOCKED
        (0x01) locks the config, after which WRITE_CONFIG must be refused. Unlike
        the VOLATILE-mode tests this cannot be made non-destructive: fusing is
        one-time-programmable and a power cycle does NOT revert it. It is
        therefore left skipped even under --allow-destructive so it never runs on
        the shared rig; run it only on a sacrificial part by removing this skip.
        """
        pytest.skip(
            "irreversible fuse (WRITE_CONFIG_MODE=FUSED_LOCKED); run only on a "
            "sacrificial part -- not exercised on the shared bring-up rig"
        )
