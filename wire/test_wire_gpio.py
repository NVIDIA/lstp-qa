# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Phase 4 -- GPIO functional scenarios over the wire (libusb, driver detached).
#
# Reproduces the driver-backed GPIO scenarios directly as LSTP commands:
# discovery/count/names/direction (GPIO-001..004), value get/set via the board
# loopback fixture (GPIO-005), invalid pin (GPIO-006), unsupported config
# read-back (GPIO-009/010, partial), IRQ config + loopback events
# (GPIO-013/014), and LED-unsupported (GPIO-015).
#
# Everything is driven by the device's own GPIO config table (the authoritative
# source for pin names/directions) plus the board's irq_loopback wiring. Tests
# that need an output-capable drive pin skip cleanly when the current layout
# has none. All mutations (drive value, IRQ type) are restored in teardown.

from __future__ import annotations

import struct
import threading
import time

import pytest

import _deviations
import lstp_proto as proto
from _device_results import SUITE, DeviceRunner, has_passed, skip_unless_passed
from ops import ch0, gpio

pytestmark = pytest.mark.transport("libusb")

# Settling time for a driven line to propagate over the loopback wire.
_LOOPBACK_SETTLE_S = 0.05
_SUITE = "wire_gpio"


def _irq_config_request(
    wire_transport, ch, cmd, payload, *, timeout_ms=proto.USB_RESPONSE_TIMEOUT_MS
):
    """One GET/SET_IRQ_CONFIG exchange that tolerates unsolicited IRQ events.

    Arming a *level* trigger (HIGH/LOW) on a pin already at that level makes the
    device emit a continuous stream of unsolicited IRQ_EVENT frames. A plain
    ``request()`` would read one of those instead of the command's response and
    desync the link, so this drains first, then reads frames until it sees an
    actual response (direction bit set), skipping any event frames in between.
    Returns ``(status, body)``.
    """
    wire_transport.drain()
    wire_transport.send_raw(proto.build_request(ch, cmd, payload))
    deadline = time.monotonic() + timeout_ms / 1000.0
    events = 0
    first_event = b""
    while time.monotonic() < deadline:
        frame = wire_transport.try_recv_raw(timeout_ms=200)
        if frame is None:
            continue
        hdr = proto.parse_header(frame)
        if not hdr.is_response:
            # Unsolicited IRQ_EVENT, not our reply. Count them: "silent device"
            # and "device drowning the link in events" both end in the timeout
            # below, and they are different defects, so the two must not be
            # indistinguishable in the failure message.
            events += 1
            first_event = first_event or bytes(frame[:16])
            continue
        return hdr.code, frame[proto.HEADER_SIZE : proto.HEADER_SIZE + hdr.length]
    seen = (
        f"{events} unsolicited event frame(s) meanwhile, first={first_event.hex()}"
        if events
        else "no frames at all (device silent)"
    )
    raise proto.LstpProtocolError(
        f"no response to GPIO cmd 0x{cmd:02x} (payload {bytes(payload).hex()}) "
        f"within {timeout_ms} ms: {seen}"
    )


def _board_gpio(board_cfg) -> dict:
    return (board_cfg.get("gpio") or {}) if board_cfg else {}


def _board_pins(board_cfg) -> dict[str, str]:
    """Map pin_name -> direction string from the first board gpio chip, or {}."""
    devices = _board_gpio(board_cfg).get("devices") or {}
    for _label, lines in devices.items():
        out: dict[str, str] = {}
        for _offset, spec in (lines or {}).items():
            if isinstance(spec, (list, tuple)) and spec:
                out[str(spec[0])] = str(spec[1]) if len(spec) > 1 else ""
        return out
    return {}


def _board_pin_offsets(board_cfg) -> dict[int, str]:
    """Map line offset -> pin_name from the first board gpio chip, or {}."""
    devices = _board_gpio(board_cfg).get("devices") or {}
    for _label, lines in devices.items():
        out: dict[int, str] = {}
        for offset, spec in (lines or {}).items():
            if isinstance(spec, (list, tuple)) and spec:
                out[int(offset)] = str(spec[0])
        return out
    return {}


def _board_gpio_chip_names(board_cfg) -> list[str]:
    """Enumerated GPIO chip names the board expects (``init.gpio``)."""
    init = (board_cfg.get("init") or {}) if board_cfg else {}
    return [str(n) for n in (init.get("gpio") or [])]


def _gpio_display_name(intf_name: str, ch) -> str:
    """Enumerated ``<intf>_<ch>`` name for a discovered GPIO channel.

    Mirrors the ch0 discovery naming so a channel can be matched against the
    board's ``init.gpio`` entries (falls back to ``<intf>_GPIO_CH<id>``
    when the firmware name is empty).
    """
    if ch.name:
        return f"{intf_name}_{ch.name}"
    return f"{intf_name}_GPIO_CH{ch.ch_id}"


def _all_loopback_pairs(board_cfg, cfg: gpio.GpioConfig):
    """Every board ``irq_loopback`` pair with an output-capable drive pin.

    Returns a list of ``(test_id, drive_pin, listen_pin)`` (device-resolved), so
    the value/IRQ tests can exercise all wired pairs rather than only the first.
    """
    out = []
    loop = _board_gpio(board_cfg).get("irq_loopback") or {}
    for _label, pairs in loop.items():
        for test_id, pair in (pairs or {}).items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            drive = cfg.by_name(str(pair[0]))
            listen = cfg.by_name(str(pair[1]))
            if drive is None or listen is None:
                continue
            if drive.config.is_output and not drive.config.is_led and not listen.config.is_led:
                out.append((str(test_id), drive, listen))
    return out


def _usable_loopback(board_cfg, cfg: gpio.GpioConfig):
    """First loopback pair whose drive pin is output-capable, or None.

    Returns ``(test_id, drive_pin, listen_pin)`` using device-resolved pins.
    """
    pairs = _all_loopback_pairs(board_cfg, cfg)
    return pairs[0] if pairs else None


def _loopback_pin_names(board_cfg) -> set[str]:
    """Names of every pin that participates in a board loopback pair."""
    names: set[str] = set()
    for _label, pairs in (_board_gpio(board_cfg).get("irq_loopback") or {}).items():
        for _test_id, pair in (pairs or {}).items():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                names.update(str(p) for p in pair)
    return names


