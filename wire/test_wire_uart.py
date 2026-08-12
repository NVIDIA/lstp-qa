# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Tier 3B -- UART functional scenarios over the wire (libusb, driver detached).
#
# Drives the LSTP UART channel directly as LSTP commands:
#   - config read (speed / framing)                       (UART discovery)
#   - full supported baud ladder programs + reads back    (UART-003)
#   - TX/RX round-trip via peer echo, printable payloads  (UART-002, partial)
#   - byte-exact binary loopback (opt-in real short)      (UART-002, FULL)
#   - bounded RX burst decoupled from TX size             (UART-002 RX path)
#   - TX write-length bounds -> TOO_LARGE, no desync      (UART-006 / RAS-002)
#   - config value validation: data_bits / stop_bits      (UART-004 / UART-007)
#   - flow-control-mode policy: reject-or-ignore          (UART-005, xfail F12)
#   - break generation expected supported (xfail F11)     (UART-010)
#   - loopback soak                                       (UART-009, slow)
#
# Rig / safety note: on the hub-in-a-host rig the UART TX/RX pair is cabled to
# the host's own serial console (a login getty), NOT a passive loopback. It is a
# real byte echo (so the data path round-trips), but it is a *login prompt*. The
# loopback tests therefore drive it as a SOFT loopback through :mod:`softloop`,
# which never transmits CR/LF (so nothing is ever submitted to the login) and
# clears the console line with Ctrl-U (VKILL) around each exchange. No getty or
# system state is touched. Consequently soft loopback is limited to printable,
# newline-free bytes; byte-exact *binary* loopback and RX packetization *timing*
# (UART-008) require a real hardware TX<->RX short -- opt in with
# ``--uart-loopback-raw`` (see coverage doc). Autonomous, non-TX-gated RX stress
# (UART-011 overrun) needs an active bench traffic source and is not covered here.
#
# Bounds and break assert on the TX **status** only, so they are independent of
# what sits on the far end of the line.

from __future__ import annotations

import struct
import time

import pytest

import _deviations
import lstp_proto as proto
import softloop
from ops import ch0, uart

pytestmark = pytest.mark.transport("libusb")

# SADD UART-003 supported baud-rate ladder (bit/s). Every one of these programs
# into the config ``Speed`` field and reads back on the wire (see
# ``test_supported_baud_rates_program``).
#
# NB: 250000 programs fine over the wire, but has no standard POSIX ``B250000``
# constant, so the driver's ``lstp_baud_to_speed()`` map (lstp-uart.c) would map
# it to B0 -- a driver-termios (custom-divisor / BOTHER) gap at the tty layer,
# not a wire/device limit. Flagged in the coverage doc.
_SADD_BAUDS = (9600, 19200, 38400, 57600, 115200, 250000, 500000, 1000000)


class TestUartChannel:
    def test_channel_enumerates(self, wire_discovery, uart_channel, uart_expected):
        """UART channel enumerates as the board's declared UART device name."""
        assert uart_channel.ch_type == proto.ChannelType.UART
        assert uart_channel.name
        got = f"{wire_discovery.intf_name}_{uart_channel.name}"
        assert got == uart_expected["name"], (
            f"UART channel enumerates as {got!r}; board declares {uart_expected['name']!r}"
        )

    def test_config_readable(self, wire_transport, uart_channel, uart_expected):
        """UART config decodes to a sane framing and matches the board baud.

        Beyond a sane framing (5..8 data bits, 1/2 stop, known parity), the
        decoded line speed must equal the board YAML's ``baud`` for this device
        -- the "supported" rate the flashed image is configured for -- rather
        than merely being nonzero.
        """
        cfg = uart.read_config(wire_transport, uart_channel.ch_id)
        assert cfg.speed > 0, f"UART speed {cfg.speed}"
        assert 5 <= cfg.data_bits <= 8, f"data_bits {cfg.data_bits}"
        assert cfg.stop_bits in (1, 2), f"stop_bits {cfg.stop_bits}"
        assert cfg.parity in tuple(uart.Parity), f"parity {cfg.parity}"
        if uart_expected["baud"] is not None:
            assert cfg.speed == uart_expected["baud"], (
                f"UART speed {cfg.speed} != board baud {uart_expected['baud']}"
            )


