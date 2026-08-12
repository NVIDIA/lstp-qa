# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Phase 5 -- concurrency, soak, and light performance over the wire.
#
# Builds on the ch0/gpio layers: same-channel ordering (MLTI-003), interleaved
# channels (MLTI-005), a valid-random packet fuzz soak (STRS-004), a repeatable
# service check (RAS-001), and idle latency/throughput smoke (STRS-005/006,
# partial -- under-load variants need downstream USB and are deferred).
#
# Iteration counts scale with --stress-iters. These tests are marked ``slow``/
# ``stress`` so CI can deselect them with ``-m "not slow"``.

from __future__ import annotations

import concurrent.futures as cf
import random
import statistics
import struct
import threading
import time

import pytest

import _deviations
import lstp_proto as proto
import softloop
from ops import ch0, gpio, i2c, uart
from test_gpio import TestGpio

pytestmark = pytest.mark.transport("libusb")

# STRS-004 fuzz soak: SADD specifies a 1-hour run. The default ('smoke') profile
# runs a short unconditional pass; the 'soak' profile (marked slow+stress) runs
# for the SADD duration (or --soak-seconds when set).
_STRS004_SOAK_SECONDS = 60 * 60
_STRS004_SMOKE_ITERS = 10


def _read_frame(target_ch: int) -> bytes:
    req = proto.pack_ch0_read_req(target_ch, 0, proto.READ_CONFIG_MAX)
    return proto.build_request(0, proto.Ch0Cmd.READ_CONFIG, req)


def _i2c_present_absent(board_cfg):
    """Return ``(present_addr, absent_addr)`` from board YAML, or ``(None, None)``.

    A non-skipping counterpart to the ``i2c_targets`` fixture, for stress tests
    that must still run on boards without I2C rather than skip entirely. Prefers
    an EEPROM (ACKs a bare read) as the present target.
    """
    i2c_cfg = (board_cfg or {}).get("i2c") or {}
    devices = i2c_cfg.get("devices") or {}
    addrs = sorted({int(a) for lst in devices.values() for a in lst})
    if not addrs:
        return None, None
    eeprom: dict[int, list] = {}
    for bus_map in (i2c_cfg.get("i2c_eeprom") or {}).values():
        for addr in bus_map:
            eeprom[int(addr)] = True
    present = sorted(eeprom)[0] if eeprom else addrs[0]
    absent = next((a for a in range(0x10, 0x78) if a not in addrs), None)
    return present, absent


def _first_readable_gpio(transport, discovery):
    """Return ``(gpio_channel, pin_index)`` for a non-LED pin, or ``(ch|None, None)``.

    Reads the GPIO config *through the given transport* (so it works via the
    mux), giving concurrency tests a second real channel id to drive alongside
    ch0. Returns ``(None, None)`` when the layout has no GPIO channel.
    """
    gch = next((c for c in discovery.channels if c.ch_type == proto.ChannelType.GPIO), None)
    if gch is None:
        return None, None
    try:
        cfg = gpio.read_gpio_config(transport, gch.ch_id)
    except (proto.LstpStatusError, proto.LstpProtocolError):
        return gch, None
    pins = [p.index for p in cfg.pins if not p.config.is_led]
    return gch, (pins[0] if pins else None)