def _isolated_pin(board_cfg, cfg: gpio.GpioConfig):
    """First non-LED pin that is *not* wired into any loopback pair, or None.

    Such a pin can be reconfigured (e.g. flipped to output and driven) and
    self-read without risking bus contention against a loopback partner, so it
    is the safe subject for the functional direction-change check.
    """
    wired = _loopback_pin_names(board_cfg)
    return next((p for p in cfg.pins if not p.config.is_led and p.name not in wired), None)


def _gpio_chip_key(wire_discovery, gpio_channel) -> str:
    """DeviceRunner key for the active GPIO channel."""
    return _gpio_display_name(wire_discovery.intf_name, gpio_channel)


class TestGpioDiscovery:
    """gpiochip identity, line count/names/direction (GPIO-001..004)."""

    def test_channel_present(self, wire_discovery, board_cfg, request):
        """GPIO-001: exactly the board's GPIO chip(s) enumerate, with expected names.

        Asserts a GPIO channel exists and -- when the board declares
        ``init.gpio_chips`` -- that the count and enumerated ``<intf>_<ch>`` names
        match exactly, rather than only checking that *some* channel reports the
        GPIO type.
        """
        runner = DeviceRunner(board_cfg, _SUITE, "channel_present", request=request)
        gpio_chs = [ch for ch in wire_discovery.channels if ch.ch_type == proto.ChannelType.GPIO]
        if not gpio_chs:
            runner.failed(SUITE, "no GPIO channel enumerated")
            runner.finish()
            return

        intf = wire_discovery.intf_name
        found = {_gpio_display_name(intf, ch): ch for ch in gpio_chs}
        expected = _board_gpio_chip_names(board_cfg)
        keys = expected if expected else sorted(found)

        for name in keys:

            def _one(n=name) -> None:
                assert n in found, f"expected GPIO channel {n!r} not enumerated"

            runner.run(name, _one)

        if expected:
            unexpected = sorted(set(found) - set(expected))
            if unexpected:
                runner.failed(SUITE, f"Unexpected: {unexpected!r}")
        runner.finish()

    def test_line_count(self, gpio_config, board_cfg, wire_discovery, gpio_channel, request):
        """GPIO-002: pin count and the exact offset->name set match the board.

        Beyond a positive count, when the board defines a pin table this asserts
        the device reports the *same* count and that every declared line offset
        maps to the board's pin name in the device's config table -- so the exact
        line set (not just its size) is enforced.
        """
        key = _gpio_chip_key(wire_discovery, gpio_channel)
        runner = DeviceRunner(
            board_cfg, _SUITE, "line_count", requires=[(_SUITE, "channel_present")], request=request
        )

        def _one() -> None:
            assert gpio_config.npins > 0
            assert gpio_config.is_self_consistent, (
                f"GPIO config table is self-inconsistent: the head byte declares "
                f"{gpio_config.npins} pins but only {len(gpio_config.pins)} descriptors "
                f"are obtainable. A full table would need "
                f"{gpio.PIN_SIZE * gpio_config.npins + 1} bytes, so the rest is only "
                "reachable if the device honours the READ_CONFIG offset for paging"
            )
            offsets = _board_pin_offsets(board_cfg)
            if not offsets:
                return
            assert gpio_config.npins == len(offsets), (
                f"device reports {gpio_config.npins} pins; board defines "
                f"{len(offsets)} ({sorted(offsets.values())})"
            )
            by_index = {pin.index: pin.name for pin in gpio_config.pins}
            mismatches = [
                f"offset {off}: device {by_index.get(off)!r} != board {name!r}"
                for off, name in sorted(offsets.items())
                if by_index.get(off) != name
            ]
            assert not mismatches, "GPIO line offset->name mismatches:\n  " + "\n  ".join(
                mismatches
            )

        runner.run(key, _one)
        runner.finish()

    def test_line_names(self, gpio_config, board_cfg, wire_discovery, gpio_channel):
        """GPIO-003: device pin names match the board's names when defined."""
        skip_unless_passed(
            board_cfg, _SUITE, _gpio_chip_key(wire_discovery, gpio_channel), "line_count"
        )
        board_pins = _board_pins(board_cfg)
        if not board_pins:
            pytest.skip("board defines no GPIO pin names")
        device_names = {p.name for p in gpio_config.pins}
        assert device_names == set(board_pins), (
            f"device names {sorted(device_names)} != board {sorted(board_pins)}"
        )

    def test_directions_valid(self, gpio_config, board_cfg, wire_discovery, gpio_channel, request):
        """GPIO-004: every pin's direction is valid and matches the board YAML.

        Each pin's DIRECTION byte must decode to a defined value (0=output,
        1=input), and -- for every pin the board YAML annotates with a direction
        -- the device's effective direction must equal the YAML "supported"
        direction. A device that reports a different direction than the flashed
        image declares is a config/enumeration defect, not a nominal difference,
        so this asserts rather than warns.
        """
        chip = _gpio_chip_key(wire_discovery, gpio_channel)
        board_pins = _board_pins(board_cfg)
        runner = DeviceRunner(
            board_cfg,
            _SUITE,
            "directions_valid",
            requires=[(_SUITE, "line_count", lambda _pin: chip)],
            request=request,
        )
        for pin in gpio_config.pins:

            def _one(p=pin) -> None:
                assert p.config.direction in tuple(gpio.Direction), (
                    f"invalid direction 0x{p.config.direction:02x}"
                )
                want = board_pins.get(p.name, "").lower()
                if want in ("input", "output"):
                    dev = "output" if p.config.is_output else "input"
                    assert dev == want, f"device {dev!r} != board {want!r}"

            runner.run(pin.name, _one)
        runner.finish()