def _loopback(transport, loop, payload: bytes, *, timeout_ms: int = 3000) -> bytes:
    """Round-trip *payload* over the loopback via the transport-appropriate path.

    On a true hardware TX<->RX short (``loop.binary_safe``, opt-in via
    ``--uart-loopback-raw``) there is no console line discipline, so use a plain
    byte-exact write + read_rx_until. Otherwise the far end is a getty console
    and only the console-safe soft loopback (Ctrl-U bracketed, printable-only)
    is safe. Returns the echoed bytes for the caller to compare against payload.
    """
    if loop.binary_safe:
        transport.drain(timeout_ms=100)
        uart.write(transport, loop.ch_id, payload)
        return uart.read_rx_until(transport, loop.ch_id, len(payload), timeout_ms=timeout_ms).data
    return softloop.soft_loopback(transport, loop.ch_id, payload, timeout_ms=timeout_ms)


class TestUartLoopback:
    @pytest.mark.parametrize(
        "name,payload",
        [
            ("ascii", b"The quick brown fox 0123456789"),
            ("printable_walk", softloop.printable(48)),
            ("printable_walk2", softloop.printable(40, seed=17)),
        ],
    )
    def test_loopback_patterns(self, wire_transport, uart_loopback, name, payload):
        """UART-002 (partial): printable payloads round-trip byte-for-byte.

        Uses a byte-exact write/read on a true hardware short, or a safe soft
        loopback (Ctrl-U bracketed, never submits) through the serial-console
        peer -- see :func:`_loopback`.
        """
        echoed = _loopback(wire_transport, uart_loopback, payload)
        assert echoed == payload, f"{name}: sent {payload!r} got {echoed!r}"

    def test_loopback_full_frame(self, wire_transport, uart_loopback):
        """UART-002 (partial): a maximum single-frame printable payload round-trips."""
        max_tx = wire_transport.bulk_tx_size - proto.HEADER_SIZE
        payload = softloop.printable(max_tx, seed=5)
        echoed = _loopback(wire_transport, uart_loopback, payload, timeout_ms=4000)
        assert echoed == payload, (
            f"full-frame loopback: {len(echoed)}/{len(payload)} bytes match={echoed == payload}"
        )

    def test_binary_loopback(self, wire_transport, uart_loopback):
        """UART-002 (FULL): every byte value 0x00..0xff round-trips intact.

        Requires a real hardware TX<->RX short (``--uart-loopback-raw``); skips
        on the soft console peer, which cannot carry CR/LF/control bytes.
        """
        if not uart_loopback.binary_safe:
            pytest.skip("binary loopback needs a hardware short (--uart-loopback-raw)")
        cid = uart_loopback.ch_id
        payload = bytes(range(256)) * 2
        wire_transport.drain(timeout_ms=100)
        uart.write(wire_transport, cid, payload)
        echoed = uart.read_rx_until(wire_transport, cid, len(payload), timeout_ms=4000)
        assert echoed.data == payload, (
            f"binary loopback: {len(echoed.data)}/{len(payload)} bytes, "
            f"match={echoed.data == payload}"
        )