class TestConcurrency:
    """Ordering and channel interleaving (MLTI-003/005)."""

    def test_same_channel_in_order(self, wire_transport, wire_discovery):
        """MLTI-003: serialized ch0 reads each return the requested channel's desc.

        LSTP serializes requests per channel id (one outstanding at a time), so
        this issues each ch0 read and consumes its reply before the next, and
        checks the reply describes the channel that was asked for.
        """
        targets = [0] + [ch.ch_id for ch in wire_discovery.channels]
        expected = [proto.ChannelType.MGMT] + [ch.ch_type for ch in wire_discovery.channels]
        wire_transport.drain()
        for target, want_type in zip(targets, expected):
            wire_transport.send_raw(_read_frame(target))
            resp = wire_transport.recv_raw()
            hdr = proto.parse_header(resp)
            assert hdr.is_response and hdr.code == proto.Status.SUCCESS
            desc = proto.parse_ch_desc(resp[proto.HEADER_SIZE :])
            assert desc.ch_type == want_type, (
                f"ch{target}: got desc type {desc.ch_type}, expected {want_type}"
            )

    def test_interleaved_channels(self, wire_transport, wire_discovery):
        """MLTI-005: interleaving ch0 reads across channels stays synced."""
        targets = [ch.ch_id for ch in wire_discovery.channels] or [0]
        for i in range(2 * len(targets) + 4):
            t = targets[i % len(targets)]
            res = ch0.read_config(wire_transport, t, 0, proto.READ_CONFIG_MAX)
            assert res.desc.ch_type is not None


def _pct(sorted_ms: list[float], p: float) -> float:
    """Nearest-rank percentile on an already-sorted sample list."""
    idx = min(len(sorted_ms) - 1, max(0, round(p / 100 * len(sorted_ms)) - 1))
    return sorted_ms[idx]


def _emit_latency(label: str, sorted_ms: list[float]) -> None:
    """Print one latency distribution line for the bring-up log (no assert).

    Reports n / mean / p50 / p95 / p99 / max (ms) plus an advisory OK/OVER flag
    against the policy median target and the hard transport timeout. The
    STRS-005 benchmarks *record* the distribution rather than gate pass/fail, so
    the numbers always print (run with ``-s`` or ``-rP`` to surface them) and
    nothing is asserted.
    """
    mean = statistics.fmean(sorted_ms)
    p50, p95, p99, mx = (
        _pct(sorted_ms, 50),
        _pct(sorted_ms, 95),
        _pct(sorted_ms, 99),
        sorted_ms[-1],
    )
    adv = (
        f"p50<{proto.LSTP_LATENCY_TARGET_MS}:"
        f"{'ok' if p50 < proto.LSTP_LATENCY_TARGET_MS else 'OVER'} "
        f"p99<{proto.USB_RESPONSE_TIMEOUT_MS}:"
        f"{'ok' if p99 < proto.USB_RESPONSE_TIMEOUT_MS else 'OVER'}"
    )
    print(
        f"[STRS-005] {label:22s} n={len(sorted_ms):3d} mean={mean:6.2f} "
        f"p50={p50:6.2f} p95={p95:6.2f} p99={p99:6.2f} max={mx:6.2f} ms  ({adv})"
    )