class TestGpioValue:
    """Value get/set (GPIO-005/006)."""

    def test_get_value_all_pins(
        self, wire_transport, gpio_channel, gpio_config, board_cfg, request
    ):
        """GPIO-005 (sample inputs): every non-LED input pin reports a 0/1 level."""
        inputs = [p for p in gpio_config.pins if not p.config.is_led and not p.config.is_output]
        runner = DeviceRunner(
            board_cfg,
            _SUITE,
            "get_value_all_pins",
            requires=[(_SUITE, "directions_valid")],
            request=request,
            skip="layout has no non-LED input pins to sample",
        )
        for pin in inputs:

            def _one(p=pin) -> None:
                value = gpio.get_value(wire_transport, gpio_channel.ch_id, p.index)
                assert value in (gpio.PinState.LOW, gpio.PinState.HIGH), f"value {value} not 0/1"

            runner.run(pin.name, _one)
        runner.finish()

    def test_drive_all_outputs(self, wire_transport, gpio_channel, gpio_config, board_cfg, request):
        """GPIO-005 (drive outputs): every output pin drives and reads back HIGH/LOW.

        For each non-LED output pin the device exposes, SET_VALUE HIGH then LOW
        and confirm GET_VALUE reflects the level just driven (the pin's own
        latched output state). This functionally exercises the output half of
        GPIO-005 on *every* output line, not just the one wired into a loopback
        pair. Each pin is restored to its configured default in teardown.
        """
        outputs = gpio_config.outputs
        runner = DeviceRunner(
            board_cfg,
            _SUITE,
            "drive_all_outputs",
            requires=[(_SUITE, "directions_valid")],
            request=request,
            skip="layout has no non-LED output pins to drive",
        )
        ch = gpio_channel.ch_id
        for pin in outputs:

            def _one(p=pin) -> None:
                default = gpio.PinState(p.config.default_output & 0x01)
                try:
                    for level in (gpio.PinState.HIGH, gpio.PinState.LOW):
                        gpio.set_value(wire_transport, ch, p.index, level)
                        time.sleep(_LOOPBACK_SETTLE_S)
                        got = gpio.get_value(wire_transport, ch, p.index)
                        assert got == level, f"drove {level}, self-read {got}"
                finally:
                    gpio.set_value(wire_transport, ch, p.index, default)

            runner.run(pin.name, _one)
        runner.finish()

    def test_loopback_set_get(self, wire_transport, gpio_channel, gpio_config, board_cfg, request):
        """GPIO-005 (set): driving a pin is observed on *every* loopback partner.

        Exercises all board ``irq_loopback`` pairs with an output-capable drive
        pin, so every configured path is proven rather than only the first.
        """
        pairs = _all_loopback_pairs(board_cfg, gpio_config)
        drive_by_id = {test_id: drive.name for test_id, drive, _listen in pairs}
        runner = DeviceRunner(
            board_cfg,
            _SUITE,
            "loopback_set_get",
            requires=[(_SUITE, "directions_valid", lambda tid: drive_by_id[tid])],
            request=request,
            skip="no loopback pair with an output-capable drive pin",
        )
        ch = gpio_channel.ch_id
        for test_id, drive, listen in pairs:

            def _one(tid=test_id, drv=drive, lst=listen) -> None:
                pre = gpio.get_value(wire_transport, ch, drv.index)
                try:
                    for level in (gpio.PinState.HIGH, gpio.PinState.LOW):
                        gpio.set_value(wire_transport, ch, drv.index, level)
                        time.sleep(_LOOPBACK_SETTLE_S)
                        got = gpio.get_value(wire_transport, ch, lst.index)
                        assert got == level, f"drove {drv.name}={level}, read {lst.name}={got}"
                finally:
                    gpio.set_value(wire_transport, ch, drv.index, pre)

            runner.run(test_id, _one)
        runner.finish()

    def test_invalid_pin_rejected(self, wire_transport, gpio_channel, gpio_config):
        """GPIO-006: every per-pin op rejects an out-of-range pin index.

        The case names GET_VALUE, SET_VALUE, and GET/SET_IRQ_CONFIG. An
        out-of-range pin references no physical line, so each is safe to issue
        and each must fail with a non-SUCCESS status rather than mutate a real
        pin or desync the link. To prove valid pins are undisturbed (SADD
        GPIO-006 "without changing valid pins"), the level of every non-LED pin
        is snapshotted before the bad ops and re-checked after. The link is
        drained after each rejection so one cannot bleed into the next.
        """
        ch = gpio_channel.ch_id
        bad = gpio_config.npins + 50
        sample = [p for p in gpio_config.pins if not p.config.is_led]
        before = {p.index: gpio.get_value(wire_transport, ch, p.index) for p in sample}
        ops = (
            lambda: gpio.get_value(wire_transport, ch, bad),
            lambda: gpio.set_value(wire_transport, ch, bad, gpio.PinState.LOW),
            lambda: gpio.get_irq_config(wire_transport, ch, bad),
            lambda: gpio.set_irq_config(wire_transport, ch, bad, gpio.IrqType.NONE),
        )
        for call in ops:
            with pytest.raises(proto.LstpStatusError):
                call()
            wire_transport.drain()
        after = {p.index: gpio.get_value(wire_transport, ch, p.index) for p in sample}
        assert after == before, (
            f"invalid-pin ops disturbed valid pins: before={before} after={after}"
        )


class TestGpioConfigFields:
    """Read-back of unsupported/optional pin config fields (GPIO-009/010)."""

    def test_unsupported_strength_reads_zero(self, gpio_config):
        """GPIO-009 (partial): unsupported drive-strength/slew fields read as 0.

        This observes the *default* config only: it confirms the fields are
        absent/zero at rest, but does not attempt a nonzero WRITE_CONFIG to prove
        the device coerces them to 0 or rejects the write (that needs the
        config-write path; see coverage doc GPIO-009). Necessary but not
        sufficient for the full round-trip.
        """
        for pin in gpio_config.pins:
            assert pin.config.output_drive_strength == 0, (
                f"pin {pin.name}: drive_strength {pin.config.output_drive_strength} != 0"
            )
            assert pin.config.slew_rate == 0, (
                f"pin {pin.name}: slew_rate {pin.config.slew_rate} != 0"
            )

    def test_config_read_is_deterministic(self, wire_transport, gpio_channel, gpio_config):
        """Config read stability: re-reading yields identical fields (smoke).

        A robustness smoke check that a second READ_CONFIG returns the same
        debounce/bias fields (no read-side nondeterminism). This is *not* the
        GPIO-010 debounce-mapping requirement -- that is verified by
        :meth:`TestGpioConfigWrite.test_debounce_mapping`, which programs values
        and checks the floor-to-10 ms mapping.
        """
        again = gpio.read_gpio_config(wire_transport, gpio_channel.ch_id)
        assert again.npins == gpio_config.npins
        for a, b in zip(again.pins, gpio_config.pins, strict=True):
            assert a.config.input_debounce_time == b.config.input_debounce_time
            assert a.config.bias_pull_config == b.config.bias_pull_config


