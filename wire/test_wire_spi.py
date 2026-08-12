# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Wire-level SPI channel tests (LSTP channel type 0x01).
#
# Scope note: the SPI test corpus assigns flash *content* work (JEDEC identity,
# erase/write/read-back, flashrom comparison -- LSTP-ALL-SPI-004/005/006) to the
# driver layer, where spidev drives /dev/spidevX.Y. What only the wire can check
# is the LSTP encoding itself: that the command byte's chip-select selection and
# CS assert/deassert flags do what they claim, that a full-duplex transfer really
# returns RX for the bytes clocked out, that CS can be held across two LSTP
# frames, and that a bad opcode is refused rather than ignored. Those are the
# tests here.
#
# Everything in this module is read-only with respect to the attached flash: the
# only opcode ever clocked out is JEDEC Read Identification (0x9F). No erase,
# program or write-enable command is issued, so a run cannot alter flash content.

from __future__ import annotations

import pytest

import _deviations
import lstp_proto as proto
from ops import ch0, spi


def _board_spi(board_cfg):
    """``(channel_name, cs_count, speed_hz)`` from the board YAML, or Nones."""
    devices = ((board_cfg or {}).get("spi") or {}).get("devices") or {}
    for name, spec in devices.items():
        if spec:
            cs_count = spec[0] if len(spec) > 0 else None
            speed_hz = spec[1] if len(spec) > 1 else None
            return str(name), cs_count, speed_hz
    return None, None, None


def _board_flash(board_cfg):
    """``{cs_index: (flash_type, jedec_bytes)}`` declared for the SPI channel."""
    flashes = ((board_cfg or {}).get("spi") or {}).get("spi_flash") or {}
    out = {}
    for per_cs in flashes.values():
        for cs, spec in (per_cs or {}).items():
            if not spec or len(spec) < 2:
                continue
            out[int(cs)] = (str(spec[0]), bytes(spec[1]))
    return out


@pytest.fixture
def spi_flash(board_cfg):
    """Declared SPI flash parts, or skip when the board defines none."""
    flashes = _board_flash(board_cfg)
    if not flashes:
        pytest.skip(
            "board YAML declares no spi.spi_flash entry, so there is no expected "
            "JEDEC id to compare against"
        )
    return flashes


@pytest.mark.transport("libusb")
class TestSpiChannel:
    """Channel presence and ch0 config decoding."""

    def test_channel_enumerates(self, spi_channel, wire_discovery, board_cfg):
        """The SPI channel enumerates with the type and name the board declares."""
        assert spi_channel.ch_type == proto.ChannelType.SPI
        name, _cs, _speed = _board_spi(board_cfg)
        if not name:
            return
        qualified = f"{wire_discovery.intf_name}_{spi_channel.name}"
        assert name in (spi_channel.name, qualified), (
            f"device reports SPI channel {qualified!r}; board declares {name!r}"
        )

    def test_config_length_is_valid_prefix(self, wire_transport, spi_channel):
        """The config body is a whole number of leading SADD fields.

        A firmware may implement only a prefix of the config (newer fields are
        appended at the end), but a length that splits a field in half means the
        layout is being misreported.
        """
        body = ch0.read_all_config(wire_transport, spi_channel.ch_id).config
        assert len(body) in spi.SPI_CONFIG_PREFIX_LENGTHS, (
            f"SPI config is {len(body)} B, which is not a valid prefix of the "
            f"{spi.SPI_CONFIG_SIZE}-byte layout "
            f"(valid: {list(spi.SPI_CONFIG_PREFIX_LENGTHS)})"
        )

    def test_config_matches_board(self, wire_transport, spi_channel, board_cfg):
        """Reported chip-select count and clock match the board YAML."""
        _name, cs_count, speed_hz = _board_spi(board_cfg)
        if cs_count is None:
            pytest.skip("board YAML declares no SPI device parameters")
        body = ch0.read_all_config(wire_transport, spi_channel.ch_id).config
        cfg = spi.parse_config(body)
        assert cfg.num_devices == cs_count, (
            f"device reports {cfg.num_devices} chip select(s); board declares {cs_count}"
        )
        if cfg.speed_hz is not None and speed_hz:
            assert cfg.speed_hz == speed_hz, (
                f"device reports {cfg.speed_hz} Hz; board declares {speed_hz} Hz"
            )