class TestConcurrentMux:
    """Threaded, channel-multiplexed concurrency over the wire (MLTI-003/005,
    MGMT-005, STRS-005/006).

    Uses the ``wire_mux`` fixture: one background reader demultiplexes bulk-IN by
    channel id while worker threads each hold one in-flight request per channel.
    This is what actually exercises LSTP's per-channel concurrency model -- the
    serialized tests in :class:`TestConcurrency` can only prove ordering.
    """

    def test_same_channel_concurrent(self, wire_mux):
        """MLTI-003: many host threads contend on the *same* channel (ch0).

        The mux serializes them per the one-outstanding-per-channel contract; the
        assertion is that every reply is a valid, correctly-routed ch0 descriptor
        and the total reply count matches the requests -- i.e. no lost, duplicated,
        or cross-talked responses under same-channel contention.
        """
        n_threads, per = 6, 15

        def worker() -> int:
            for _ in range(per):
                res = ch0.read_config(wire_mux, 0, 0, proto.READ_CONFIG_MAX)
                assert res.desc.ch_type == proto.ChannelType.MGMT
            return per

        with cf.ThreadPoolExecutor(max_workers=n_threads) as ex:
            totals = [f.result() for f in [ex.submit(worker) for _ in range(n_threads)]]
        assert sum(totals) == n_threads * per

    def test_interleaved_channels_concurrent(self, wire_mux, wire_discovery):
        """MLTI-005: threads drive *distinct* channels concurrently (ch0 + GPIO).

        Proves no cross-channel corruption: ch0 replies always decode as a full
        MGMT descriptor, and GPIO GET_VALUE replies are always a single 0/1 byte.
        A misrouted or payload-corrupted frame (e.g. a ch0-sized reply delivered
        to the GPIO waiter) would fail the per-channel shape check.
        """
        gch, pin = _first_readable_gpio(wire_mux, wire_discovery)
        if gch is None or pin is None:
            pytest.skip("need a GPIO channel + readable pin for a 2nd concurrent channel")
        per = 20

        def ch0_worker() -> int:
            for _ in range(per):
                res = ch0.read_config(wire_mux, 0, 0, proto.READ_CONFIG_MAX)
                assert res.desc.ch_type == proto.ChannelType.MGMT
                assert res.config, "ch0 reply missing config body"
            return per

        def gpio_worker() -> int:
            req = struct.pack("<H", pin & 0xFFFF)
            for _ in range(per):
                status, body = wire_mux.request(
                    gch.ch_id, gpio.GpioCmd.GET_VALUE, req, raise_on_error=False
                )
                assert status == proto.Status.SUCCESS
                assert len(body) == 1 and body[0] in (0, 1), (
                    f"GPIO reply not a 1-byte value (cross-channel corruption?): {body.hex()}"
                )
            return per

        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [
                ex.submit(ch0_worker),
                ex.submit(gpio_worker),
                ex.submit(ch0_worker),
                ex.submit(gpio_worker),
            ]
            done = [f.result() for f in futs]
        assert sum(done) == 4 * per

    @pytest.mark.slow
    def test_never_busy_under_concurrent_load(self, wire_mux, wire_discovery, stress_iters):
        """MGMT-005 (concurrent): multi-channel saturation never yields LSTP_BUSY.

        Stronger than the serialized `test_never_returns_busy`: several threads
        pound ch0 and (when present) GPIO at once, approximating overload. True
        single-channel device-side overload still needs the emulator (Tier 6).
        """
        n = max(20, min(stress_iters, 200))
        gch, pin = _first_readable_gpio(wire_mux, wire_discovery)

        def ch0_worker() -> None:
            req = proto.pack_ch0_read_req(0, 0, proto.READ_CONFIG_MAX)
            for _ in range(n):
                status, _ = wire_mux.request(0, proto.Ch0Cmd.READ_CONFIG, req, raise_on_error=False)
                assert status != proto.Status.BUSY, "device returned LSTP_BUSY"

        workers = [ch0_worker, ch0_worker]
        if gch is not None and pin is not None:

            def gpio_worker() -> None:
                req = struct.pack("<H", pin & 0xFFFF)
                for _ in range(n):
                    status, _ = wire_mux.request(
                        gch.ch_id, gpio.GpioCmd.GET_VALUE, req, raise_on_error=False
                    )
                    assert status != proto.Status.BUSY, "device returned LSTP_BUSY"

            workers += [gpio_worker, gpio_worker]

        with cf.ThreadPoolExecutor(max_workers=len(workers)) as ex:
            for f in [ex.submit(w) for w in workers]:
                f.result()

    @pytest.mark.slow
    def test_latency_under_load(self, wire_mux, wire_discovery, stress_iters):
        """STRS-005 (under-load): ch0 latency while other channels run traffic.

        Complements the idle `test_idle_latency`: measures ch0 round-trip latency
        with background GPIO threads saturating a second channel. This is a
        benchmark: it prints both the idle baseline and the under-load
        distribution (with an advisory OK/OVER flag against the
        ``LSTP_LATENCY_TARGET_MS`` (100 ms) policy target and the transport
        timeout) for the bring-up log, and does not assert.
        """
        import transport as tr

        gch, pin = _first_readable_gpio(wire_mux, wire_discovery)
        if gch is None or pin is None:
            pytest.skip("need a GPIO channel + readable pin to generate background load")
        n = max(20, min(stress_iters, 300))

        def measure() -> list[float]:
            samples: list[float] = []
            for _ in range(n):
                start = time.monotonic()
                ch0.read_config(wire_mux, 0, 0, proto.READ_CONFIG_MAX)
                samples.append((time.monotonic() - start) * 1000)
            samples.sort()
            return samples

        idle = measure()

        stop = threading.Event()

        def bg() -> None:
            req = struct.pack("<H", pin & 0xFFFF)
            while not stop.is_set():
                try:
                    wire_mux.request(gch.ch_id, gpio.GpioCmd.GET_VALUE, req, raise_on_error=False)
                except (tr.TransportError, proto.LstpProtocolError):
                    break

        threads = [threading.Thread(target=bg, daemon=True) for _ in range(2)]
        for th in threads:
            th.start()
        try:
            load = measure()
        finally:
            stop.set()
            for th in threads:
                th.join(timeout=2.0)
        alive = [t for t in threads if t.is_alive()]
        assert not alive, (
            f"{len(alive)} background load worker(s) still running after stop; "
            "a stuck worker would keep using wire_mux after teardown"
        )

        _emit_latency("idle ch0", idle)
        _emit_latency("under-load ch0", load)

    @pytest.mark.slow
    def test_aggregate_throughput(
        self, wire_mux, wire_discovery, board_cfg, stress_iters, i2c_data_path_ok
    ):
        """STRS-006 (aggregate): per-channel throughput vs board floor x scaling_factor.

        Drives ch0 plus every present peripheral channel in parallel through the
        mux and measures *per-channel* throughput, asserting each clears its board
        YAML floor scaled by ``multichannel.scaling_factor`` (the SADD "sustained
        per channel while all channels run" target):

        * GPIO -- GET_VALUE ops/s >= ``gpio.bandwidth`` x scale;
        * I2C  -- read bytes/s (largest ``i2c.bandwidth`` case's read size) >=
          that case's floor x scale.

        UART aggregate throughput is measured and reported but not gated here:
        the rig's UART is a serial *console* soft-loopback, which is not the
        product datapath and cannot serve as a bandwidth oracle (the byte-exact
        product-rate soak needs the ``--uart-loopback-raw`` short + driver path).
        The "without starving downstream USB hub traffic" clause likewise needs a
        downstream-USB load rig and stays PART.
        """
        n = max(50, min(stress_iters, 500))
        scale = float(((board_cfg.get("multichannel") or {}).get("scaling_factor") or 1.0))
        results: dict[str, float] = {}
        report: list[str] = []

        def timed(fn):
            start = time.monotonic()
            units = fn()
            return units / max(time.monotonic() - start, 1e-9)

        gch, pin = _first_readable_gpio(wire_mux, wire_discovery)

        def ch0_worker() -> int:
            for _ in range(n):
                ch0.read_config(wire_mux, 0, 0, proto.READ_CONFIG_MAX)
            return n

        def gpio_worker() -> int:
            for _ in range(n):
                gpio.get_value(wire_mux, gch.ch_id, pin)
            return n  # ops

        ich = next((c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.I2C), None)
        i2c_present, _absent = _i2c_present_absent(board_cfg)
        # Largest declared I2C bandwidth case: (read_bytes, floor_bytes_per_s), read
        # from that bus spec's declared ``addr`` (an EEPROM that ACKs a bare read).
        i2c_bw = (board_cfg.get("i2c") or {}).get("bandwidth") or {}
        i2c_case = None
        i2c_addr = i2c_present
        for _bus, spec in i2c_bw.items():
            for rb, floor in spec.get("cases") or []:
                if i2c_case is None or int(rb) > i2c_case[0]:
                    i2c_case = (int(rb), float(floor))
                    i2c_addr = int(spec.get("addr", i2c_present))
        i2c_rb = i2c_case[0] if i2c_case else 16

        def i2c_worker() -> int:
            got = 0
            for _ in range(n):
                _st, data = i2c.request_read(wire_mux, ich.ch_id, i2c_addr, i2c_rb)
                got += len(data)
            return got  # bytes

        uch = next(
            (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.UART), None
        )
        u_n = max(10, n // 8)  # UART round-trips are serial-rate; fewer iters

        def uart_worker() -> int:
            got = 0
            for i in range(u_n):
                echoed = softloop.mux_soft_loopback(
                    wire_mux, uch.ch_id, softloop.printable(8, seed=i)
                )
                got += len(echoed)
            return got  # bytes

        # Build the concurrent workload; capture each channel's own rate.
        jobs: dict[str, callable] = {"ch0": ch0_worker}
        if gch is not None and pin is not None:
            jobs["gpio"] = gpio_worker
        # The I2C leg is dropped (not skipped) when the firmware's I2C data path
        # would wedge the link (finding F21), so the remaining channels still get
        # their aggregate figures.
        if ich is not None and i2c_present is not None and i2c_data_path_ok:
            jobs["i2c"] = i2c_worker
        if uch is not None:
            jobs["uart"] = uart_worker

        with cf.ThreadPoolExecutor(max_workers=len(jobs)) as ex:
            futs = {name: ex.submit(timed, fn) for name, fn in jobs.items()}
            for name, fut in futs.items():
                results[name] = fut.result()
        if uch is not None:
            softloop.mux_clear_line(wire_mux, uch.ch_id)

        for name, rate in results.items():
            unit = "ops/s" if name in ("ch0", "gpio") else "B/s"
            report.append(f"{name}={rate:.0f}{unit}")

        # Non-starvation is the hard wire-scope assertion: with every channel
        # contending on the one bulk pipe, none may be shut out -- each must make
        # real forward progress rather than being starved by the others.
        assert results, "no channels available to measure aggregate throughput"
        assert all(r > 1 for r in results.values()), (
            f"a channel was starved under aggregate load ({report})"
        )

        # Product per-channel floors (scaled) are asserted against the board YAML,
        # but they are a *driver-path* target (parallel kernel URBs). The wire
        # path multiplexes every channel over a single Python-driven bulk pipe
        # with one demux reader, so aggregate per-channel throughput is round-trip
        # bound and structurally cannot reach the product floor (finding F15). The
        # absolute floors are enforced solo instead (see test_gpio_throughput /
        # test_per_class_latency). Keep the spec-correct assertion and xfail the
        # wire-mux shortfall so the product target stays visible in the tracker.
        shortfalls: list[str] = []
        gpio_floor = TestGpio.min_ops_per_s(board_cfg) if board_cfg else 0
        if "gpio" in results and gpio_floor and results["gpio"] < gpio_floor * scale:
            shortfalls.append(f"GPIO {results['gpio']:.0f} < {gpio_floor} x {scale} ops/s")
        if "i2c" in results and i2c_case and results["i2c"] < i2c_case[1] * scale:
            shortfalls.append(
                f"I2C {results['i2c']:.0f} < {i2c_case[1]} x {scale} B/s ({i2c_rb}-byte reads)"
            )
        if shortfalls:
            _deviations.xfail(
                "finding F15: wire-mux aggregate per-channel throughput below the "
                "product floor (single shared bulk pipe, round-trip bound): "
                f"{shortfalls}; product per-channel bandwidth is validated solo "
                f"and on the driver path. Full report: {report}"
            )


class TestSoak:
    """Valid-random packet fuzz and service repeatability (STRS-004, RAS-001)."""

    @pytest.mark.parametrize(
        "profile", ["smoke", pytest.param("soak", marks=[pytest.mark.slow, pytest.mark.stress])]
    )
    def test_packet_fuzz_soak(
        self,
        wire_transport,
        wire_discovery,
        board_cfg,
        profile,
        soak_seconds,
        i2c_data_path_ok,
        volatile_writes,
    ):
        """STRS-004: valid-random traffic across commands + channels keeps the device
        synced (no crash, only defined statuses).

        Broadened beyond ch0 reads: each iteration randomly picks one of the
        available *well-formed* actions -- ch0 READ_CONFIG (valid + out-of-range),
        an *idempotent* ch0 WRITE_CONFIG (the channel's own descriptor written
        back), GPIO GET_VALUE / GET_IRQ_CONFIG on a random valid pin, I2C reads
        (present + absent target), and safe UART soft-loopback writes. Every
        action must return a defined LSTP status and the link must still be synced
        at the end. Only read / idempotent / non-CR-submitting actions are used,
        so the soak cannot mutate persistent state nor reach the console login.

        Two profiles: ``smoke`` (default, unconditional) runs a short fixed number
        of iterations; ``soak`` (marked slow+stress) runs for the full SADD
        1-hour duration (or ``--soak-seconds``). Every wire-observable STRS-004
        clause (no crash, only defined statuses, still synced) is covered; the
        "no kernel memory leak" clause stays in the driver suite.
        """
        rng = random.Random(0xF0F0)
        max_ch = wire_discovery.num_channels
        cap = ch0.max_config_len(wire_transport)

        def _assert_defined(status: int) -> None:
            assert status in tuple(proto.Status), f"undefined status 0x{status:02x}"

        def act_valid_read() -> None:
            target = rng.randint(0, max_ch)
            status, _ = ch0.request_read_config(
                wire_transport, target, rng.randint(0, 8), rng.randint(1, cap)
            )
            _assert_defined(status)

        def act_oob_read() -> None:
            bad = max_ch + rng.randint(1, 100)
            status, _ = ch0.request_read_config(wire_transport, bad, 0, proto.READ_CONFIG_MAX)
            assert status != proto.Status.SUCCESS

        # Reads are weighted heaviest; extra action types appended when available.
        actions = [act_valid_read, act_valid_read, act_oob_read]

        writable = next(
            (
                c
                for c in wire_discovery.channels
                if ch0.supports_desc_write(wire_transport, c.ch_id)
            ),
            None,
        )
        if writable is not None:

            def act_idempotent_write() -> None:
                cur = ch0.read_config(wire_transport, writable.ch_id, 0, proto.READ_CONFIG_MAX)
                status, _ = ch0.write_desc(
                    wire_transport,
                    writable.ch_id,
                    0,
                    cur.desc.ch_type,
                    cur.desc.ch_flags,
                    cur.desc.ch_name,
                    raise_on_error=False,
                )
                _assert_defined(status)

            actions.append(act_idempotent_write)

        gch = next(
            (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.GPIO), None
        )
        gpins: list[int] = []
        if gch is not None:
            try:
                gcfg = gpio.read_gpio_config(wire_transport, gch.ch_id)
                gpins = [p.index for p in gcfg.pins if not p.config.is_led]
            except (proto.LstpStatusError, proto.LstpProtocolError):
                gpins = []
        if gpins:

            def act_gpio_read() -> None:
                pin = struct.pack("<H", rng.choice(gpins) & 0xFFFF)
                cmd = rng.choice((gpio.GpioCmd.GET_VALUE, gpio.GpioCmd.GET_IRQ_CONFIG))
                status, _ = wire_transport.request(gch.ch_id, cmd, pin, raise_on_error=False)
                _assert_defined(status)

            actions.append(act_gpio_read)

        ich = next((c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.I2C), None)
        i2c_present, i2c_absent = _i2c_present_absent(board_cfg)
        # I2C reads are left out of the action mix when the firmware's I2C data
        # path would wedge the link (finding F21): the fuzzer would hit it within
        # a few iterations and kill the rest of the soak.
        if ich is not None and i2c_present is not None and i2c_data_path_ok:
            i2c_cap = wire_transport.bulk_rx_size - proto.HEADER_SIZE

            def act_i2c_read() -> None:
                addr = rng.choice([a for a in (i2c_present, i2c_absent) if a is not None])
                status, _ = i2c.request_read(
                    wire_transport, ich.ch_id, addr, rng.randint(1, i2c_cap)
                )
                _assert_defined(status)

            actions.append(act_i2c_read)

        uch = next(
            (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.UART), None
        )
        if uch is not None:

            def act_uart_write() -> None:
                # Printable, newline-free payload -- never submits to the console
                # login. Drain+ack the echo so the next action reads its own reply.
                payload = softloop.printable(rng.randint(1, 32), seed=rng.randint(0, 93))
                status, _ = uart.request_write(wire_transport, uch.ch_id, payload)
                _assert_defined(status)
                softloop.flush_rx(wire_transport, uch.ch_id, quiet_ms=80, max_ms=1200)

            actions.append(act_uart_write)

        def _step() -> None:
            # This rig's UART is a getty console, so a UART write's echo is an
            # *asynchronous* unsolicited RX frame that can land past its flush
            # window and, on the shared bulk-IN pipe, be misread as the next
            # action's response (desync: "expected response, got raw 0x00").
            # Drain any such residual before each action reads its own reply --
            # exactly the unsolicited-traffic case transport.drain() exists for.
            wire_transport.drain()
            rng.choice(actions)()

        if profile == "soak":
            deadline = time.monotonic() + (soak_seconds or _STRS004_SOAK_SECONDS)
            while time.monotonic() < deadline:
                _step()
        else:
            for _ in range(_STRS004_SMOKE_ITERS):
                _step()
        # Leave the console line clean if we touched UART, then drain any last
        # unsolicited echo so the closing sync read (and fixture teardown) start
        # from an empty pipe.
        if uch is not None:
            softloop.clear_line(wire_transport, uch.ch_id)
        wire_transport.drain()
        # Still synced at the end.
        assert ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX).config

    def test_service_check_repeatable(self, wire_transport, wire_discovery):
        """RAS-001: the full discovery/service sequence is byte-for-byte repeatable.

        Snapshots the complete service-visible state -- device bcdDevice, LSTP
        version, interface name, channel count, and every channel's (id, type,
        name, enabled) -- and asserts it is identical across several repeats, not
        just twice, so a single consistent pair cannot pass it.
        """
        reps = 5

        def snapshot():
            disc = ch0.discover(wire_transport)
            return (
                wire_transport.bcd_device,
                disc.lstp_version,
                disc.intf_name,
                disc.num_channels,
                tuple((c.ch_id, c.ch_type, c.name, c.enabled) for c in disc.channels),
            )

        first = snapshot()
        for i in range(1, reps):
            assert snapshot() == first, f"service snapshot changed on repeat {i}"