def _first_non_led_pin(cfg: gpio.GpioConfig):
    """First non-LED pin (safe to reconfigure), or None."""
    return next((p for p in cfg.pins if not p.config.is_led), None)


class TestGpioConfigWrite:
    """Mutating pin_config WRITE_CONFIG round-trips (GPIO-004/009/010).

    Every test snapshots the whole GPIO config body and restores it via
    :func:`ch0.config_restored`, then re-verifies the restore, so a write that
    the device applies (or mis-applies) never leaks into later tests. Writes go
    through ch0 WRITE_CONFIG as a *minimal single-field offset write*
    (:func:`gpio.write_pin_field`), not a full-body read-modify-write: this hub
    rejects a full config-body write with LSTP_TOO_LARGE and accepts only a very
    small, inconsistent config-write size (finding F12). Each test asserts the
    SADD-correct outcome when the write lands and xfails citing F12 when the hub
    rejects the config write outright.
    """

    def test_direction_change_round_trip(
        self, wire_transport, gpio_channel, gpio_config, board_cfg
    ):
        """GPIO-004: a DIRECTION change is applied, read back, and functionally effective.

        SADD GPIO-004 requires a direction change on writable pins to take
        effect and be observable (READ_CONFIG *and* the pin's actual I/O
        behaviour). The kernel driver keeps direction fixed
        (``lstp_gpio_require_direction``), so this is a wire-only capability.

        Uses a pin that is *not* wired into a loopback pair (so driving it after
        the flip cannot contend with a partner) and prefers a currently-input
        pin so the change is input->output. Spec-correct: the write succeeds, the
        new direction reads back, AND, when flipped to output, the pin can be
        driven HIGH/LOW and self-reads the driven level -- proving the direction
        is functionally effective, not just an echoed config byte. If the device
        accepts the write but does not apply it (finding F12), that is a
        deviation (xfail) rather than a byte-only pass. The original config is
        restored and re-verified in teardown.
        """
        ch = gpio_channel.ch_id
        pin = _isolated_pin(board_cfg, gpio_config)
        if pin is None:
            # No unwired pin: fall back to a read-back-only check on any pin.
            pin = _first_non_led_pin(gpio_config)
            if pin is None:
                pytest.skip("no non-LED pin to reconfigure")
            functional = False
        else:
            functional = True
        new_dir = gpio.Direction.INPUT if pin.config.is_output else gpio.Direction.OUTPUT
        with ch0.config_restored(wire_transport, ch):
            status, _ = gpio.write_pin_field(
                wire_transport, ch, pin.index, "direction", int(new_dir)
            )
            if status != proto.Status.SUCCESS:
                _deviations.xfail(
                    f"finding F12: hub rejected the direction WRITE_CONFIG with "
                    f"{proto.Status(status).name}; SADD GPIO-004 requires the "
                    f"direction change to be applied"
                )
            back = gpio.read_gpio_config(wire_transport, ch)
            got = back.pins[pin.index].config.direction
            if got != int(new_dir):
                _deviations.xfail(
                    f"finding F12: pin {pin.name}: direction write accepted "
                    f"(LSTP_SUCCESS) but not applied (read back {got}, wrote "
                    f"{int(new_dir)})"
                )
            assert got == int(new_dir)
            # Functional proof the new direction is effective on an unwired pin.
            if functional and new_dir == gpio.Direction.OUTPUT:
                for level in (gpio.PinState.HIGH, gpio.PinState.LOW):
                    gpio.set_value(wire_transport, ch, pin.index, level)
                    time.sleep(_LOOPBACK_SETTLE_S)
                    lvl = gpio.get_value(wire_transport, ch, pin.index)
                    if lvl != level:
                        _deviations.xfail(
                            f"finding F12: pin {pin.name}: flipped to OUTPUT but driving "
                            f"{level} self-reads {lvl} (direction not functionally effective)"
                        )
            elif functional and new_dir == gpio.Direction.INPUT:
                lvl = gpio.get_value(wire_transport, ch, pin.index)
                assert lvl in (gpio.PinState.LOW, gpio.PinState.HIGH), (
                    f"pin {pin.name}: flipped to INPUT but GET_VALUE returned {lvl}"
                )
        # Restore must have put the original direction back.
        after = gpio.read_gpio_config(wire_transport, ch)
        assert after.pins[pin.index].config.direction == pin.config.direction

    def test_invalid_direction_rejected(self, wire_transport, gpio_channel, gpio_config):
        """GPIO-004/CFG-002: an out-of-range DIRECTION value must be rejected.

        Direction is defined as 0 (output) or 1 (input); a value like 0x07 is
        invalid and SADD requires WRITE_CONFIG to reject it (LSTP_NOT_SUPP /
        LSTP_ERROR). A clean value-level rejection passes. If the hub instead
        accepts the invalid value (LSTP_SUCCESS) that is finding F12 (config
        writes not validated) and xfails; if it rejects *every* config write
        indiscriminately with LSTP_TOO_LARGE (also F12), value-level validation
        cannot be demonstrated and the test likewise xfails rather than claiming
        a pass it did not earn.
        """
        pin = _first_non_led_pin(gpio_config)
        if pin is None:
            pytest.skip("no non-LED pin to reconfigure")
        with ch0.config_restored(wire_transport, gpio_channel.ch_id):
            status, _ = gpio.write_pin_field(
                wire_transport, gpio_channel.ch_id, pin.index, "direction", 0x07
            )
            if status == proto.Status.SUCCESS:
                _deviations.xfail(
                    "finding F12: invalid GPIO direction 0x07 accepted with "
                    "LSTP_SUCCESS; SADD requires rejection"
                )
            if status == proto.Status.TOO_LARGE:
                _deviations.xfail(
                    "finding F12: hub rejects every config-body write with "
                    "LSTP_TOO_LARGE, so value-level rejection of an invalid "
                    "direction cannot be demonstrated"
                )
            assert status in (proto.Status.NOT_SUPP, proto.Status.ERROR), (
                f"invalid direction -> unexpected status {proto.Status(status).name}"
            )

    @pytest.mark.parametrize("field", ["output_drive_strength", "slew_rate", "bias_pull_strength"])
    def test_unsupported_strength_reject_or_zero(
        self, wire_transport, gpio_channel, gpio_config, field
    ):
        """GPIO-009: a nonzero write to an unsupported field rejects OR reads 0.

        SADD GPIO-009 accepts either SADD-compliant behaviour for analog
        pin-drive fields a target does not implement (drive strength, slew rate,
        bias-pull strength): WRITE_CONFIG rejects the unsupported value, or it is
        accepted and the field coerces to 0 on read-back. This hub does neither
        -- it accepts the write and reads the value back verbatim (e.g. 255),
        advertising a capability it does not have (finding F12: config writes are
        not validated / not coerced). The spec-correct assertion is kept and
        xfails on that deviation, for each of the three fields.
        """
        pin = _first_non_led_pin(gpio_config)
        if pin is None:
            pytest.skip("no non-LED pin to reconfigure")
        with ch0.config_restored(wire_transport, gpio_channel.ch_id):
            status, _ = gpio.write_pin_field(
                wire_transport, gpio_channel.ch_id, pin.index, field, 0x00FF
            )
            if status in (proto.Status.NOT_SUPP, proto.Status.ERROR):
                return  # value-level rejection -> SADD-compliant
            if status == proto.Status.TOO_LARGE:
                _deviations.xfail(
                    f"finding F12: hub rejects the {field} config write with "
                    f"LSTP_TOO_LARGE regardless of value; cannot demonstrate the "
                    f"SADD GPIO-009 reject-or-coerce-to-0 behaviour"
                )
            assert status == proto.Status.SUCCESS, (
                f"{field} write -> unexpected status {proto.Status(status).name}"
            )
            back = gpio.read_gpio_config(wire_transport, gpio_channel.ch_id)
            got = getattr(back.pins[pin.index].config, field)
            if got != 0:
                _deviations.xfail(
                    f"finding F12: unsupported {field} accepted and read back "
                    f"{got} (SADD GPIO-009 requires reject or read-back 0)"
                )
            assert got == 0

    def test_debounce_mapping(self, wire_transport, gpio_channel, gpio_config):
        """GPIO-010: debounce programs to disabled / 10 ms / floor-to-10 ms.

        SADD GPIO-010 requires: 0 -> disabled (reads 0); a value <= 10000 us ->
        the 10 ms bucket; a value > 10000 us -> floored to the nearest 10 ms.
        This programs 0, 5000, and 25000 us on an input-capable pin and checks
        the mapped read-back. If the hub stores the raw value unchanged (no
        mapping), that is a deviation (xfail, finding F12) rather than a silent
        pass.
        """
        pin = next(
            (p for p in gpio_config.pins if not p.config.is_led and not p.config.is_output), None
        )
        if pin is None:
            pin = _first_non_led_pin(gpio_config)
        if pin is None:
            pytest.skip("no non-LED pin to reconfigure")
        expect = {0: 0, 5000: 10000, 25000: 20000}
        with ch0.config_restored(wire_transport, gpio_channel.ch_id):
            for raw, mapped in expect.items():
                status, _ = gpio.write_pin_field(
                    wire_transport, gpio_channel.ch_id, pin.index, "input_debounce_time", raw
                )
                if status != proto.Status.SUCCESS:
                    _deviations.xfail(
                        f"finding F12: hub rejected the debounce WRITE_CONFIG with "
                        f"{proto.Status(status).name}; SADD GPIO-010 requires the "
                        f"debounce mapping to be programmable"
                    )
                back = gpio.read_gpio_config(wire_transport, gpio_channel.ch_id)
                got = back.pins[pin.index].config.input_debounce_time
                if got == raw and raw != mapped:
                    _deviations.xfail(
                        f"finding F12: debounce {raw} us stored raw (no "
                        f"{mapped} us mapping); SADD requires floor-to-10 ms"
                    )
                assert got == mapped, f"debounce {raw} us -> read back {got} (expected {mapped})"


