# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Tier 3B -- I2C functional scenarios over the wire (libusb, driver detached).
#
# Drives the LSTP I2C command set directly against the populated EVK bus
# (EEPROMs / temp sensors / GPIO expanders) with no kernel i2c adapter:
#   - valid vs absent target ACK/NACK + recovery       (I2C-002 / I2C-017)
#   - EEPROM write/read byte-for-byte integrity         (I2C-005 / I2C-007)
#   - deterministic repeated reads                      (I2C-006)
#   - combined WRITE_READ (repeated-START) data path    (I2C-010)
#   - transfer-length bounds -> TOO_LARGE, no desync    (I2C-011 / RAS-002)
#   - SMBus block read / PEC / malformed-block          (I2C-014 / I2C-008 /
#       compliance -- gated on a true SMBus device        RAS-017; BLOCKED)
#   - bus recovery leaves the channel usable            (I2C-009, partial)
#
# Target addresses come from the board YAML ``i2c`` section (``i2c_targets``
# fixture), so nothing here hard-codes a bus population. EEPROM mutations are
# confined to the last page and always restored in teardown.

from __future__ import annotations

import statistics
import time

import pytest

import _deviations
import lstp_proto as proto
from _device_results import DeviceRunner, skip_unless_passed
from ops import ch0, i2c

pytestmark = pytest.mark.transport("libusb")

# Pages spanned by the multi-page range sweep (I2C-007 "across a page range").
_EEPROM_SWEEP_PAGES = 3
# Settle time for an EEPROM self-timed write cycle.
_EEPROM_WRITE_S = 0.01
# I2C-006 repeated-read cycle counts: SADD specifies 500 per speed. The default
# ('smoke') profile runs a short pass; the 'soak' profile (marked slow) runs the
# full SADD count against every supported speed.
_I2C006_SOAK_CYCLES = 500
_I2C006_SMOKE_CYCLES = 20
_SUITE = "wire_i2c"


def _addr_key(bus_name: str | None, addr: int) -> str:
    """DeviceRunner key for one I2C address on the active bus."""
    label = bus_name or "i2c"
    return f"{label}@0x{addr:02x}"


def _max_read_len(transport) -> int:
    """Largest READ ``rd_len`` whose response body still fits one RX packet."""
    return transport.bulk_rx_size - proto.HEADER_SIZE


def _max_write_data(transport) -> int:
    """Largest WRITE ``data`` (addr byte + payload) fitting one TX packet."""
    return transport.bulk_tx_size - proto.HEADER_SIZE - 1


def _scratch_offset(size: int, page: int) -> int:
    """Last page of the EEPROM -- a byte region safe to write and restore."""
    return max(0, size - page)