class TestUartRxPath:
    def test_rx_burst_exceeds_tx(self, wire_transport, uart_loopback):
        """UART-002 (RX path): a single 1-byte stimulus yields a larger RX burst.

        Buffers N printable chars on the console line, then sends *one* Ctrl-U
        byte; the canonical kill-line echoes a BS/SP/BS erase run (~3 bytes per
        buffered char). That RX burst is many times the size of the one byte that
        triggered it, so it exercises the RX unsolicited-frame + ack path with a
        volume decoupled from (and larger than) what we transmitted -- safely and
        without an autonomous console source. Larger sustained, non-TX-gated RX
        (UART-011 overrun) needs a bench traffic generator (see coverage doc).
        """
        if uart_loopback.binary_safe:
            pytest.skip(
                "Ctrl-U erase-burst RX test is console line-discipline specific; "
                "N/A on a raw hardware short (--uart-loopback-raw)"
            )
        cid = uart_loopback.ch_id
        n = 64
        softloop.clear_line(wire_transport, cid)
        # Fill the canonical buffer; drain the echo of the typed chars.
        typed = softloop.printable(n)
        status, _ = uart.request_write(wire_transport, cid, typed)
        assert status == proto.Status.SUCCESS
        echoed = softloop.flush_rx(wire_transport, cid)
        assert len(echoed) >= n, f"typed echo {len(echoed)} < {n}"

        # One Ctrl-U byte -> a multi-byte erase burst for the buffered line.
        status, _ = uart.request_write(wire_transport, cid, bytes([softloop.VKILL]))
        assert status == proto.Status.SUCCESS
        burst = softloop.flush_rx(wire_transport, cid, quiet_ms=300, max_ms=3000)
        # The erase run is strictly larger than the single stimulus byte, and is
        # composed only of backspace/space (no CR/LF injected by us).
        assert len(burst) > 1, f"Ctrl-U produced no RX burst ({len(burst)} B)"
        assert set(burst) <= {0x08, 0x20}, (
            f"unexpected bytes in erase burst: {bytes(sorted(set(burst)))!r}"
        )


class TestUartBounds:
    def test_write_length_bounds(self, wire_transport, uart_channel):
        """UART-006 / RAS-002: max TX ok, zero ok, max+1 -> TOO_LARGE, recovers.

        Asserts on TX status only, so it does not depend on the far-end peer. All
        payloads are printable/space and never contain CR/LF, so even against the
        live console nothing is ever submitted to the login. A max+1 frame is 513
        bytes, so the host splits it across two USB packets and the trailing runt
        is re-parsed by the device (finding F1); the runt's stray frame is drained
        before recovery is checked.
        """
        cid = uart_channel.ch_id
        max_tx = wire_transport.bulk_tx_size - proto.HEADER_SIZE

        # Max legal single-frame write succeeds; drain its echo.
        softloop.flush_rx(wire_transport, cid)
        status, _ = uart.request_write(wire_transport, cid, softloop.printable(max_tx))
        assert status == proto.Status.SUCCESS, f"max TX {max_tx} -> {proto.Status(status).name}"
        softloop.clear_line(wire_transport, cid)

        # Zero-length write is a valid no-op in a clean state.
        status, _ = uart.request_write(wire_transport, cid, b"")
        assert status == proto.Status.SUCCESS

        # One byte over the packet limit is rejected as TOO_LARGE (spaces only).
        status, _ = uart.request_write(wire_transport, cid, b"\x20" * (max_tx + 1))
        assert status == proto.Status.TOO_LARGE, (
            f"TX {max_tx + 1} -> {proto.Status(status).name} (expected TOO_LARGE)"
        )
        # The oversized frame's trailing USB-packet runt leaves a stray frame
        # (finding F1); clear it, then prove the channel recovered.
        wire_transport.drain(timeout_ms=100)
        softloop.clear_line(wire_transport, cid)
        status, _ = uart.request_write(wire_transport, cid, softloop.printable(8))
        assert status == proto.Status.SUCCESS, (
            f"post-TOO_LARGE recovery TX -> {proto.Status(status).name}"
        )
        softloop.clear_line(wire_transport, cid)