class TestGpioIrq:
    """IRQ config round-trip and loopback events (GPIO-013/014)."""

    @pytest.fixture(autouse=True)
    def _irq_probe_allowed(self):
        """Refuse to program an IRQ on a part where doing so hangs the firmware.

        Guards the whole class rather than one test: every test here programs an
        IRQ, and on a part that never answers the command the link stays dead for
        the remainder of the session, so a single probe takes the entire run with
        it. Targets that do not declare the deviation still probe normally, which
        is what proves a fix.
        """
        _deviations.unsafe_to_probe(
            "E4131-10",
            "SET_IRQ_CONFIG aimed at the input pin stops the LSTP link: no "
            "response-flagged frame arrives within the 1 s timeout, every later "
            "exchange times out, and the state survives repeated USB resets, so "
            "recovery needs a power cycle. Which trigger value does it, and "
            "whether the device goes silent or drowns the link in unsolicited "
            "IRQ_EVENTs, is not yet isolated (the same command answers a clean "
            "NOT_SUPP on an LED output pin)",
        )

    def test_irq_config_roundtrip(self, wire_transport, gpio_channel, gpio_config):
        """GPIO-013: SET/GET_IRQ_CONFIG round-trips every supported trigger type.

        Targets an **input** pin (interrupts belong on inputs; falls back to the
        first non-LED pin only if the layout has no input). Walks all
        :class:`gpio.IrqType` values (rising / falling / both / high / low /
        none) and asserts each one reads back exactly as written -- so the write
        is proven to take effect for the whole enum, not just one value. A type
        the image rejects with NOT_SUPP is recorded and skipped individually.
        If none is accepted, the whole test skips citing finding F7. The original
        config is restored best-effort in teardown.
        """
        non_led = [p for p in gpio_config.pins if not p.config.is_led]
        if not non_led:
            pytest.skip("no non-LED pin for IRQ config")
        # Prefer an input pin; interrupts on an output-only pin are meaningless.
        pin = next((p for p in non_led if not p.config.is_output), non_led[0])
        ch = gpio_channel.ch_id
        try:
            original = gpio.get_irq_config(wire_transport, ch, pin.index)
        except proto.LstpStatusError as e:
            pytest.skip(f"GPIO does not support GET_IRQ_CONFIG: {e}")

        # Exercise a changed value first, then cycle the rest -- ordering the
        # non-original types ahead of the original guarantees at least one real
        # transition rather than a possible NONE->NONE no-op.
        types = sorted(gpio.IrqType, key=lambda t: t == original)
        get_req = struct.pack("<H", pin.index & 0xFFFF)
        accepted = 0
        try:
            for irq_type in types:
                set_req = struct.pack("<HB", pin.index & 0xFFFF, int(irq_type) & 0xFF)
                status, _ = _irq_config_request(
                    wire_transport, ch, gpio.GpioCmd.SET_IRQ_CONFIG, set_req
                )
                if status != proto.Status.SUCCESS:
                    continue  # this type unsupported; try the others
                accepted += 1
                status, body = _irq_config_request(
                    wire_transport, ch, gpio.GpioCmd.GET_IRQ_CONFIG, get_req
                )
                assert status == proto.Status.SUCCESS and body, (
                    f"pin {pin.name}: GET_IRQ_CONFIG failed after setting {irq_type.name}"
                )
                assert body[0] == int(irq_type), (
                    f"pin {pin.name}: IRQ config readback {body[0]} != {irq_type.name} just set"
                )
                # Disarm before the next type so a level-trigger event storm does
                # not bleed into the following iteration.
                _irq_config_request(
                    wire_transport,
                    ch,
                    gpio.GpioCmd.SET_IRQ_CONFIG,
                    struct.pack("<HB", pin.index & 0xFFFF, int(gpio.IrqType.NONE)),
                )
            if accepted == 0:
                _deviations.xfail(
                    f"finding F7: SET_IRQ_CONFIG is refused for every trigger type "
                    f"on {pin.name}, so GPIO-013 cannot be satisfied at all"
                )
        finally:
            try:
                _irq_config_request(
                    wire_transport,
                    ch,
                    gpio.GpioCmd.SET_IRQ_CONFIG,
                    struct.pack("<HB", pin.index & 0xFFFF, int(original) & 0xFF),
                )
            except proto.LstpProtocolError:
                pass
            wire_transport.drain()

    @pytest.mark.parametrize("irq_name", ["RISING", "FALLING", "BOTH", "HIGH", "LOW"])
    def test_irq_loopback_event(
        self, wire_transport, gpio_channel, gpio_config, board_cfg, irq_name
    ):
        """GPIO-013: each IRQ trigger type raises the expected event under stimulus.

        SADD GPIO-013 requires configuring rising / falling / both / high / low
        triggers and verifying an IRQ_EVENT for the right pin and level when the
        line is stimulated. Parametrized over every trigger type and run against
        every configured board loopback pair, this drives the real edge/level via
        the loopback jumper and asserts one matching IRQ_EVENT.

        Level triggers (HIGH/LOW) are armed while the line sits at the *inactive*
        level (so arming does not immediately storm), then the active level is
        driven; the storm-safe :func:`_irq_config_request` is used to arm/disarm
        so queued events never desync the SET response. A firmware that rejects
        SET_IRQ_CONFIG for every pair skips citing finding F7.
        """
        irq_type = gpio.IrqType[irq_name]
        pairs = _all_loopback_pairs(board_cfg, gpio_config)
        if not pairs:
            pytest.skip("no loopback pair with an output-capable drive pin")

        runnable = [
            (test_id, drive, listen)
            for test_id, drive, listen in pairs
            if has_passed(board_cfg, _SUITE, test_id, "loopback_set_get")
        ]
        if not runnable:
            pytest.skip("loopback_set_get did not pass")

        ch = gpio_channel.ch_id
        if irq_type in (gpio.IrqType.RISING, gpio.IrqType.BOTH, gpio.IrqType.HIGH):
            start, stim, want = gpio.PinState.LOW, gpio.PinState.HIGH, gpio.PinState.HIGH
        else:  # FALLING, LOW
            start, stim, want = gpio.PinState.HIGH, gpio.PinState.LOW, gpio.PinState.LOW

        armed = 0
        for _test_id, drive, listen in runnable:
            try:
                prev = gpio.get_irq_config(wire_transport, ch, listen.index)
            except proto.LstpStatusError as e:
                pytest.skip(f"GPIO does not support GET_IRQ_CONFIG: {e}")
            set_req = struct.pack("<HB", listen.index & 0xFFFF, int(irq_type) & 0xFF)
            try:
                gpio.set_value(wire_transport, ch, drive.index, start)
                time.sleep(_LOOPBACK_SETTLE_S)
                status, _ = _irq_config_request(
                    wire_transport, ch, gpio.GpioCmd.SET_IRQ_CONFIG, set_req
                )
                if status != proto.Status.SUCCESS:
                    continue
                armed += 1
                wire_transport.drain()
                gpio.set_value(wire_transport, ch, drive.index, stim)
                event = gpio.read_irq_event(wire_transport, ch_id=ch, timeout_ms=1500)
                assert event is not None, f"no IRQ event after {start.name}->{stim.name}"
                pin, value = event
                assert pin == listen.index, f"IRQ on pin {pin}, expected {listen.index}"
                assert value == want, f"event level {value}, expected {want}"
            finally:
                disarm = struct.pack("<HB", listen.index & 0xFFFF, int(gpio.IrqType.NONE))
                _irq_config_request(wire_transport, ch, gpio.GpioCmd.SET_IRQ_CONFIG, disarm)
                restore = struct.pack("<HB", listen.index & 0xFFFF, int(prev) & 0xFF)
                _irq_config_request(wire_transport, ch, gpio.GpioCmd.SET_IRQ_CONFIG, restore)
                gpio.set_value(wire_transport, ch, drive.index, gpio.PinState.LOW)
                wire_transport.drain()

        if armed == 0:
            _deviations.xfail(
                f"finding F7: SET_IRQ_CONFIG({irq_name}) is refused on every "
                "loopback pair, so no trigger can be armed to raise an event"
            )

    def test_irq_during_command(self, gpio_channel, gpio_config, board_cfg, wire_mux):
        """GPIO-014 / MGMT-010 (FULL): IRQ events and solicited reads coexist.

        Fixture order matters: ``gpio_config`` does blocking reads on the raw
        transport and must resolve *before* ``wire_mux`` starts its background
        reader (which then owns bulk-IN), so it is listed last.

        With the loopback jumper installed, this drives *real edges* on the
        listen pin **while solicited GET_VALUE commands are in flight on the
        same GPIO channel**, using the channel mux so unsolicited IRQ events
        (bit 7 = 0) and command responses (bit 7 = 1) are demultiplexed by
        direction bit rather than drained between toggles. It asserts:

        * every concurrent solicited read returns a well-formed 1-bit value --
          an IRQ event is never mis-delivered as a command response; and
        * the concurrent edges are observed as unsolicited IRQ events carrying
          the *listen* pin index and a 0/1 level.

        That is a genuine event<->command correlation (MGMT-010: an unsolicited
        event coexists with a solicited response), not the earlier drain-in-
        between approximation. Skips without a loopback pair, or on firmware
        that rejects SET_IRQ_CONFIG (finding F7). Restores the IRQ config and
        drives the pin low in teardown.
        """
        pair = _usable_loopback(board_cfg, gpio_config)
        if pair is None:
            pytest.skip("no loopback pair with an output-capable drive pin")
        _test_id, drive, listen = pair
        ch = gpio_channel.ch_id

        try:
            prev = gpio.get_irq_config(wire_mux, ch, listen.index)
        except proto.LstpStatusError as e:
            pytest.skip(f"GPIO does not support GET_IRQ_CONFIG: {e}")

        edges = 10
        read_errors: list[str] = []
        toggler_error: list[str] = []

        def toggler() -> None:
            try:
                for i in range(edges):
                    level = gpio.PinState.HIGH if i % 2 == 0 else gpio.PinState.LOW
                    gpio.set_value(wire_mux, ch, drive.index, level)
                    time.sleep(0.02)
            except Exception as exc:  # noqa: BLE001 - surface to the main thread
                toggler_error.append(repr(exc))

        drive_pre = gpio.get_value(wire_mux, ch, drive.index)
        try:
            gpio.set_value(wire_mux, ch, drive.index, gpio.PinState.LOW)
            try:
                gpio.set_irq_config(wire_mux, ch, listen.index, gpio.IrqType.BOTH)
            except proto.LstpStatusError as e:
                _deviations.xfail(f"finding F7: SET_IRQ_CONFIG is refused: {e}")

            th = threading.Thread(target=toggler, name="gpio-toggler")
            th.start()
            # Concurrently issue solicited reads on the same channel; each must
            # return a valid level while edges (and their IRQ events) fly.
            reads = 0
            while th.is_alive() or reads < 10:
                try:
                    val = gpio.get_value(wire_mux, ch, drive.index)
                except Exception as exc:  # noqa: BLE001
                    read_errors.append(repr(exc))
                    break
                if val not in (gpio.PinState.LOW, gpio.PinState.HIGH):
                    read_errors.append(f"solicited read returned {val!r}")
                    break
                reads += 1
                if reads > 500:  # safety bound; toggler should finish well before
                    break
            th.join(timeout=5.0)
            assert not th.is_alive(), (
                "gpio-toggler thread did not exit within 5s; a stuck background "
                "writer would keep driving the pin / using the mux after the test"
            )

            assert not toggler_error, f"toggler thread failed: {toggler_error}"
            assert not read_errors, f"solicited reads corrupted under IRQ load: {read_errors}"
            assert reads >= 10, f"expected >=10 solicited reads, got {reads}"

            # Disarm so the event stream stops, then confirm real IRQ events for
            # the listen pin were captured concurrently with those reads.
            gpio.set_irq_config(wire_mux, ch, listen.index, gpio.IrqType.NONE)
            events = 0
            while True:
                ev = wire_mux.read_event(ch, timeout_ms=300)
                if ev is None:
                    break
                hdr, body = ev
                assert hdr.code == gpio.GpioCmd.IRQ_EVENT, (
                    f"unsolicited frame cmd 0x{hdr.code:02x} != IRQ_EVENT"
                )
                pin, value = gpio.parse_irq_event(body)
                assert pin == listen.index, f"IRQ on pin {pin}, expected {listen.index}"
                assert value in (gpio.PinState.LOW, gpio.PinState.HIGH)
                events += 1
            assert events > 0, "no IRQ events captured concurrently with commands"
        finally:
            # Restore the IRQ config and the drive level independently: sharing
            # one try means a failed IRQ disarm skips the pin restore, leaking
            # the toggler's last value into the tests that follow.
            try:
                gpio.set_irq_config(wire_mux, ch, listen.index, prev)
            except (proto.LstpStatusError, proto.LstpProtocolError):
                pass
            try:
                gpio.set_value(wire_mux, ch, drive.index, drive_pre)
            except (proto.LstpStatusError, proto.LstpProtocolError):
                pass


