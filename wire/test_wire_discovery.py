# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Phase 1 end-to-end slice: claim the interface over libusb and enumerate the
# device via ch0 READ_CONFIG, entirely bypassing the kernel driver. Proves the
# claim/detach lifecycle, the transport, and the protocol/ops stack against a
# real device. Deeper functional-over-wire suites (gpio/i2c/uart/spi) build on
# this in later phases.

from __future__ import annotations

import warnings

import pytest

import lstp_proto as proto
from ops import ch0

pytestmark = pytest.mark.transport("libusb")


# init-list key -> channel type it should enumerate as.
_NAME_TYPE_KEYS = {
    "spi": proto.ChannelType.SPI,
    "gpio": proto.ChannelType.GPIO,
    "i2c": proto.ChannelType.I2C,
    "uart": proto.ChannelType.UART,
    "ipmi": proto.ChannelType.IPMI,
    "mmio": proto.ChannelType.MMIO,
}

# Fallback tag per channel type, used only when a channel reports an empty raw
# name (the enumerated name then falls back to "<intf>_<TAG>_CH<id>").
_CH_TYPE_TAGS = {
    proto.ChannelType.SPI: "SPI",
    proto.ChannelType.GPIO: "GPIO",
    proto.ChannelType.I2C: "I2C",
    proto.ChannelType.UART: "UART",
    proto.ChannelType.IPMI: "IPMI",
    proto.ChannelType.MMIO: "MMIO",
}


def _display_name(intf_name: str, ch) -> str:
    """Promote a raw ch0 channel to its enumerated ``<intf>_<ch>`` name.

    The board YAMLs list the enumerated channel names (``<intf>_<ch>``, or
    ``<intf>_<TAG>_CH<id>`` when the firmware name is empty), while ch0 reports
    the raw firmware name; build the same form here so the wire suite can
    consume the shared board defs.
    """
    if ch.name:
        return f"{intf_name}_{ch.name}"
    tag = _CH_TYPE_TAGS.get(ch.ch_type, "UNKNOWN")
    return f"{intf_name}_{tag}_CH{ch.ch_id}"


def _expected_name_types(board_cfg: dict) -> dict[str, proto.ChannelType | None]:
    init = board_cfg.get("init", {})
    out: dict[str, proto.ChannelType | None] = {}
    for key, ch_type in _NAME_TYPE_KEYS.items():
        for name in init.get(key, []):
            out[name] = ch_type
    return out


