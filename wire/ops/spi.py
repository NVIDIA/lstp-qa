# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L2 -- SPI channel operations over the wire.
#
# Encodes the LSTP SPI command set (read, write, full-duplex write-read, posted
# write). Mirrors the kernel driver's ``lstp-spi.c`` wire encoding exactly.
# Depends only on the pure protocol layer; the transport is passed in
# (duck-typed), so this module needs no USB backend and stays importable without
# hardware.
#
# The SPI command byte is not a bare opcode: it packs the opcode together with a
# chip-select selection and the CS toggle flags, all inside header bits [6:0]:
#
#   bit 6     chip select     CS0 = 0, CS1 = 1
#   bit 5     CS_ASSERT       drive CS low before the transfer
#   bit 4     CS_DEASSERT     release CS after the transfer
#   bits 2:0  opcode          READ 1, WRITE 2, WRITE_READ 3, POSTED_WRITE 4
#
# Leaving ASSERT/DEASSERT off holds CS across several LSTP frames, which is how a
# command-then-response flash access (e.g. WRITE 0x9F, then READ 3) is chained.
#
# On-wire layout (little-endian, packed) -- matches struct lstp_spi_*:
#   READ         req: __le32 len            resp: u8 data[len]
#   WRITE        req: u8 tx[]               resp: (empty)
#   WRITE_READ   req: u8 tx[]               resp: u8 rx[len(tx)]   (full duplex)
#   POSTED_WRITE req: u8 tx[]               resp: (empty)
#
# The SPI channel's ch0 config is ``struct lstp_spi_config``: u8 num_devices;
# __le32 speed_hz. As with every channel, a firmware may implement only a leading
# *prefix* of the fields for backward compatibility, so the valid config lengths
# are the running cumulative sums -- never a length that splits a field.

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

import lstp_proto as proto

# ch0 config field sizes, in order: num_devices (1B), speed_hz (4B).
SPI_CONFIG_FIELD_SIZES = (1, 4)
SPI_CONFIG_SIZE = sum(SPI_CONFIG_FIELD_SIZES)  # = 5 (full format)


def _prefix_lengths(sizes):
    out, acc = [], 0
    for s in sizes:
        acc += s
        out.append(acc)
    return tuple(out)


# Valid backward-compatible ch0-config lengths for the SPI channel: {1, 5}.
SPI_CONFIG_PREFIX_LENGTHS = _prefix_lengths(SPI_CONFIG_FIELD_SIZES)

_CONFIG = struct.Struct("<BI")  # num_devices, speed_hz
_READ_REQ = struct.Struct("<I")  # len


class SpiCmd(IntEnum):
    READ = 0x01
    WRITE = 0x02
    WRITE_READ = 0x03
    POSTED_WRITE = 0x04


class SpiCs(IntEnum):
    """Chip-select selection bits (command bit 6)."""

    CS0 = 0x00
    CS1 = 0x40


class SpiCsFlag(IntEnum):
    """Chip-select toggle flags (command bits 5 and 4)."""

    ASSERT = 0x20
    DEASSERT = 0x10


@dataclass(frozen=True)
class SpiConfig:
    """Decoded SPI ch0 config; fields absent from a short prefix stay ``None``."""

    num_devices: int | None
    speed_hz: int | None


def parse_config(blob: bytes) -> SpiConfig:
    """Decode as much of ``struct lstp_spi_config`` as the firmware supplied."""
    num_devices = blob[0] if len(blob) >= 1 else None
    speed_hz = None
    if len(blob) >= SPI_CONFIG_SIZE:
        _n, speed_hz = _CONFIG.unpack_from(blob, 0)
    return SpiConfig(num_devices=num_devices, speed_hz=speed_hz)


def command(
    op: SpiCmd, cs: SpiCs = SpiCs.CS0, assert_cs: bool = True, deassert_cs: bool = True
) -> int:
    """Build the SPI command byte from an opcode, chip select and CS flags."""
    cmd = int(op) | int(cs)
    if assert_cs:
        cmd |= SpiCsFlag.ASSERT
    if deassert_cs:
        cmd |= SpiCsFlag.DEASSERT
    return cmd


def pack_read_req(length: int) -> bytes:
    """READ request body: the number of bytes to clock in."""
    return _READ_REQ.pack(length)


def request_write_read(
    transport,
    ch_id: int,
    tx: bytes,
    cs: SpiCs = SpiCs.CS0,
    assert_cs: bool = True,
    deassert_cs: bool = True,
):
    """Full-duplex transfer: clock out ``tx`` while clocking in the same count."""
    return transport.request(
        ch_id, command(SpiCmd.WRITE_READ, cs, assert_cs, deassert_cs), tx, raise_on_error=False
    )


def request_write(
    transport,
    ch_id: int,
    tx: bytes,
    cs: SpiCs = SpiCs.CS0,
    assert_cs: bool = True,
    deassert_cs: bool = True,
):
    """Write-only transfer; the response carries no data."""
    return transport.request(
        ch_id, command(SpiCmd.WRITE, cs, assert_cs, deassert_cs), tx, raise_on_error=False
    )


def request_read(
    transport,
    ch_id: int,
    length: int,
    cs: SpiCs = SpiCs.CS0,
    assert_cs: bool = True,
    deassert_cs: bool = True,
):
    """Read-only transfer: clock in ``length`` bytes (MOSI idle)."""
    return transport.request(
        ch_id,
        command(SpiCmd.READ, cs, assert_cs, deassert_cs),
        pack_read_req(length),
        raise_on_error=False,
    )


def request_posted_write(
    transport,
    ch_id: int,
    tx: bytes,
    cs: SpiCs = SpiCs.CS0,
    assert_cs: bool = True,
    deassert_cs: bool = True,
):
    """POSTED_WRITE transfer (opcode 0x04); unused by the kernel driver."""
    return transport.request(
        ch_id, command(SpiCmd.POSTED_WRITE, cs, assert_cs, deassert_cs), tx, raise_on_error=False
    )


# JEDEC "Read Identification" (0x9F): the target returns manufacturer + device id
# on the bytes clocked after the opcode. Used read-only, purely to identify the
# part -- it mutates nothing.
JEDEC_READ_ID = 0x9F
JEDEC_ID_LEN = 3


def read_jedec_id(transport, ch_id: int, cs: SpiCs = SpiCs.CS0) -> tuple[int, bytes]:
    """Read a flash JEDEC id full-duplex, dropping the opcode's echo byte.

    Clocks ``0x9F`` plus :data:`JEDEC_ID_LEN` idle bytes in one CS assert/deassert
    and returns ``(status, id_bytes)``, where ``id_bytes`` is the response with the
    leading byte (shifted out while the opcode was still going out) removed.
    """
    status, body = request_write_read(
        transport, ch_id, bytes([JEDEC_READ_ID]) + b"\x00" * JEDEC_ID_LEN, cs=cs
    )
    if status != proto.Status.SUCCESS:
        return status, b""
    return status, bytes(body[1:])