class TestUartBreak:
    def test_gen_break_supported(self, wire_transport, uart_channel):
        """UART-010: GEN_BREAK is expected to be SUPPORTED.

        SADD UART-010 requires host->device break generation with deterministic
        reporting. A target that does not implement GEN_BREAK returns NOT_SUPP
        (finding F11). The
        spec-correct assertion (SUCCESS) is kept, so this flips to a hard pass
        once GEN_BREAK lands; today's firmware xfails citing F11 after confirming
        the channel is still usable.
        """
        cid = uart_channel.ch_id
        softloop.flush_rx(wire_transport, cid)
        status, _ = uart.gen_break(wire_transport, cid)
        if status == proto.Status.NOT_SUPP:
            usable, _ = uart.request_write(wire_transport, cid, softloop.printable(8))
            assert usable == proto.Status.SUCCESS, "channel unusable after NOT_SUPP"
            softloop.clear_line(wire_transport, cid)
            _deviations.xfail(
                "finding F11: GEN_BREAK returns NOT_SUPP; SADD UART-010 requires "
                "break generation (hub limitation to be fixed)"
            )
        assert status == proto.Status.SUCCESS, (
            f"GEN_BREAK -> {proto.Status(status).name} (expected SUCCESS)"
        )
        # Channel remains usable for ordinary TX (printable, no submit).
        status, _ = uart.request_write(wire_transport, cid, softloop.printable(8))
        assert status == proto.Status.SUCCESS
        softloop.clear_line(wire_transport, cid)