class TestGpioLed:
    """LED pattern support policy (GPIO-015)."""

    def test_led_pattern_unsupported(self, wire_transport, gpio_channel, gpio_config):
        """GPIO-015: SET_LED_PATTERN on a non-LED pin is rejected, no side effects.

        SADD GPIO-015 requires the reject (LSTP_NOT_SUPP/LSTP_ERROR) *and* no
        unrelated GPIO state changes. The level of every non-LED pin is
        snapshotted before and re-checked after the rejected command.
        """
        non_led = [p for p in gpio_config.pins if not p.config.is_led]
        if not non_led:
            pytest.skip("all pins are LEDs; nothing to reject")
        ch = gpio_channel.ch_id
        before = {p.index: gpio.get_value(wire_transport, ch, p.index) for p in non_led}
        pin = non_led[0]
        payload = gpio.pack_led_pattern(pin.index, repeats=1, steps=[(0, 1)])
        status, _ = wire_transport.request(
            ch, gpio.GpioCmd.SET_LED_PATTERN, payload, raise_on_error=False
        )
        assert status != proto.Status.SUCCESS, f"SET_LED_PATTERN accepted on non-LED pin {pin.name}"
        wire_transport.drain()
        after = {p.index: gpio.get_value(wire_transport, ch, p.index) for p in non_led}
        assert after == before, (
            f"rejected SET_LED_PATTERN changed GPIO state: before={before} after={after}"
        )


