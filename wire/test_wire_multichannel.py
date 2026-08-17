# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Tier 1 (code-only) -- multi-channel + serviceability over the wire.
#
# Now that native I2C and UART command layers exist (Tier 3B), these exercise
# LSTP's cross-channel behavior with all three peripheral channels live:
#   - MLTI-001: I2C + GPIO + UART driven concurrently, per-channel payload checks
#   - MLTI-004: one channel errors (I2C to an absent target) while the others
#               keep passing -- channel isolation
#   - MGMT-002: the device emits the documented status byte for each command
#               class (the driver-side errno mapping stays in the driver suite)
#   - RAS-001:  the compact service-check sweep run repeatedly, all channels
#
# Concurrency uses the ``wire_mux`` fixture (one bulk-IN reader demultiplexes by
# channel). UART traffic goes through :mod:`softloop` so the serial-console peer
# is driven safely (never submits to the login, getty untouched); see
# test_wire_uart.py for the rig note.

from __future__ import annotations

import concurrent.futures as cf
import time

import pytest

import lstp_proto as proto
import softloop
from ops import ch0, gpio, i2c, uart

pytestmark = pytest.mark.transport("libusb")

# Settling time for a driven GPIO line to propagate over the loopback wire.
_LOOP_SETTLE_S = 0.02
# EEPROM self-timed write cycle.
_EEPROM_WRITE_S = 0.01
# MLTI-001 concurrent soak: SADD specifies a 30-minute run. The default
# ('smoke') profile runs a short unconditional pass; the 'soak' profile (marked
# ``slow``) runs for the SADD duration (or --soak-seconds when set).
_MLTI_SOAK_SECONDS = 30 * 60
_MLTI_SMOKE_ITERS = 10


def _work_indices(profile: str, deadline: float):
    """Fresh per-worker iterator: fixed count for 'smoke', time-bounded for 'soak'.

    Returns a generator factory result -- call once per worker thread so each
    thread gets its own generator (generators are not shareable across threads).
    """
    if profile == "soak":
        i = 0
        while time.monotonic() < deadline:
            yield i
            i += 1
    else:
        yield from range(_MLTI_SMOKE_ITERS)


def _find(discovery, ch_type):
    return next((c for c in discovery.channels if c.ch_type == ch_type), None)


def _board_gpio(board_cfg) -> dict:
    return (board_cfg.get("gpio") or {}) if board_cfg else {}


def _loopback_pair(board_cfg, cfg: gpio.GpioConfig):
    """First board ``irq_loopback`` pair whose drive pin is output-capable.

    Returns ``(drive_pin, listen_pin)`` resolved against the device config, or
    None. Mirrors the resolver in test_wire_gpio.py but takes a config read
    through whatever transport the caller uses (so it works under the mux).
    """
    for _label, pairs in (_board_gpio(board_cfg).get("irq_loopback") or {}).items():
        for _test_id, pair in (pairs or {}).items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            drive, listen = cfg.by_name(str(pair[0])), cfg.by_name(str(pair[1]))
            if drive is None or listen is None:
                continue
            if drive.config.is_output and not drive.config.is_led and not listen.config.is_led:
                return drive, listen
    return None