class TestUartConfig:
    """UART ch0 config-write validation (UART-004/007).

    The UART channel is wired to a live serial console, so both tests snapshot
    the whole config body and restore it via :func:`ch0.config_restored` before
    returning -- if the hub applies an invalid config (finding F12) the original
    framing is put straight back and the channel is re-checked for usability.
    The UART config body is ``__le32 speed; u8 data_bits; u8 stop_bits;
    u8 parity_flow`` (byte 4 = data_bits, byte 5 = stop_bits).
    """

    def test_invalid_data_bits_rejected(self, wire_transport, uart_channel):
        """UART-004: 5-bit data mode must be rejected, prior settings preserved.

        SADD UART-004 requires WRITE_CONFIG to reject unsupported data-bit widths
        (5/6) with a deterministic error and to leave the previous UART settings
        active. The invalid value is written as a *full-body* config write (a
        partial/offset write is ACKed but does not latch on UART, finding F12), so
        this genuinely exercises value validation: if the hub accepts the 5-bit
        value -- with SUCCESS and the field mutating to 5 -- it did not validate
        (finding F12) and the spec-correct assertion xfails.
        """
        cid = uart_channel.ch_id
        softloop.flush_rx(wire_transport, cid)
        with ch0.config_restored(wire_transport, cid) as snap:
            if len(snap.config) < uart.CONFIG_SIZE:
                pytest.skip("UART channel exposes no writable config body")
            orig = bytes(snap.config)
            # Full-body write with data_bits (offset 4) = 5 (unsupported).
            bad = bytearray(orig)
            bad[4] = 5
            status, _ = ch0.request_write_body(wire_transport, cid, bytes(bad), offset=0)
            after = ch0.read_all_config(wire_transport, cid).config
            if status == proto.Status.SUCCESS or after != orig:
                _deviations.xfail(
                    "finding F12: 5-bit UART data mode accepted / config mutated "
                    f"(status={proto.Status(status).name}, data_bits->{after[4]}); "
                    "SADD UART-004 requires rejection with prior settings preserved"
                )
            assert status in (proto.Status.NOT_SUPP, proto.Status.ERROR)
            assert after == orig, "UART settings mutated by a rejected write"
        # Channel still transmits after restore (printable, never submitted).
        softloop.clear_line(wire_transport, cid)
        status, _ = uart.request_write(wire_transport, cid, softloop.printable(8))
        assert status == proto.Status.SUCCESS
        softloop.clear_line(wire_transport, cid)

    def test_supported_baud_rates_program(self, wire_transport, uart_channel):
        """UART-003: every SADD-supported baud rate programs and reads back.

        The UART line rate is the ``Speed`` field (``__le32`` at offset 0) of the
        channel config (SADD 4.5.1). Sweeps the supported ladder, writing each
        rate into the config via a *full-body* WRITE_CONFIG and reading it back to
        confirm it took effect at the config layer (electrical line-timing at the
        pin is a bench/driver-termios concern). Runs under
        :func:`ch0.config_restored`, which puts the device in VOLATILE (To-RAM)
        mode -- so the writes apply but a power cycle reverts them, and the
        original rate is restored on exit.

        NB: a *full-body* write is required. A partial/offset write of only the
        4-byte speed field is answered LSTP_SUCCESS but does not latch on this hub
        (finding F12); the restore path and this sweep both write the whole body.
        Value validation is absent (an out-of-ladder rate is also accepted) -- see
        ``TestUartConfig`` -- but every supported rate programs cleanly.
        """
        cid = uart_channel.ch_id
        softloop.flush_rx(wire_transport, cid)
        with ch0.config_restored(wire_transport, cid) as snap:
            body = bytes(snap.config)
            if len(body) < uart.CONFIG_SIZE:
                pytest.skip("UART channel exposes no writable config body")
            failed: list[tuple[int, str, int]] = []
            for baud in _SADD_BAUDS:
                patched = struct.pack("<I", baud) + body[4:]
                status, _ = ch0.request_write_body(wire_transport, cid, patched, offset=0)
                got = uart.read_config(wire_transport, cid).speed
                if status != proto.Status.SUCCESS or got != baud:
                    failed.append((baud, proto.Status(status).name, got))
            assert not failed, f"supported baud rates did not program/read back: {failed}"
        softloop.clear_line(wire_transport, cid)

    def test_invalid_config_no_mutation(self, wire_transport, uart_channel):
        """UART-007: an invalid stop-bits value is rejected with no persistent mutation.

        SADD UART-007 requires invalid config values to fail with LSTP_ERROR and
        leave no persistent config change. This programs an out-of-range
        ``stop_bits`` (5; valid are 1/2) via a *full-body* config write (a
        partial/offset write is ACKed but does not latch on UART, finding F12) and
        asserts rejection + unchanged read-back. If the hub accepts/mutates it did
        not validate (finding F12) and the spec-correct assertion xfails.
        """
        cid = uart_channel.ch_id
        softloop.flush_rx(wire_transport, cid)
        with ch0.config_restored(wire_transport, cid) as snap:
            if len(snap.config) < uart.CONFIG_SIZE:
                pytest.skip("UART channel exposes no writable config body")
            orig = bytes(snap.config)
            # Full-body write with stop_bits (offset 5) = 5 (invalid).
            bad = bytearray(orig)
            bad[5] = 5
            status, _ = ch0.request_write_body(wire_transport, cid, bytes(bad), offset=0)
            after = ch0.read_all_config(wire_transport, cid).config
            if status == proto.Status.SUCCESS or after != orig:
                _deviations.xfail(
                    "finding F12: invalid UART stop_bits accepted / config mutated "
                    f"(status={proto.Status(status).name}, stop_bits->{after[5]}); "
                    "SADD UART-007 requires LSTP_ERROR and no persistent mutation"
                )
            assert status in (proto.Status.NOT_SUPP, proto.Status.ERROR)
            assert after == orig
        softloop.clear_line(wire_transport, cid)

    @pytest.mark.parametrize(
        "mode",
        [uart.Flow.XONXOFF, uart.Flow.RTSCTS, uart.Flow.DTRDSR],
        ids=["xonxoff", "rtscts", "dtrdsr"],
    )
    def test_flow_control_policy(self, wire_transport, uart_channel, mode):
        """UART-005: unsupported flow-control modes must be rejected or ignored.

        SADD UART-005 keeps the UART in no-flow operation and requires any attempt
        to select XON/XOFF, RTS/CTS or DSR/DTR to be either *rejected*
        (LSTP_ERROR/NOT_SUPP, prior settings preserved) or *ignored* (accepted but
        the effective flow mode stays NONE) -- the hub has no hardware flow lines,
        so it must not advertise a mode it cannot perform. Flow is the high nibble
        of the ``parity_flow`` byte (offset 6) of the ch0 UART config; this writes
        it as a *full-body* config write (a partial/offset write is ACKed but does
        not latch on UART, finding F12) and inspects the status + read-back.

        The electrical handshake itself (does RTS/CTS or XON/XOFF actually gate the
        byte stream) needs modem-control lines and an analyzer/peer -- this rig's
        UART is a getty console, not a modem-line loopback -- so that half stays
        bench/driver-termios scope; the wire path verifies the firmware's
        flow-mode *policy* only.

        Observed: the hub ACCEPTs the write with LSTP_SUCCESS and the flow nibble
        mutates to the requested mode (read-back != NONE) -- it validates neither
        ``data_bits`` (UART-004) nor ``flow`` even though it validates
        ``stop_bits`` (UART-007). That is neither rejection nor ignore, so the
        spec-correct assertion xfails on finding F12. Note the mutation is also
        one-way in-band: once flow is non-zero, writing the nibble back to 0 is
        ACKed but does not latch (a flow write of 0 reads as "no change"), so
        ``config_restored`` cannot clear it and warns -- only the VOLATILE
        power-cycle revert restores NONE. The channel still transmits meanwhile
        (there are no hardware flow lines to gate it), which is asserted below.
        """
        cid = uart_channel.ch_id
        softloop.flush_rx(wire_transport, cid)
        with ch0.config_restored(wire_transport, cid) as snap:
            if len(snap.config) < uart.CONFIG_SIZE:
                pytest.skip("UART channel exposes no writable config body")
            orig = bytes(snap.config)
            baseline = uart.read_config(wire_transport, cid).flow
            # Full-body write with the flow nibble (parity_flow[7:4], offset 6) set
            # to an unsupported mode; keep the parity nibble untouched.
            bad = bytearray(orig)
            bad[6] = (bad[6] & 0x0F) | (int(mode) << 4)
            status, _ = ch0.request_write_body(wire_transport, cid, bytes(bad), offset=0)
            after = uart.read_config(wire_transport, cid)
            accepted = status == proto.Status.SUCCESS
            ignored = after.flow == baseline
            if accepted and not ignored:
                _deviations.xfail(
                    "finding F12: unsupported UART flow mode "
                    f"{uart.Flow(mode).name} accepted / config mutated "
                    f"(status=SUCCESS, flow->{after.flow}); SADD UART-005 requires "
                    "unsupported flow modes to be rejected or ignored (flow stays "
                    "NONE), not latched"
                )
            # Passing shape: either the device rejected the write (and left the
            # config unchanged) or it accepted but ignored the field (flow==NONE).
            if not accepted:
                assert after.flow == baseline, "flow mode changed despite a rejected write"
            assert after.flow == baseline, (
                f"flow mode latched to {after.flow} (expected it to stay {baseline})"
            )
        # Channel still transmits after restore (printable, never submitted).
        softloop.clear_line(wire_transport, cid)
        status, _ = uart.request_write(wire_transport, cid, softloop.printable(8))
        assert status == proto.Status.SUCCESS
        softloop.clear_line(wire_transport, cid)