@pytest.mark.transport("libusb")
class TestSpiTransfer:
    """Full-duplex transfer, chip-select selection and CS hold."""

    def test_full_duplex_returns_rx(self, wire_transport, spi_channel, spi_flash):
        """A WRITE_READ clocks TX out and the target's answer in, on every CS.

        Full duplex is the property under test: the same transfer that shifts the
        JEDEC opcode out must shift the identity bytes in. Comparing against the
        board's declared id also proves the bytes come from the addressed part
        rather than an idle bus.
        """
        for cs_index, (flash_type, expect) in sorted(spi_flash.items()):
            cs = spi.SpiCs.CS1 if cs_index else spi.SpiCs.CS0
            status, got = spi.read_jedec_id(wire_transport, spi_channel.ch_id, cs=cs)
            assert status == proto.Status.SUCCESS, (
                f"CS{cs_index}: JEDEC read -> {proto.Status(status).name}"
            )
            assert got == expect, (
                f"CS{cs_index} ({flash_type}): JEDEC id {got.hex()} != declared {expect.hex()}"
            )

    def test_each_chip_select_addressable(self, wire_transport, spi_channel, spi_flash):
        """Each declared chip select selects its own part independently."""
        if len(spi_flash) < 2:
            pytest.skip("board declares fewer than two SPI chip selects")
        seen = {}
        for cs_index in sorted(spi_flash):
            cs = spi.SpiCs.CS1 if cs_index else spi.SpiCs.CS0
            status, got = spi.read_jedec_id(wire_transport, spi_channel.ch_id, cs=cs)
            assert status == proto.Status.SUCCESS, (
                f"CS{cs_index} not selectable: {proto.Status(status).name}"
            )
            assert got and set(got) != {0xFF}, (
                f"CS{cs_index} returned an idle bus ({got.hex()}), so that chip "
                "select never asserted"
            )
            seen[cs_index] = got
        assert len(seen) == len(spi_flash)

    def test_cs_hold_across_frames(self, wire_transport, spi_channel, spi_flash):
        """CS stays asserted between two LSTP frames when the flags say so.

        Sends the opcode with ASSERT only, then reads with DEASSERT only. The
        target can only answer if CS remained low across the two separate bulk
        transfers, which is what a command-then-response flash access needs.
        """
        expect = next(iter(sorted(spi_flash.items())))[1][1]
        cid = spi_channel.ch_id
        status, _ = spi.request_write(
            wire_transport, cid, bytes([spi.JEDEC_READ_ID]), assert_cs=True, deassert_cs=False
        )
        assert status == proto.Status.SUCCESS, f"WRITE with CS held -> {proto.Status(status).name}"
        status, got = spi.request_read(
            wire_transport, cid, spi.JEDEC_ID_LEN, assert_cs=False, deassert_cs=True
        )
        assert status == proto.Status.SUCCESS, f"READ with CS held -> {proto.Status(status).name}"
        assert bytes(got) == expect, (
            f"id read with CS held across frames is {bytes(got).hex()}, expected "
            f"{expect.hex()}; CS was not held between the two frames"
        )

    def test_read_without_command_is_idle(self, wire_transport, spi_channel):
        """Clocking in with no preceding command yields an idle (all-ones) bus.

        Guards the inverse of the transfer tests: a READ that asserts and releases
        CS without sending an opcode must not return stale bytes from an earlier
        transfer.
        """
        status, got = spi.request_read(wire_transport, spi_channel.ch_id, 4)
        assert status == proto.Status.SUCCESS, f"idle READ -> {proto.Status(status).name}"
        assert set(bytes(got)) <= {0xFF, 0x00}, (
            f"idle READ returned {bytes(got).hex()}, which looks like stale data "
            "rather than an undriven bus"
        )


@pytest.mark.transport("libusb")
class TestSpiNegatives:
    """Malformed and unsupported SPI requests."""

    def test_unknown_opcode_rejected(self, wire_transport, spi_channel):
        """An undefined SPI opcode is answered LSTP_NOT_SUPP, not ignored.

        Every LSTP request must produce a response; silently dropping one forces
        the host to discover the failure by timeout and risks desynchronising the
        pipe against the next reply.
        """
        # 0x07 is outside the defined opcode range (READ..POSTED_WRITE = 1..4).
        cmd = 0x07 | spi.SpiCs.CS0 | spi.SpiCsFlag.ASSERT | spi.SpiCsFlag.DEASSERT
        try:
            status, _ = wire_transport.request(
                spi_channel.ch_id, cmd, b"\x00", raise_on_error=False
            )
        except Exception as e:
            wire_transport.drain()
            _deviations.xfail(
                f"finding E4131-9: undefined SPI opcode 0x07 produced no response at "
                f"all ({type(e).__name__}); LSTP requires an LSTP_NOT_SUPP reply"
            )
        assert status in (proto.Status.NOT_SUPP, proto.Status.ERROR), (
            f"undefined SPI opcode 0x07 -> {proto.Status(status).name}, expected NOT_SUPP/ERROR"
        )

    def test_posted_write_answered(self, wire_transport, spi_channel):
        """POSTED_WRITE either performs the write or refuses it -- but answers.

        The opcode is defined in the protocol yet unused by the kernel driver, so
        a device may legitimately not implement it; it must then say so with
        LSTP_NOT_SUPP rather than leave the request unanswered.
        """
        try:
            status, _ = spi.request_posted_write(
                wire_transport, spi_channel.ch_id, bytes([spi.JEDEC_READ_ID])
            )
        except Exception as e:
            wire_transport.drain()
            _deviations.xfail(
                f"finding E4131-9: POSTED_WRITE (opcode 0x04) produced no response at "
                f"all ({type(e).__name__}); LSTP requires every request to be "
                "answered, with LSTP_NOT_SUPP when the opcode is not implemented"
            )
        assert status in (proto.Status.SUCCESS, proto.Status.NOT_SUPP, proto.Status.ERROR), (
            f"POSTED_WRITE -> unexpected status {status:#04x}"
        )