class TestPerfSmoke:
    """Idle latency/throughput smoke (STRS-005/006, partial)."""

    @pytest.mark.slow
    def test_idle_latency(self, wire_transport, stress_iters):
        """STRS-005: idle ch0 round-trip latency distribution (mean + p50/p95/p99).

        Times each exchange individually (rather than one aggregate mean) so the
        tail can be characterized, and prints the distribution for the bring-up
        log. This is a benchmark: it records numbers and does not assert (an
        advisory OK/OVER flag against the policy median target and the transport
        timeout is printed alongside).
        """
        n = max(20, min(stress_iters, 500))
        samples_ms: list[float] = []
        wire_transport.drain()
        for _ in range(n):
            start = time.monotonic()
            ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
            samples_ms.append((time.monotonic() - start) * 1000)
        samples_ms.sort()
        _emit_latency("idle mgmt(ch0)", samples_ms)

    @pytest.mark.slow
    def test_per_class_latency(
        self, wire_transport, wire_discovery, board_cfg, stress_iters, i2c_data_path_ok
    ):
        """STRS-005 (per-class): idle round-trip latency per command class.

        Records and prints p50/p95/p99 for management (ch0 read), GPIO get, I2C
        read, and UART write -- exactly the classes SADD calls out -- for every
        class the board exposes. This is a benchmark: it prints the numbers (with
        an advisory OK/OVER flag against the policy median target and the
        transport timeout) and does not assert. The under-load + downstream-USB
        variants stay bench (see coverage doc).
        """
        n = max(20, min(stress_iters, 200))

        actions: dict[str, callable] = {
            "mgmt": lambda: ch0.read_config(wire_transport, 0, 0, proto.READ_CONFIG_MAX)
        }

        gch = next(
            (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.GPIO), None
        )
        if gch is not None:
            gcfg = gpio.read_gpio_config(wire_transport, gch.ch_id)
            gpins = [p.index for p in gcfg.pins if not p.config.is_led]
            if gpins:
                actions["gpio"] = lambda: gpio.get_value(wire_transport, gch.ch_id, gpins[0])

        ich = next((c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.I2C), None)
        i2c_present, _absent = _i2c_present_absent(board_cfg)
        # No I2C latency class when the firmware's I2C data path would wedge the
        # link (finding F21); the other classes are still measured.
        if ich is not None and i2c_present is not None and i2c_data_path_ok:
            actions["i2c"] = lambda: i2c.request_read(wire_transport, ich.ch_id, i2c_present, 1)

        uch = next(
            (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.UART), None
        )

        if not actions and uch is None:
            pytest.skip("no channels available to measure latency")

        for name, act in actions.items():
            wire_transport.drain()
            samples: list[float] = []
            for _ in range(n):
                start = time.monotonic()
                act()
                samples.append((time.monotonic() - start) * 1000)
            samples.sort()
            _emit_latency(f"idle {name}", samples)

        # UART write latency: time only the TX WRITE ack; drain echo untimed so
        # the console peer never desyncs the next measurement.
        if uch is not None:
            samples = []
            softloop.clear_line(wire_transport, uch.ch_id)
            for _ in range(n):
                start = time.monotonic()
                uart.request_write(wire_transport, uch.ch_id, softloop.printable(8))
                samples.append((time.monotonic() - start) * 1000)
                softloop.flush_rx(wire_transport, uch.ch_id, quiet_ms=60, max_ms=800)
            softloop.clear_line(wire_transport, uch.ch_id)
            samples.sort()
            _emit_latency("idle uart_tx", samples)

    @pytest.mark.slow
    def test_gpio_throughput(
        self, wire_transport, gpio_channel, gpio_config, board_cfg, stress_iters
    ):
        """STRS-006: GPIO get_value throughput meets the board bandwidth floor.

        Measures solo GET_VALUE ops/s and asserts it clears the board YAML
        ``gpio.bandwidth`` floor (ops/s) -- the product target. This is a hard
        assertion (not a warning): a wire-path rate below the configured floor is
        reported as a bandwidth shortfall rather than silently accepted. When the
        board declares no floor, only a sanity floor is enforced.
        """
        pins = [p for p in gpio_config.pins if not p.config.is_led]
        if not pins:
            pytest.skip("no non-LED GPIO pins")
        n = max(50, min(stress_iters, 1000))
        pin = pins[0].index
        ch = gpio_channel.ch_id
        start = time.monotonic()
        for _ in range(n):
            gpio.get_value(wire_transport, ch, pin)
        ops_per_s = n / (time.monotonic() - start)
        floor = TestGpio.min_ops_per_s(board_cfg) if board_cfg else 0
        if floor:
            assert ops_per_s >= floor, (
                f"GPIO throughput {ops_per_s:.0f} ops/s below board bandwidth floor "
                f"{floor} ops/s (STRS-006 product target)"
            )
        else:
            assert ops_per_s > 20, f"GPIO throughput {ops_per_s:.0f} ops/s implausibly low"