class TestI2cTargets:
    def test_channel_enumerates(
        self, wire_discovery, i2c_channel, board_cfg, i2c_targets, i2c_bus_key, request
    ):
        """I2C-001 (wire): the I2C channel enumerates as the board's bus label.

        Beyond a non-empty name, when the board YAML declares an I2C bus label
        (``i2c.devices`` key, mirrored in ``init.i2c``) the enumerated
        ``<intf>_<ch>`` name must equal it -- so the adapter maps to the
        configured bus, not just "some I2C channel".
        """
        runner = DeviceRunner(board_cfg, _SUITE, "channel_enumerates", request=request)

        def _one() -> None:
            assert i2c_channel.ch_type == proto.ChannelType.I2C
            assert i2c_channel.name, "I2C channel reports an empty name"
            expected = i2c_targets.get("bus_name")
            if expected:
                got = f"{wire_discovery.intf_name}_{i2c_channel.name}"
                assert got == expected, (
                    f"I2C channel enumerates as {got!r}; board bus label {expected!r}"
                )

        runner.run(i2c_bus_key, _one)
        runner.finish()

    @pytest.mark.usefixtures("i2c_data_path")
    def test_present_target_acks(
        self, wire_transport, i2c_channel, i2c_targets, board_cfg, i2c_bus_key
    ):
        """I2C-002: a populated address ACKs a 1-byte read (SUCCESS + data)."""
        skip_unless_passed(board_cfg, _SUITE, i2c_bus_key, "channel_enumerates")
        addr = i2c_targets["present"]
        wire_transport.drain()
        status, data = i2c.request_read(wire_transport, i2c_channel.ch_id, addr, 1)
        assert status == proto.Status.SUCCESS, (
            f"present 0x{addr:02x} -> {proto.Status(status).name}"
        )
        assert len(data) == 1

    @pytest.mark.usefixtures("i2c_data_path")
    def test_all_declared_targets_present(
        self, wire_transport, i2c_channel, i2c_targets, board_cfg, i2c_bus_key, request
    ):
        """I2C-002: every board-declared address is present; an absent one errors.

        Presence is probed with a zero-length (address-only) write, whose address
        phase ACKs iff a device answers -- device-type-agnostic, so it works for
        EEPROMs, temp sensors, and GPIO expanders alike (a bare *read* would NACK
        on expanders). Asserts every YAML ``i2c.devices`` address ACKs and a
        synthetic absent address fails the address phase, so the full configured
        population is verified rather than a single representative target. An
        absent target *should* answer LSTP_NACK; this hub returns LSTP_TIMEOUT
        for a missing device (finding F13), so both are accepted as "not present"
        -- the NACK-vs-TIMEOUT semantics are pinned separately in I2C-017.
        """
        cid = i2c_channel.ch_id
        runner = DeviceRunner(
            board_cfg,
            _SUITE,
            "declared_targets_present",
            requires=[(_SUITE, "channel_enumerates", lambda _k: i2c_bus_key)],
            request=request,
        )
        for addr in i2c_targets["all"]:

            def _one(a=addr) -> None:
                wire_transport.drain()
                status, _ = i2c.request_write(wire_transport, cid, a, b"")
                assert status == proto.Status.SUCCESS, (
                    f"declared target -> {proto.Status(status).name}"
                )

            runner.run(_addr_key(i2c_bus_key, addr), _one)

        # Synthetic absent address: probed after the declared population.
        def _absent() -> None:
            wire_transport.drain()
            status, _ = i2c.request_write(wire_transport, cid, i2c_targets["absent"], b"")
            assert status in (proto.Status.NACK, proto.Status.TIMEOUT), (
                f"absent 0x{i2c_targets['absent']:02x} -> {proto.Status(status).name} "
                "(expected NACK, or TIMEOUT per finding F13)"
            )

        runner.run(f"{i2c_bus_key}@absent", _absent)
        runner.finish()

    @pytest.mark.slow
    @pytest.mark.usefixtures("i2c_data_path")
    def test_full_bus_scan_matches_declared(
        self, wire_transport, i2c_channel, i2c_targets, board_cfg, i2c_bus_key, request
    ):
        """I2C-002 (nightly): a full 7-bit bus scan matches the declared population.

        Sweeps the whole 7-bit address range (0x08-0x77) with zero-length
        (address-only) writes, whose address phase ACKs iff a device answers --
        device-type-agnostic, so EEPROMs, temp sensors, and GPIO expanders are
        all detected. Every board-declared address must ACK; and when the bus
        sets ``i2c.fail_on_unexpected`` no *undeclared* address may answer, so
        the scan verifies the exact expected bus population rather than merely
        that declared targets are reachable. An absent address should NACK; this
        hub answers LSTP_TIMEOUT for a missing device (finding F13), so any
        non-SUCCESS status counts as "absent". Marked slow (``nightly``): each
        absent address costs a full bus timeout.
        """
        cid = i2c_channel.ch_id
        declared = set(i2c_targets["all"])
        runner = DeviceRunner(
            board_cfg,
            _SUITE,
            "full_bus_scan",
            requires_all=[(_SUITE, "declared_targets_present")],
            request=request,
        )

        ack: set[int] | None = None

        def ensure_scan() -> set[int]:
            nonlocal ack
            if ack is not None:
                return ack
            found: set[int] = set()
            for addr in range(0x08, 0x78):
                wire_transport.drain()
                status, _ = i2c.request_write(wire_transport, cid, addr, b"")
                if status == proto.Status.SUCCESS:
                    found.add(addr)
            ack = found
            return ack

        for addr in sorted(declared):

            def _one(a=addr) -> None:
                assert a in ensure_scan(), "declared I2C target absent from bus scan"

            runner.run(_addr_key(i2c_bus_key, addr), _one)

        def _unexpected() -> None:
            found = ensure_scan()
            unexpected = sorted(found - declared)
            i2c_cfg = (board_cfg or {}).get("i2c") or {}
            strict = any((i2c_cfg.get("fail_on_unexpected") or {}).values())
            if strict:
                assert not unexpected, (
                    "undeclared I2C devices ACKed the bus scan: "
                    f"{[hex(a) for a in unexpected]} (board sets fail_on_unexpected)"
                )

        runner.run(f"{i2c_bus_key}@unexpected", _unexpected)

        def _usable() -> None:
            ensure_scan()
            wire_transport.drain()
            ok, data = i2c.request_read(wire_transport, cid, i2c_targets["present"], 1)
            assert ok == proto.Status.SUCCESS and len(data) == 1, (
                "I2C channel not usable after a full bus scan"
            )

        runner.run(f"{i2c_bus_key}@post_scan", _usable)
        runner.finish()

    @pytest.mark.usefixtures("i2c_data_path")
    def test_absent_target_nacks_and_recovers(
        self, wire_transport, i2c_channel, i2c_targets, board_cfg, i2c_bus_key
    ):
        """I2C-017: an unpopulated address fails the transfer, then channel recovers.

        SADD I2C-017 requires an unpopulated address to answer LSTP_NACK (the
        address phase is not ACKed) for both a read and a write, and the channel
        to recover on the next live transfer. This hub instead answers
        LSTP_TIMEOUT for a missing device (finding F13). The functional core --
        the failed transfer is a defined error *and* the bus recovers -- is
        asserted unconditionally; the spec-correct NACK is then xfail-pinned when
        the hub returns TIMEOUT, so this reads as a documented deviation rather
        than a silent pass.
        """
        skip_unless_passed(board_cfg, _SUITE, i2c_bus_key, "channel_enumerates")
        cid = i2c_channel.ch_id
        absent_err = (proto.Status.NACK, proto.Status.TIMEOUT)
        wire_transport.drain()
        rstatus, _ = i2c.request_read(wire_transport, cid, i2c_targets["absent"], 1)
        assert rstatus in absent_err, (
            f"absent read -> {proto.Status(rstatus).name} (expected NACK/TIMEOUT)"
        )
        wire_transport.drain()
        wstatus, _ = i2c.request_write(wire_transport, cid, i2c_targets["absent"], b"\x00")
        assert wstatus in absent_err, (
            f"absent write -> {proto.Status(wstatus).name} (expected NACK/TIMEOUT)"
        )
        skip_unless_passed(
            board_cfg,
            _SUITE,
            _addr_key(i2c_bus_key, i2c_targets["present"]),
            "declared_targets_present",
        )
        wire_transport.drain()
        ok, data = i2c.request_read(wire_transport, cid, i2c_targets["present"], 1)
        assert ok == proto.Status.SUCCESS and len(data) == 1, (
            "channel did not recover after the absent-target error"
        )
        if proto.Status.TIMEOUT in (rstatus, wstatus):
            _deviations.xfail(
                "finding F13: absent I2C target answers LSTP_TIMEOUT; SADD I2C-017 "
                "requires LSTP_NACK on the unacknowledged address phase"
            )