@pytest.mark.usefixtures("i2c_data_path")
class TestMultichannel:
    """Concurrent multi-channel operation and channel isolation (MLTI-001/004)."""

    @pytest.mark.parametrize("profile", ["smoke", pytest.param("soak", marks=pytest.mark.slow)])
    def test_i2c_gpio_uart_concurrent(
        self, wire_mux, wire_discovery, board_cfg, i2c_targets, profile, soak_seconds
    ):
        """MLTI-001: I2C + GPIO + UART run at once; every payload check passes.

        Three worker threads each drive a *distinct* channel through the mux and
        verify their own payloads -- I2C EEPROM/read integrity, GPIO
        drive->loopback readback, and UART safe soft-loopback echo. A misrouted or
        corrupted frame fails the owning worker's check. Any GPIO writes are
        restored in teardown.

        Two profiles: ``smoke`` (default, unconditional) runs a short fixed number
        of iterations; ``soak`` (marked ``slow``) runs concurrently for the full
        SADD 30-minute duration (or ``--soak-seconds``), which is the
        wire-observable half of MLTI-001. The kernel-side "no leak / no stale
        node" clause stays in the driver suite.
        """
        ich = _find(wire_discovery, proto.ChannelType.I2C)
        gch = _find(wire_discovery, proto.ChannelType.GPIO)
        uch = _find(wire_discovery, proto.ChannelType.UART)
        if not (ich and gch and uch):
            pytest.skip("MLTI-001 needs I2C + GPIO + UART channels all present")

        gcfg = gpio.read_gpio_config(wire_mux, gch.ch_id)
        pair = _loopback_pair(board_cfg, gcfg)
        if pair is None:
            pytest.skip("no GPIO loopback pair with an output-capable drive pin")
        drive, listen = pair

        # Gate UART: confirm the peer echoes (safely) before the concurrent run.
        probe = softloop.mux_soft_loopback(wire_mux, uch.ch_id, softloop.printable(8))
        if probe != softloop.printable(8):
            pytest.skip("UART peer is not a byte-exact echo path (see rig note)")

        addr = (
            i2c_targets["eeprom"] if i2c_targets["eeprom"] is not None else i2c_targets["present"]
        )
        use_eeprom = i2c_targets["eeprom"] is not None
        deadline = time.monotonic() + (soak_seconds or _MLTI_SOAK_SECONDS)

        def i2c_worker() -> int:
            count = 0
            base = i2c.write_read(wire_mux, ich.ch_id, addr, b"\x00", 16) if use_eeprom else None
            for _ in _work_indices(profile, deadline):
                if use_eeprom:
                    got = i2c.write_read(wire_mux, ich.ch_id, addr, b"\x00", 16)
                    assert got == base, "I2C EEPROM read not stable under load"
                else:
                    val = i2c.read(wire_mux, ich.ch_id, addr, 1)
                    assert len(val) == 1
                count += 1
            return count

        def gpio_worker() -> int:
            count = 0
            for i in _work_indices(profile, deadline):
                level = i & 1
                gpio.set_value(wire_mux, gch.ch_id, drive.index, level)
                time.sleep(_LOOP_SETTLE_S)
                got = gpio.get_value(wire_mux, gch.ch_id, listen.index)
                assert got == level, (
                    f"GPIO loopback {drive.name}->{listen.name}: drove {level} read {got}"
                )
                count += 1
            return count

        def uart_worker() -> int:
            count = 0
            for i in _work_indices(profile, deadline):
                payload = softloop.printable(16, seed=i % 94)
                echoed = softloop.mux_soft_loopback(wire_mux, uch.ch_id, payload)
                assert echoed == payload, f"UART iter {i}: {echoed!r} != {payload!r}"
                count += 1
            return count

        try:
            with cf.ThreadPoolExecutor(max_workers=3) as ex:
                futs = [ex.submit(i2c_worker), ex.submit(gpio_worker), ex.submit(uart_worker)]
                done = [f.result() for f in futs]
            if profile == "smoke":
                assert done == [_MLTI_SMOKE_ITERS] * 3
            else:
                # Each channel ran to the shared deadline; the per-iteration
                # payload checks above are the real assertions.
                assert all(d >= 1 for d in done), f"a channel was starved: {done}"
        finally:
            # Restore the driven GPIO to its configured default.
            try:
                gpio.set_value(wire_mux, gch.ch_id, drive.index, drive.config.default_output)
            except (proto.LstpStatusError, proto.LstpProtocolError):
                pass
            # Best-effort in cleanup: a failed line reset must not replace the
            # assertion this test was reporting.
            softloop.mux_clear_line(wire_mux, uch.ch_id, strict=False)

    def test_blocked_channel_isolation(self, wire_mux, wire_discovery, i2c_targets):
        """MLTI-004: one channel erroring does not disturb the others.

        Holds the I2C channel in a persistent error state (repeated reads to an
        *absent* target) in one thread, while ch0 and (when present) GPIO keep
        running in others. Asserts the I2C channel reports *only* a defined error
        (NACK/ERROR, or TIMEOUT -- this hub answers TIMEOUT for a missing device,
        finding F13) every time while ch0/GPIO stay all-SUCCESS -- i.e. the fault
        is isolated to the blocked channel. (A true stuck/"busy" peripheral that
        yields BUSY needs a bench stimulus; an absent target is the wire-safe
        stand-in and its error is one of SADD's accepted outcomes.)
        """
        ich = _find(wire_discovery, proto.ChannelType.I2C)
        if ich is None:
            pytest.skip("MLTI-004 needs an I2C channel to hold in error")
        gch = _find(wire_discovery, proto.ChannelType.GPIO)
        gpin = None
        if gch is not None:
            gcfg = gpio.read_gpio_config(wire_mux, gch.ch_id)
            pins = [p.index for p in gcfg.pins if not p.config.is_led]
            gpin = pins[0] if pins else None

        n = 40
        absent = i2c_targets["absent"]

        def i2c_blocked() -> int:
            for _ in range(n):
                status, _ = i2c.request_read(wire_mux, ich.ch_id, absent, 1)
                assert status in (proto.Status.NACK, proto.Status.ERROR, proto.Status.TIMEOUT), (
                    f"blocked I2C -> {proto.Status(status).name} (expected NACK/ERROR/TIMEOUT)"
                )
            return n

        def ch0_ok() -> int:
            for _ in range(n):
                res = ch0.read_config(wire_mux, 0, 0, proto.READ_CONFIG_MAX)
                assert res.desc.ch_type == proto.ChannelType.MGMT
            return n

        workers = [i2c_blocked, ch0_ok, ch0_ok]
        if gpin is not None:

            def gpio_ok() -> int:
                for _ in range(n):
                    assert gpio.get_value(wire_mux, gch.ch_id, gpin) in (0, 1)
                return n

            workers.append(gpio_ok)

        with cf.ThreadPoolExecutor(max_workers=len(workers)) as ex:
            done = [f.result() for f in [ex.submit(w) for w in workers]]
        assert done == [n] * len(workers)