class TestWireDiscovery:
    """Claim + ch0 enumeration over libusb (driver detached)."""

    def test_claim_and_endpoints(self, wire_transport):
        """DISC-003: USB descriptor binding + exactly one bulk IN/OUT within size bounds.

        Re-asserts the LSTP interface descriptor triple (class 0xFF / subclass
        0x3F / protocol == LSTP_VERSION) in-test rather than only trusting the
        interface matcher that keyed the claim, asserts the interface exposes
        *exactly one* bulk-IN and *one* bulk-OUT endpoint (the LSTP transport
        contract -- the matcher merely takes the first of each), and checks both
        advertise a legal max-packet size.
        """
        assert wire_transport.intf_class == proto.USB_INTF_CLASS
        assert wire_transport.intf_subclass == proto.USB_INTF_SUBCLASS
        assert wire_transport.intf_protocol == proto.USB_INTF_PROTOCOL
        assert wire_transport.bulk_in_count == 1, (
            f"expected exactly one bulk-IN endpoint, found {wire_transport.bulk_in_count}"
        )
        assert wire_transport.bulk_out_count == 1, (
            f"expected exactly one bulk-OUT endpoint, found {wire_transport.bulk_out_count}"
        )
        assert proto.USB_EP_MIN_SIZE <= wire_transport.bulk_tx_size <= proto.USB_EP_MAX_SIZE
        assert proto.USB_EP_MIN_SIZE <= wire_transport.bulk_rx_size <= proto.USB_EP_MAX_SIZE

    def test_lstp_version(self, wire_discovery):
        """ch0 reports the expected LSTP protocol version."""
        assert wire_discovery.lstp_version == proto.LSTP_VERSION

    def test_mgmt_read_payload_length(self, wire_transport):
        """DISC-004: the management READ_CONFIG response's length field is exact.

        The management config read carries a header payload-length field; assert
        it equals the bytes actually delivered (no truncation, no padding) and is
        large enough to cover the descriptor head plus the ch0 config, then that
        the declared span parses into a self-consistent ch0 config. This closes
        the "payload length field not asserted" gap on the descriptor read.
        """
        length = ch0.max_config_len(wire_transport)
        req = proto.pack_ch0_read_req(0, 0, length)
        wire_transport.drain(timeout_ms=50)
        wire_transport.send_raw(proto.build_request(0, proto.Ch0Cmd.READ_CONFIG, req))
        frame = wire_transport.recv_raw()
        hdr = proto.parse_header(frame)
        # Some firmware rejects the explicit per-packet max; fall back to the
        # documented deprecated length=0 form, exactly as ops.ch0.read_config does.
        if not (hdr.is_response and hdr.code == proto.Status.SUCCESS):
            req = proto.pack_ch0_read_req(0, 0, proto.DEPRECATED_READ_CONFIG_MAX)
            wire_transport.drain(timeout_ms=50)
            wire_transport.send_raw(proto.build_request(0, proto.Ch0Cmd.READ_CONFIG, req))
            frame = wire_transport.recv_raw()
            hdr = proto.parse_header(frame)

        assert hdr.is_response, "management READ_CONFIG did not return a response frame"
        assert hdr.code == proto.Status.SUCCESS, (
            f"management READ_CONFIG -> {proto.Status(hdr.code).name}"
        )
        body = frame[proto.HEADER_SIZE :]
        assert hdr.length == len(body), (
            f"declared payload length {hdr.length} != delivered {len(body)} bytes"
        )
        min_len = proto.CH0_READ_RESP_HEAD_SIZE + proto.CH0_CONFIG_SIZE
        assert hdr.length >= min_len, (
            f"declared payload length {hdr.length} < mgmt head+config {min_len}"
        )
        cfg = proto.parse_ch0_config(body[proto.CH0_READ_RESP_HEAD_SIZE :])
        assert cfg.lstp_version == proto.LSTP_VERSION
        assert 1 <= cfg.num_channels < proto.MAX_CHANNELS

    def test_interface_name(self, wire_discovery, board_cfg):
        """ch0 descriptor name matches the board's device_name.

        Compared case-insensitively (device_name casing is not significant).
        """
        expected = str(board_cfg.get("device_name") or "")
        assert wire_discovery.intf_name.casefold() == expected.casefold(), (
            f"ch0 interface name {wire_discovery.intf_name!r} != board device_name {expected!r}"
        )

    def test_channel_count(self, wire_discovery, board_cfg):
        """num_channels (excludes ch0) matches the board's expected channels."""
        assert 1 <= wire_discovery.num_channels < proto.MAX_CHANNELS
        assert wire_discovery.num_channels == len(wire_discovery.channels)

        expected = _expected_name_types(board_cfg)
        if expected:
            assert wire_discovery.num_channels == len(expected), (
                f"device reports {wire_discovery.num_channels} channels; "
                f"board expects {len(expected)} ({sorted(expected)})"
            )

    def test_channel_names_and_types(self, wire_discovery, board_cfg):
        """Every enumerated channel matches the board's expected name+type.

        Board names are in ``<intf>_<ch>`` form; the raw ch0 name is promoted
        via _display_name() before matching.
        """
        expected = _expected_name_types(board_cfg)
        if not expected:
            pytest.skip("board defines no expected channels")

        intf = wire_discovery.intf_name
        discovered = {_display_name(intf, ch): ch for ch in wire_discovery.channels}
        problems: list[str] = []

        for ch in wire_discovery.channels:
            name = _display_name(intf, ch)
            if name not in expected:
                problems.append(
                    f"ch {ch.ch_id} ({name}): not in board expected set {sorted(expected)}"
                )
                continue
            exp_type = expected[name]
            if exp_type is not None and ch.ch_type != exp_type:
                problems.append(
                    f"ch {ch.ch_id} ({name}): type {ch.type_name} != expected {exp_type.name}"
                )

        for name in expected:
            if name not in discovered:
                problems.append(f"expected channel {name!r} not enumerated")

        assert not problems, "Wire discovery mismatches:\n  " + "\n  ".join(problems)

    def test_effective_config_matches_board(self, wire_transport, wire_discovery, board_cfg):
        """DISC-004 / CFG-001 (single image): decoded per-channel config == board YAML.

        Beyond names+types, this reads each subsystem channel's *effective*
        config body and decodes it, asserting it matches the board YAML's
        "supported" description of the flashed image (rather than only the
        device's self-report):

        * GPIO -- every YAML-annotated pin's name maps to the declared line
          offset and the pin's DIRECTION equals the YAML direction;
        * UART -- the decoded line speed equals the YAML ``baud``.

        This is the golden read-only half of CFG-001 ("READ_CONFIG returns the
        exact effective layout") on the single image the rig carries; the full
        NVPOR layout matrix needs alternate firmware (Tier 8). It is read-only,
        so it is immune to the F12 write-echo caveat.
        """
        from ops import gpio, uart

        problems: list[str] = []
        checked = 0

        # GPIO: offset->name and per-pin direction vs YAML gpio.devices.
        gpio_dev = (board_cfg.get("gpio") or {}).get("devices") or {}
        want_pins: dict[int, tuple[str, str]] = {}
        for _label, lines in gpio_dev.items():
            for off, spec in (lines or {}).items():
                if isinstance(spec, (list, tuple)) and spec:
                    want_pins[int(off)] = (
                        str(spec[0]),
                        (str(spec[1]).lower() if len(spec) > 1 else ""),
                    )
            break  # compare against the first configured GPIO chip
        if want_pins:
            gch = next(
                (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.GPIO), None
            )
            if gch is not None:
                cfg = gpio.read_gpio_config(wire_transport, gch.ch_id)
                checked += 1
                by_index = {p.index: p for p in cfg.pins}
                for off, (name, want_dir) in sorted(want_pins.items()):
                    pin = by_index.get(off)
                    if pin is None:
                        problems.append(f"GPIO offset {off}: no such pin on device")
                        continue
                    if pin.name != name:
                        problems.append(f"GPIO offset {off}: name {pin.name!r} != board {name!r}")
                    if want_dir in ("input", "output"):
                        dev_dir = "output" if pin.config.is_output else "input"
                        if dev_dir != want_dir:
                            problems.append(
                                f"GPIO {name}: direction {dev_dir!r} != board {want_dir!r}"
                            )

        # UART: decoded speed vs YAML baud.
        uart_dev = (board_cfg.get("uart") or {}).get("devices") or {}
        want_baud = None
        for _name, spec in uart_dev.items():
            if isinstance(spec, dict) and spec.get("baud") is not None:
                want_baud = int(spec["baud"])
            break
        if want_baud is not None:
            uch = next(
                (c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.UART), None
            )
            if uch is not None:
                cfg = uart.read_config(wire_transport, uch.ch_id)
                checked += 1
                if cfg.speed != want_baud:
                    problems.append(f"UART speed {cfg.speed} != board baud {want_baud}")

        if checked == 0:
            pytest.skip("board YAML declares no decodable GPIO/UART config to match")
        assert not problems, "effective config != board YAML supported config:\n  " + "\n  ".join(
            problems
        )

    def test_channel_types_known(self, wire_discovery):
        """Reserved/unknown channel types are surfaced (robustness signal)."""
        reserved = [
            f"ch {ch.ch_id} ({ch.name}): {ch.type_name}"
            for ch in wire_discovery.channels
            if ch.ch_type not in tuple(proto.ChannelType)
        ]
        if reserved:
            warnings.warn(
                "Device exposes reserved channel types over the wire:\n  " + "\n  ".join(reserved),
                UserWarning,
                stacklevel=2,
            )