@pytest.mark.usefixtures("i2c_data_path")
class TestI2cIntegrity:
    def _eeprom(self, i2c_targets):
        if i2c_targets["eeprom"] is None:
            pytest.skip("board YAML declares no I2C EEPROM")
        return (i2c_targets["eeprom"], i2c_targets["eeprom_size"], i2c_targets["eeprom_page"])

    def test_eeprom_write_read_integrity(
        self, wire_transport, i2c_channel, i2c_targets, board_cfg, i2c_bus_key
    ):
        """I2C-005: EEPROM page write is read back byte-for-byte.

        Writes incrementing and walking-bit patterns to the last page via the
        random-address WRITE path, reads them back with a combined WRITE_READ,
        and restores the original page in teardown. The write-page granularity
        is taken from the board YAML EEPROM chip type (so it never wraps).
        """
        addr, size, page = self._eeprom(i2c_targets)
        skip_unless_passed(
            board_cfg, _SUITE, _addr_key(i2c_bus_key, addr), "declared_targets_present"
        )
        cid = i2c_channel.ch_id
        off = _scratch_offset(size, page)

        wire_transport.drain()
        _, original = i2c.request_write_read(wire_transport, cid, addr, bytes([off]), page)
        assert len(original) == page

        patterns = [
            bytes(range(page)),  # incrementing
            bytes((1 << i) & 0xFF for i in range(page)),  # walking bit
        ]
        try:
            for pattern in patterns:
                wire_transport.drain()
                i2c.write(wire_transport, cid, addr, bytes([off]) + pattern)
                time.sleep(_EEPROM_WRITE_S)
                wire_transport.drain()
                back = i2c.write_read(wire_transport, cid, addr, bytes([off]), page)
                assert back == pattern, (
                    f"EEPROM off=0x{off:02x}: wrote {pattern.hex()} read {back.hex()}"
                )
        finally:
            wire_transport.drain()
            i2c.request_write(wire_transport, cid, addr, bytes([off]) + original)
            time.sleep(_EEPROM_WRITE_S)

    def test_eeprom_multipage_range_integrity(self, wire_transport, i2c_channel, i2c_targets):
        """I2C-007: write/read integrity across a multi-page EEPROM range.

        Exercises the SADD "across a page range" case the single-page test does
        not: a region spanning several EEPROM pages is programmed page-by-page
        (a single WRITE wraps within a page, so each page is written on its own
        aligned boundary with a distinct byte at every offset), then read back in
        one combined WRITE_READ that crosses the page boundaries and compared
        byte-for-byte. The original contents are captured up front and restored
        page-by-page in teardown.
        """
        addr, size, page = self._eeprom(i2c_targets)
        cid = i2c_channel.ch_id
        pages = max(2, min(_EEPROM_SWEEP_PAGES, size // page))
        region = pages * page
        base = (size - region) - ((size - region) % page)
        if region < 2 * page or base < 0:
            pytest.skip("EEPROM too small for a multi-page range sweep")

        wire_transport.drain()
        _, original = i2c.request_write_read(wire_transport, cid, addr, bytes([base]), region)
        assert len(original) == region, f"range read returned {len(original)} B, expected {region}"

        # Distinct byte at every offset (XOR keeps it different from typical
        # existing content) so a cross-page mis-order or wrap is caught.
        pattern = bytes(((base + i) ^ 0xA5) & 0xFF for i in range(region))
        try:
            for p in range(pages):
                poff = base + p * page
                chunk = pattern[p * page : (p + 1) * page]
                wire_transport.drain()
                i2c.write(wire_transport, cid, addr, bytes([poff]) + chunk)
                time.sleep(_EEPROM_WRITE_S)
            wire_transport.drain()
            back = i2c.write_read(wire_transport, cid, addr, bytes([base]), region)
            assert back == pattern, (
                f"multi-page range base=0x{base:02x} ({pages}p): wrote "
                f"{pattern.hex()} read {back.hex()}"
            )
        finally:
            for p in range(pages):
                poff = base + p * page
                chunk = original[p * page : (p + 1) * page]
                wire_transport.drain()
                i2c.request_write(wire_transport, cid, addr, bytes([poff]) + chunk)
                time.sleep(_EEPROM_WRITE_S)

    @pytest.mark.parametrize("profile", ["smoke", pytest.param("soak", marks=pytest.mark.slow)])
    def test_read_repeatable(self, wire_transport, i2c_channel, i2c_targets, profile):
        """I2C-006: repeated reads at every supported speed are identical + timed.

        SADD I2C-006 requires many cycles at each supported speed, with data
        correctness and latency statistics. This programs every I2C speed the
        channel supports (0..3 = 100k/400k/1M/3.4M) via ch0 WRITE_CONFIG, then
        reads a stable region (EEPROM memory, else a live register) a fixed
        number of cycles per speed, asserting every read equals the first and
        recording per-speed latency percentiles. The original speed is restored.

        Two profiles: ``smoke`` (default) runs a short cycle count at the current
        speed only; ``soak`` (marked slow) runs the full SADD 500 cycles at every
        supported speed. Note (finding F12): this hub does not validate/apply
        config writes, so a programmed speed may not change the bus timing --
        the per-speed latencies are captured for the bring-up log regardless.
        """
        cid = i2c_channel.ch_id
        use_eeprom = i2c_targets["eeprom"] is not None
        addr = i2c_targets["eeprom"] if use_eeprom else i2c_targets["present"]
        rd_len = 16 if use_eeprom else 2

        def _read() -> bytes:
            wire_transport.drain()
            if use_eeprom:
                return i2c.write_read(wire_transport, cid, addr, b"\x00", rd_len)
            return i2c.read(wire_transport, cid, addr, rd_len)

        def _cycle(cycles: int, label: str) -> None:
            first = _read()
            lat: list[float] = []
            for _ in range(cycles - 1):
                start = time.monotonic()
                got = _read()
                lat.append((time.monotonic() - start) * 1000)
                assert got == first, f"{label}: read not stable ({got.hex()} != {first.hex()})"
            if lat:
                lat.sort()
                idx = min(len(lat) - 1, max(0, round(0.99 * len(lat)) - 1))
                print(
                    f"I2C-006 {label}: n={cycles} mean={statistics.fmean(lat):.2f} "
                    f"p50={lat[len(lat) // 2]:.2f} p99={lat[idx]:.2f} ms"
                )

        if profile == "smoke":
            _cycle(_I2C006_SMOKE_CYCLES, "current-speed")
            return

        # Soak: sweep every supported speed with the full SADD cycle count.
        with ch0.config_restored(wire_transport, cid) as snap:
            if not snap.config:
                pytest.skip("I2C channel exposes no writable config body")
            for speed in i2c.I2cSpeed:
                body = bytes([int(speed)]) + bytes(snap.config[1:])
                status, _ = ch0.request_write_body(wire_transport, cid, body)
                if status != proto.Status.SUCCESS:
                    continue  # unsupported speed on this channel; skip it
                _cycle(_I2C006_SOAK_CYCLES, f"speed={speed.name}")

    def test_combined_write_read(self, wire_transport, i2c_channel, i2c_targets):
        """I2C-010: WRITE_READ (repeated-START) returns the addressed data.

        For an EEPROM, a byte written at a scratch offset is read back through
        the combined path (proving the write phase set the address pointer and
        the read phase returned that exact location). The scratch byte is
        restored afterwards.
        """
        cid = i2c_channel.ch_id
        if i2c_targets["eeprom"] is None:
            # No memory to plant a known value: fall back to proving the
            # combined path is well-formed and deterministic against a live reg.
            addr = i2c_targets["present"]
            wire_transport.drain()
            a = i2c.write_read(wire_transport, cid, addr, b"\x00", 2)
            wire_transport.drain()
            b = i2c.write_read(wire_transport, cid, addr, b"\x00", 2)
            assert len(a) == 2 and a == b
            return

        addr, size, page = self._eeprom(i2c_targets)
        off = _scratch_offset(size, page)
        wire_transport.drain()
        _, original = i2c.request_write_read(wire_transport, cid, addr, bytes([off]), 1)
        sentinel = bytes([original[0] ^ 0x5A])
        try:
            wire_transport.drain()
            i2c.write(wire_transport, cid, addr, bytes([off]) + sentinel)
            time.sleep(_EEPROM_WRITE_S)
            wire_transport.drain()
            got = i2c.write_read(wire_transport, cid, addr, bytes([off]), 1)
            assert got == sentinel, (
                f"combined WRITE_READ off=0x{off:02x}: wrote {sentinel.hex()} read {got.hex()}"
            )
        finally:
            wire_transport.drain()
            i2c.request_write(wire_transport, cid, addr, bytes([off]) + original)
            time.sleep(_EEPROM_WRITE_S)


@pytest.mark.usefixtures("i2c_data_path")
class TestI2cBounds:
    def test_read_length_bounds(self, wire_transport, i2c_channel, i2c_targets):
        """I2C-011 / RAS-002: oversized reads -> TOO_LARGE, no desync."""
        cid = i2c_channel.ch_id
        addr = i2c_targets["present"]
        max_rd = _max_read_len(wire_transport)

        wire_transport.drain()
        status, data = i2c.request_read(wire_transport, cid, addr, max_rd)
        assert status == proto.Status.SUCCESS and len(data) == max_rd, (
            f"max read {max_rd} -> {proto.Status(status).name}, got {len(data)}"
        )
        for bad in (max_rd + 1, 0xFFFF):
            wire_transport.drain()
            status, data = i2c.request_read(wire_transport, cid, addr, bad)
            assert status == proto.Status.TOO_LARGE and not data, (
                f"read rd_len={bad} -> {proto.Status(status).name}, "
                f"got {len(data)} bytes (expected TOO_LARGE + empty)"
            )
        # Zero-length read is a valid no-op.
        wire_transport.drain()
        status, data = i2c.request_read(wire_transport, cid, addr, 0)
        assert status == proto.Status.SUCCESS and not data
        # No desync: a normal read still works.
        wire_transport.drain()
        status, data = i2c.request_read(wire_transport, cid, addr, 1)
        assert status == proto.Status.SUCCESS and len(data) == 1

    def test_write_length_bounds(self, wire_transport, i2c_channel, i2c_targets):
        """I2C-011 / RAS-002: an oversized write -> TOO_LARGE before any bus IO.

        The oversized frame is aimed at an *absent* address so that, even if a
        future firmware length-checked it late, it could only NACK -- it can
        never mutate a live target. A normal transfer afterwards proves the
        channel did not desynchronize.
        """
        cid = i2c_channel.ch_id
        over = _max_write_data(wire_transport) + 2
        wire_transport.drain()
        status, _ = i2c.request_write(wire_transport, cid, i2c_targets["absent"], b"\x00" * over)
        assert status == proto.Status.TOO_LARGE, (
            f"oversized write ({over} B) -> {proto.Status(status).name}"
        )
        # Zero-length write (address-only quick command) is accepted.
        wire_transport.drain()
        status, _ = i2c.request_write(wire_transport, cid, i2c_targets["present"], b"")
        assert status == proto.Status.SUCCESS
        # No desync.
        wire_transport.drain()
        status, data = i2c.request_read(wire_transport, cid, i2c_targets["present"], 1)
        assert status == proto.Status.SUCCESS and len(data) == 1


@pytest.mark.usefixtures("i2c_data_path")
class TestI2cCapabilities:
    def test_bus_recovery_keeps_channel_usable(self, wire_transport, i2c_channel, i2c_targets):
        """I2C-009 (partial): BUS_RECOVERY succeeds and leaves the channel usable.

        A recovery request should be idempotent: on a healthy/idle bus there is
        nothing to clear, so the hub should still answer LSTP_SUCCESS (clock out
        the recovery pulses + STOP) and a subsequent transfer to a live target
        must succeed. On this hub an idle-bus recovery instead answers LSTP_ERROR
        (finding F16) -- a status the driver's ``recover_bus()`` surfaces as a
        failure -- so the spec-correct assertion xfails and I2C-009 is tracked as
        FAIL until firmware clarifies/fixes it. The channel is confirmed usable
        either way (recovery is non-destructive). SADD does not define the
        idle-bus return explicitly; exercising real recovery clocks after a
        stuck-SDA fault needs a bench stimulus (the remainder of I2C-009).
        """
        cid = i2c_channel.ch_id
        wire_transport.drain()
        status, _ = i2c.request_bus_recovery(wire_transport, cid)
        # Hard invariant regardless of the recovery status byte: the channel must
        # still transfer to a live target afterwards.
        wire_transport.drain()
        ok, data = i2c.request_read(wire_transport, cid, i2c_targets["present"], 1)
        assert ok == proto.Status.SUCCESS and len(data) == 1, (
            "channel not usable after bus recovery"
        )
        if status == proto.Status.ERROR:
            _deviations.xfail(
                "finding F16: I2C BUS_RECOVERY on an idle bus answers LSTP_ERROR "
                "instead of LSTP_SUCCESS; the driver's recover_bus() surfaces this "
                "as a failure. SADD leaves the idle-bus return undefined -- tracked "
                "as FAIL until firmware clarifies or fixes it."
            )
        assert status == proto.Status.SUCCESS, (
            f"bus recovery -> {proto.Status(status).name} (expected SUCCESS)"
        )


@pytest.mark.usefixtures("i2c_data_path")
class TestI2cSmbus:
    """SMBus block-command family: block read (I2C-014), PEC (I2C-008) and
    malformed-block handling (RAS-017).

    Real SMBus compliance -- a leading count byte, the 32-byte block cap, PEC
    transport/validation, and rejection of an over-length / short block -- can
    only be verified against a *true SMBus-block-compliant* target. A plain
    EEPROM is not one: it returns raw memory (no count byte) and cannot be told
    to emit a malformed block. Every test here is gated on the ``smbus_target``
    fixture and is reported BLOCKED (skipped) until a compliant device is
    declared under the board YAML ``i2c.smbus`` section. When present, these run
    against the real device and pass/fail on genuine SMBus semantics.
    """

    def _assert_usable(self, wire_transport, cid, i2c_targets):
        wire_transport.drain()
        ok, data = i2c.request_read(wire_transport, cid, i2c_targets["present"], 1)
        assert ok == proto.Status.SUCCESS and len(data) == 1, (
            "I2C channel not usable after SMBus transaction"
        )

    def test_smbus_block_read_compliant(
        self, wire_transport, i2c_channel, i2c_targets, smbus_target
    ):
        """I2C-014: SMBUS_BLOCK_READ returns a spec-compliant block.

        SADD I2C-014 requires the hub to implement the SMBus block-read opcode.
        Against a true SMBus block device a conformant reply must:
          * be accepted with LSTP_SUCCESS,
          * lead with a count byte N in 1..32 (SMBus 6.5.7), and
          * carry exactly N payload bytes.
        The channel must remain usable afterwards. (Merely accepting the opcode
        against an EEPROM is not sufficient -- that returns raw memory with no
        count byte -- hence the true-device gate.)
        """
        cid = i2c_channel.ch_id
        addr = smbus_target["addr"]
        cmd = bytes([smbus_target["command"]])
        wire_transport.drain()
        status, body = i2c.request_smbus_block_read(wire_transport, cid, addr, cmd)
        assert status == proto.Status.SUCCESS, (
            f"SMBUS_BLOCK_READ -> {proto.Status(status).name} (expected SUCCESS)"
        )
        assert len(body) >= 1, "SMBus block read returned no leading count byte"
        count = body[0]
        assert 1 <= count <= i2c.SMBUS_BLOCK_MAX, (
            f"SMBus block count {count} outside 1..{i2c.SMBUS_BLOCK_MAX}"
        )
        assert len(body) - 1 >= count, (
            f"block claims {count} bytes but only {len(body) - 1} were delivered"
        )
        self._assert_usable(wire_transport, cid, i2c_targets)

    def test_smbus_block_read_pec(self, wire_transport, i2c_channel, i2c_targets, smbus_target):
        """I2C-008: a PEC-enabled block read transports and validates the PEC byte.

        SADD I2C-008 requires the PEC byte to be transported end-to-end so the
        client stack can verify it. With the PEC flag set the reply carries an
        extra trailing byte -- ``[count, data..., PEC]`` -- and the PEC must
        equal CRC-8 over the full transaction. A driver-level emulated PEC test
        already passes (lstp_test.py::TestI2c::test_emulated_smbus_block_read);
        this is the on-wire counterpart against real silicon.
        """
        if not smbus_target["pec"]:
            pytest.skip("declared SMBus target does not support PEC (I2C-008)")
        cid = i2c_channel.ch_id
        addr = smbus_target["addr"]
        cmd = bytes([smbus_target["command"]])
        wire_transport.drain()
        status, body = i2c.request_smbus_block_read(wire_transport, cid, addr, cmd, pec=True)
        assert status == proto.Status.SUCCESS, (
            f"PEC block read -> {proto.Status(status).name} (expected SUCCESS)"
        )
        assert len(body) >= 2, "PEC block read too short to hold count + PEC"
        count = body[0]
        assert len(body) == 1 + count + 1, f"PEC read: expected 1+{count}+1 bytes, got {len(body)}"
        expected = i2c.smbus_block_read_pec(addr, smbus_target["command"], body[:-1])
        assert body[-1] == expected, f"PEC byte 0x{body[-1]:02x} != expected 0x{expected:02x}"
        self._assert_usable(wire_transport, cid, i2c_targets)

    def test_smbus_malformed_block_rejected(
        self, wire_transport, i2c_channel, i2c_targets, smbus_target
    ):
        """RAS-017: an over-length / short SMBus block is reported as an error.

        SADD RAS-017: when a target returns a block length greater than 32 (or a
        packet shorter than declared), the host must surface a protocol error and
        subsequent I2C transfers must still succeed. Provoking this needs a
        target (or bus fault injector) that can emit a malformed block, declared
        as ``i2c.smbus.<bus>.malformed`` -- a bench harness. Without it the test
        skips (BLOCKED). When available, the hub must NOT answer LSTP_SUCCESS and
        the channel must recover.
        """
        if not smbus_target["malformed"]:
            pytest.skip(
                "no SMBus malformed-block injector declared (i2c.smbus.malformed)"
                " -- RAS-017 needs a bench fault source"
            )
        cid = i2c_channel.ch_id
        addr = smbus_target["addr"]
        cmd = bytes([smbus_target["command"]])
        wire_transport.drain()
        status, body = i2c.request_smbus_block_read(wire_transport, cid, addr, cmd)
        # With the malformed-block injector active, the transaction MUST surface a
        # protocol error. Any LSTP_SUCCESS is a RAS-017 failure -- either the
        # injector was ignored (a well-formed block came back) or the hub passed a
        # malformed block through as valid. Both mean the fault was not caught.
        assert status != proto.Status.SUCCESS, (
            f"malformed-block read returned LSTP_SUCCESS ({len(body)} B); RAS-017 "
            "requires a protocol error (injector ignored, or a malformed block "
            "accepted as valid)"
        )
        assert status in (proto.Status.ERROR, proto.Status.TOO_LARGE, proto.Status.NACK), (
            f"malformed block -> {proto.Status(status).name} (expected error)"
        )
        # Bus must recover regardless.
        self._assert_usable(wire_transport, cid, i2c_targets)


class TestI2cConfig:
    """I2C ch0 config format + write validation (CFG-004 / I2C-003)."""

    def test_config_length_is_sadd_prefix(self, wire_transport, i2c_channel):
        """CFG-004: the I2C config length must be a valid SADD 4.4.1 field prefix.

        SADD 4.4.1 defines the I2C channel config as up to 11 bytes in a fixed
        field order: Speed (1B), Output Drive Strength (2B), Slew Rate (2B),
        Input Debounce (2B), Glitch Filter Width (2B), Bus Low Timeout (1B) and
        Bus Arbitration Retries (1B). A firmware may implement a *prefix* of
        these fields for backward compatibility -- newer optional fields are
        appended at the end -- so any of the cumulative lengths {1,3,5,7,9,10,11}
        is compliant. What is NOT allowed is a length that splits a field in half
        (e.g. 2 or 4 bytes), which would make the exposed config unparseable.

        This hub exposes 1 byte (Speed only), which is the shortest valid prefix
        and therefore PASSES. The drive-strength/slew/debounce/glitch/timeout/
        retry knobs are simply not implemented, which the backward-compatibility
        contract permits.
        """
        cid = i2c_channel.ch_id
        clen = len(ch0.read_all_config(wire_transport, cid).config)
        assert clen in i2c.I2C_SADD_PREFIX_LENGTHS, (
            f"I2C config is {clen} B, which splits a SADD 4.4.1 field; valid "
            f"backward-compatible prefixes are {i2c.I2C_SADD_PREFIX_LENGTHS} "
            f"(full format = {i2c.I2C_SADD_CONFIG_SIZE} B)"
        )

    @pytest.mark.usefixtures("i2c_data_path")
    def test_invalid_speed_rejected(self, wire_transport, i2c_channel, i2c_targets):
        """I2C-003: an unsupported I2C speed must be rejected by WRITE_CONFIG.

        SADD 4.4.1 defines an up-to-11-byte I2C config, but this hub implements
        only the leading ``u8 speed`` (0..3 = 100k/400k/1M/3.4M) -- a valid
        backward-compatible prefix (see ``test_config_length_is_sadd_prefix``),
        so Speed is the only field to validate. Writing an out-of-range speed
        (0x05) must fail with
        LSTP_NOT_SUPP/LSTP_ERROR per the PRD. On this hub the write is accepted
        with LSTP_SUCCESS (finding F12: config writes are not validated), so the
        spec-correct assertion xfails. The config is snapshotted and restored, and
        the channel is confirmed usable afterwards -- writing config performs no
        bus transaction, so this does not disturb attached targets.
        """
        cid = i2c_channel.ch_id
        with ch0.config_restored(wire_transport, cid) as snap:
            if not snap.config:
                pytest.skip("I2C channel exposes no writable config body")
            bad = bytes([0x05]) + bytes(snap.config[1:])
            status, _ = ch0.request_write_body(wire_transport, cid, bad)
            if status == proto.Status.SUCCESS:
                _deviations.xfail(
                    "finding F12: invalid I2C speed 0x05 accepted with "
                    "LSTP_SUCCESS; SADD I2C-003 requires NOT_SUPP/ERROR"
                )
            assert status in (proto.Status.NOT_SUPP, proto.Status.ERROR), (
                f"invalid I2C speed -> {proto.Status(status).name}"
            )
        # Restore put the good speed back; the channel must still transfer.
        wire_transport.drain()
        ok, data = i2c.request_read(wire_transport, cid, i2c_targets["present"], 1)
        assert ok == proto.Status.SUCCESS and len(data) == 1, (
            "I2C channel not usable after speed-write probe"
        )