@pytest.mark.usefixtures("i2c_data_path")
class TestStatusMapping:
    """Command-class status reporting (MGMT-002, wire portion)."""

    def test_status_reporting_matrix(
        self, wire_transport, wire_discovery, i2c_targets, volatile_writes
    ):
        """MGMT-002: each command class returns its documented LSTP status byte.

        Wire scope: provoke and assert every status the hub can be made to emit
        deterministically across the management + I/O classes --
        ``SUCCESS`` (ch0 read), ``NOT_SUPP`` (I2C SMBUS_BLOCK_READ),
        ``TOO_LARGE`` (oversized I2C read), an absent-target error (SADD expects
        ``NACK``; this hub answers ``TIMEOUT`` -- finding F13), and ``ERROR``
        (I2C bus recovery on an idle bus). ``ARB_LOST`` cannot be provoked
        deterministically over the wire (it needs a multi-master bus stimulus)
        and stays bench/driver -- the tracker's ARB_LOST *errno-mapping* defect
        is a driver concern, not wire.
        """
        ich = _find(wire_discovery, proto.ChannelType.I2C)
        if ich is None:
            pytest.skip("MGMT-002 wire matrix needs an I2C channel for NACK/NOT_SUPP/ERROR")
        cid = ich.ch_id
        present = i2c_targets["present"]
        absent = i2c_targets["absent"]
        max_rd = wire_transport.bulk_rx_size - proto.HEADER_SIZE
        seen: dict[str, str] = {}

        # SUCCESS -- management read.
        res = ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        seen["SUCCESS"] = "ch0 READ_CONFIG" if res.config else ""

        # Absent I2C target: SADD expects NACK; this hub answers TIMEOUT (F13).
        wire_transport.drain()
        st, _ = i2c.request_read(wire_transport, cid, absent, 1)
        assert st in (proto.Status.NACK, proto.Status.TIMEOUT), (
            f"absent I2C -> {proto.Status(st).name} (expected NACK/TIMEOUT)"
        )
        seen[proto.Status(st).name] = "I2C read @absent"

        # TOO_LARGE -- oversized I2C read.
        wire_transport.drain()
        st, _ = i2c.request_read(wire_transport, cid, present, max_rd + 1)
        assert st == proto.Status.TOO_LARGE, f"oversized I2C -> {proto.Status(st).name}"
        seen["TOO_LARGE"] = "I2C read rd_len>max"

        # NOT_SUPP -- provoked from whichever unsupported op the hub still gaps.
        # SMBus block read historically returns NOT_SUPP (finding F10) but this
        # hub's support toggles run-to-run, so also try the read-only MMIO config
        # write (finding F3), which reliably answers NOT_SUPP.
        wire_transport.drain()
        st, _ = i2c.request_smbus_block_read(wire_transport, cid, present, b"\x00")
        if st == proto.Status.NOT_SUPP:
            seen["NOT_SUPP"] = "I2C SMBUS_BLOCK_READ"
        if "NOT_SUPP" not in seen:
            mmio = _find(wire_discovery, proto.ChannelType.MMIO)
            if mmio is not None:
                cur = ch0.read_config(wire_transport, mmio.ch_id, 0, proto.READ_CONFIG_MAX)
                wire_transport.drain()
                mst, _ = ch0.write_desc(
                    wire_transport,
                    mmio.ch_id,
                    0,
                    cur.desc.ch_type,
                    cur.desc.ch_flags,
                    cur.desc.ch_name,
                    raise_on_error=False,
                )
                if mst == proto.Status.NOT_SUPP:
                    seen["NOT_SUPP"] = "MMIO WRITE_CONFIG (read-only, F3)"

        # ERROR -- bus recovery on an idle bus (opportunistic ERROR source; this
        # hub returns ERROR here rather than the idempotent SUCCESS, finding F16).
        wire_transport.drain()
        st, _ = i2c.request_bus_recovery(wire_transport, cid)
        assert st in (proto.Status.ERROR, proto.Status.SUCCESS)
        if st == proto.Status.ERROR:
            seen["ERROR"] = "I2C BUS_RECOVERY (idle)"

        # Every deterministically-provokable status was observed. The absent
        # target contributes NACK (spec) or TIMEOUT (F13); require the *class*,
        # not the specific byte, since the hub's NACK/TIMEOUT and NOT_SUPP
        # behaviour toggles run-to-run.
        required = {"SUCCESS", "TOO_LARGE", "NOT_SUPP"}
        observed = {k for k, v in seen.items() if v}
        missing = required - observed
        assert not missing, f"status classes not observed: {sorted(missing)} (saw {seen})"
        assert observed & {"NACK", "TIMEOUT"}, (
            f"no absent-target error (NACK/TIMEOUT) observed (saw {seen})"
        )
        # Channel is still synced afterwards.
        wire_transport.drain()
        st, data = i2c.request_read(wire_transport, cid, present, 1)
        assert st == proto.Status.SUCCESS and len(data) == 1