class TestGpioReset:
    """GPIO behavior across resets (GPIO-016/017)."""

    @pytest.mark.slow
    def test_usb_reset_persistence(self, wire_transport, wire_discovery, gpio_channel, gpio_config):
        """GPIO-016: a driven output level survives a USB (bus) reset.

        A USB port reset re-enumerates the device but does not power-cycle the
        GPIO silicon, so a latched output level must be retained across it while
        the LSTP interface comes back and re-claims cleanly. The test drives a
        *non-default* level on an output-capable pin, confirms it took, resets
        the port + re-claims, then asserts both (a) the same channel set
        re-enumerates and (b) the pin still reads the driven level. Verified on
        ehub (PF1: driven high survives the reset). Restores the pin to its
        default in teardown; skips when the layout has no output-capable
        non-LED pin.
        """
        from ops import ch0

        outs = gpio_config.outputs
        if not outs:
            pytest.skip("no output-capable non-LED pin to drive")
        pin = outs[0]
        ch = gpio_channel.ch_id
        default = gpio.PinState(pin.config.default_output & 0x01)
        driven = gpio.PinState.LOW if default == gpio.PinState.HIGH else gpio.PinState.HIGH
        before = [(c.ch_id, c.ch_type) for c in wire_discovery.channels]
        try:
            gpio.set_value(wire_transport, ch, pin.index, driven)
            assert gpio.get_value(wire_transport, ch, pin.index) == driven, (
                f"pin {pin.name} did not take the driven level {driven} before reset"
            )

            wire_transport.reset_and_reclaim()

            after = ch0.discover(wire_transport)
            assert [(c.ch_id, c.ch_type) for c in after.channels] == before, (
                "channel set changed across a USB reset"
            )
            assert gpio.get_value(wire_transport, ch, pin.index) == driven, (
                f"pin {pin.name} lost its driven level {driven} across a USB reset"
            )
        finally:
            try:
                gpio.set_value(wire_transport, ch, pin.index, default)
            except proto.LstpStatusError:
                pass
            wire_transport.drain()

    @pytest.mark.destructive
    def test_soft_reset_defaults(
        self,
        wire_transport,
        wire_discovery,
        gpio_channel,
        gpio_config,
        mmio_channel,
        allow_destructive,
    ):
        """GPIO-017: an in-band device (soft) reset returns GPIO pins to defaults.

        SADD 8.9 defines the reset trigger as an MMIO WRITE with a *zero-length
        data payload* (no silicon register-map input needed): per SADD 4.7.2 the
        4-byte offset is mandatory and N data bytes are inferred from the header
        length, so N = 0 gives a header + offset(4) request. The device acks
        header-only, waits ~10 ms, then resets and the whole USB tree
        re-enumerates. Unlike a bus reset (GPIO-016, where a driven level
        persists), a device reset re-initializes the GPIO block, so a pin driven
        to a *non-default* level must read back at its configured default
        afterwards.

        Drives an output-capable, non-LED, non-persist pin to the opposite of
        its default, confirms it took, fires the device reset, waits for
        re-enumeration and re-claims, then re-discovers and asserts (a) the same
        channel set re-enumerates and (b) the pin is back at its default.
        Destructive (re-enumerates the whole tree); gated behind
        --allow-destructive. Skips when the layout has no suitable pin.
        """
        # A pin flagged output_persist_state is designed to retain its level
        # across a reset, so it would (correctly) not return to default -- pick
        # one that does not persist for the defaults check.
        cands = [p for p in gpio_config.outputs if not p.config.output_persist_state]
        if not cands:
            pytest.skip("no output-capable, non-LED, non-persist pin to drive")
        pin = cands[0]
        ch = gpio_channel.ch_id
        default = gpio.PinState(pin.config.default_output & 0x01)
        driven = gpio.PinState.LOW if default == gpio.PinState.HIGH else gpio.PinState.HIGH
        before = [(c.ch_id, c.ch_type) for c in wire_discovery.channels]

        try:
            gpio.set_value(wire_transport, ch, pin.index, driven)
            assert gpio.get_value(wire_transport, ch, pin.index) == driven, (
                f"pin {pin.name} did not take the driven level {driven} before reset"
            )

            status = wire_transport.device_reset_and_reclaim(mmio_channel.ch_id)
            # On targets affected by F20, every encoding of the zero-data WRITE
            # returns LSTP_NOT_SUPP -- header
            # length 4 with the offset (the SADD 4.7.2 / driver shape), length 0
            # with the offset still present, and length 0 with no offset at all.
            # So the request encoding is not the cause: this firmware simply does
            # not implement the SADD 8.9 in-band reset (MMIO writes are rejected
            # outright, read-only MMIO cf. F3; tracked as F20). Keep the
            # spec-correct assertion and xfail so a firmware that implements 8.9
            # flips this green.
            if status == proto.Status.NOT_SUPP:
                _deviations.xfail(
                    "finding F20: SADD 8.9 device reset returns LSTP_NOT_SUPP for every "
                    "encoding of the zero-data MMIO WRITE (header length 0/4, "
                    "offset present or absent) on this hub; MMIO writes are "
                    "unsupported (read-only MMIO, cf. F3), so a soft reset "
                    "cannot be triggered in-band and GPIO defaults "
                    "cannot be verified over LSTP"
                )
            assert status == proto.Status.SUCCESS, (
                f"device-reset ack -> {proto.Status(status).name} (expected SUCCESS)"
            )

            after = ch0.discover(wire_transport)
            assert [(c.ch_id, c.ch_type) for c in after.channels] == before, (
                "channel set changed across a device reset"
            )
            val = gpio.get_value(wire_transport, ch, pin.index)
            assert val == default, (
                f"pin {pin.name} did not return to default {default} after a device "
                f"reset (read {val}); SADD 8.9/GPIO-017 require a soft reset to "
                "restore GPIO defaults"
            )
        finally:
            # Restore the driven pin. After a real reset it is already back at
            # default (and the handle is fresh); after a rejected reset the
            # device never changed, so undo our mutation explicitly.
            try:
                gpio.set_value(wire_transport, ch, pin.index, default)
            except proto.LstpStatusError:
                pass
            wire_transport.drain()