class TestUartSoak:
    @pytest.mark.slow
    def test_loopback_soak(self, wire_transport, uart_loopback, stress_iters, soak_seconds):
        """UART-009 (partial): repeated printable loopback stays byte-for-byte.

        A compact stand-in for the 1-hour bidirectional soak: a rotating printable
        payload, each iteration verified through the safe soft loopback. Two
        sizings -- by default ``min(stress_iters, 100)`` iterations; when
        ``--soak-seconds`` is set the loop instead runs for that wall-clock
        duration (e.g. ``--soak-seconds 720`` for 20% of the SADD 1-hour mandate).
        The per-baud sweep, binary payloads and memory/queue-leak checks stay in
        the driver soak suite -- this rig's UART is a single-baud getty console.
        """
        cid = uart_loopback.ch_id
        deadline = time.monotonic() + soak_seconds if soak_seconds else None
        iters = min(stress_iters, 100)
        i = 0
        while (time.monotonic() < deadline) if deadline is not None else (i < iters):
            payload = softloop.printable(16, seed=i)
            echoed = _loopback(wire_transport, uart_loopback, payload, timeout_ms=2000)
            assert echoed == payload, f"iter {i}: {echoed!r} != {payload!r}"
            i += 1
        if not uart_loopback.binary_safe:
            softloop.clear_line(wire_transport, cid)