@pytest.mark.usefixtures("i2c_data_path")
class TestServiceSequence:
    """Repeatable compact service check across all channels (RAS-001)."""

    def test_full_service_sequence(
        self, wire_transport, wire_discovery, board_cfg, i2c_targets, uart_loopback
    ):
        """RAS-001: the functional service sweep runs clean twice back-to-back.

        Extends the discovery snapshot (``test_service_check_repeatable``) into
        the full SADD sweep across every present channel: USB/LSTP bind check,
        management READ_CONFIG, golden channel map, safe I2C read, GPIO
        read + loopback toggle (restored), UART safe soft-loopback, and the
        unsupported SPI/IPMI guard. Both runs must succeed identically.
        (Downstream-port enumeration and "no stale device nodes" are host/driver
        concerns and stay in the driver serviceability suite.)
        """
        uch_id = uart_loopback.ch_id

        def sweep() -> tuple:
            # 1. USB/LSTP bind: interface descriptor is the LSTP triple.
            assert wire_transport.intf_class == proto.USB_INTF_CLASS
            assert wire_transport.intf_protocol == proto.USB_INTF_PROTOCOL
            # 2/3. Management READ_CONFIG + golden channel map.
            disc = ch0.discover(wire_transport)
            chan_map = tuple((c.ch_id, c.ch_type, c.name) for c in disc.channels)

            # 4. Safe I2C read (non-mutating).
            ich = _find(disc, proto.ChannelType.I2C)
            i2c_ok = None
            if ich is not None:
                addr = i2c_targets["eeprom"] or i2c_targets["present"]
                wire_transport.drain()
                st, data = i2c.request_read(wire_transport, ich.ch_id, addr, 1)
                i2c_ok = (st, len(data))

            # 5. GPIO read + loopback toggle (restored).
            gch = _find(disc, proto.ChannelType.GPIO)
            gpio_ok = None
            if gch is not None:
                gcfg = gpio.read_gpio_config(wire_transport, gch.ch_id)
                pair = _loopback_pair(board_cfg, gcfg)
                if pair is not None:
                    drive, listen = pair
                    try:
                        for level in (1, 0):
                            gpio.set_value(wire_transport, gch.ch_id, drive.index, level)
                            time.sleep(_LOOP_SETTLE_S)
                            assert gpio.get_value(wire_transport, gch.ch_id, listen.index) == level
                        gpio_ok = True
                    finally:
                        gpio.set_value(
                            wire_transport, gch.ch_id, drive.index, drive.config.default_output
                        )

            # 6. UART safe soft-loopback.
            payload = softloop.printable(16, seed=7)
            echoed = softloop.soft_loopback(wire_transport, uch_id, payload)
            assert echoed == payload
            softloop.clear_line(wire_transport, uch_id)

            # 7. Unsupported SPI/IPMI guard: no such channel is enumerated.
            spi = _find(disc, proto.ChannelType.SPI)
            ipmi = _find(disc, proto.ChannelType.IPMI)
            guard = (spi is None, ipmi is None)

            return (chan_map, i2c_ok, gpio_ok, guard)

        first = sweep()
        second = sweep()
        assert first == second, f"service sweep not repeatable: {first} != {second}"
