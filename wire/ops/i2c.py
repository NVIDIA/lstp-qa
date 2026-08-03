# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L2 -- I2C channel operations over the wire.
#
# Encodes the LSTP I2C command set (bus recovery, read, write, combined
# write-read, SMBus block read). Mirrors the kernel driver's ``lstp-i2c.c``
# wire structs exactly. Depends only on the pure protocol layer; the transport
# is passed in (duck-typed), so this module needs no USB backend and stays
# importable without hardware.
#
# On-wire layout (little-endian, packed) -- matches struct lstp_i2c_*_req:
#   BUS_RECOVERY     req: (empty)                              resp: (empty)
#   READ       0x01  req: u8 addr; __le16 rd_len               resp: u8 data[rd_len]
#   WRITE      0x02  req: u8 addr; u8 wr_data[]                 resp: (empty)
#   WRITE_READ 0x04  req: u8 addr; __le16 rd_len; u8 wr_data[]  resp: u8 data[rd_len]
#   SMBUS_BLOCK_READ 0x05
#                    req: u8 addr; __le16 flags; u8 wr_data[]   resp: u8 block[]
#
# The 7-bit target address goes in ``addr`` (bit 0 is *not* the R/W bit -- the
# command opcode carries the direction). ``NO_STOP`` (0x40) may be OR'd into the
# command byte to suppress the trailing STOP (repeated-START chaining); it fits
# in header bits [6:0], so framing preserves it.
#
# SADD 4.4.1 defines the I2C channel's ch0 config as an up-to-11-byte,
# little-endian blob: u8 speed; __le16 drive_strength_ma; __le16 slew_rate_100ps;
# __le16 input_debounce_us; __le16 glitch_filter_ns; u8 bus_low_timeout_ms;
# u8 bus_arb_retries. A firmware may implement only a leading *prefix* of these
# fields for backward compatibility (newer optional fields are appended at the
# end). This hub exposes just the first byte (Speed), which is the shortest valid
# prefix -- see ``I2C_SADD_PREFIX_LENGTHS`` below.

from __future__ import annotations

import struct
from enum import IntEnum

import lstp_proto as proto

# SADD 4.4.1 I2C channel config field sizes, in order (Speed 1B, Drive Strength
# 2B, Slew Rate 2B, Input Debounce 2B, Glitch Filter 2B, Bus Low Timeout 1B, Bus
# Arb Retries 1B). A firmware may implement a *prefix* of these fields for
# backward compatibility (newer optional fields are appended at the end), so the
# valid ch0-config lengths are the running cumulative sums -- never a length that
# would split a field in half. This hub exposes only the first field (Speed).
I2C_SADD_FIELD_SIZES = (1, 2, 2, 2, 2, 1, 1)
I2C_SADD_CONFIG_SIZE = sum(I2C_SADD_FIELD_SIZES)  # = 11 (full format)


def _prefix_lengths(sizes):
    out, acc = [], 0
    for s in sizes:
        acc += s
        out.append(acc)
    return tuple(out)


# Valid backward-compatible ch0-config lengths for the I2C channel: {1,3,5,7,9,10,11}.
I2C_SADD_PREFIX_LENGTHS = _prefix_lengths(I2C_SADD_FIELD_SIZES)

# READ req: u8 addr; __le16 rd_len            (3 bytes)
_READ_REQ = struct.Struct("<BH")
# WRITE_READ / SMBUS_BLOCK_READ prefix: u8 addr; __le16 (rd_len | flags)
_ADDR_U16_PREFIX = struct.Struct("<BH")


class I2cCmd(IntEnum):
    BUS_RECOVERY = 0x00
    READ = 0x01
    WRITE = 0x02
    READ_RECVLEN_DEPRECATED = 0x03  # do not use (kernel: deprecated)
    WRITE_READ = 0x04
    SMBUS_BLOCK_READ = 0x05


# Flag bits OR'd into the command byte.
CMD_FLAG_NO_STOP = 0x40

# SMBus block-read ``flags`` field bits.
SMBUS_FLAG_PEC = 0x01

# SMBus block transfers carry at most 32 data bytes, preceded by a 1-byte count
# (SMBus 3.x specification, section 6.5.7 "Block read/write"). A conformant hub
# must therefore return a leading count byte N with 1 <= N <= 32.
SMBUS_BLOCK_MAX = 32


def crc8_smbus(data: bytes) -> int:
    """CRC-8 packet error code (PEC): poly x^8+x^2+x+1 (0x07), init 0x00.

    This is the SMBus PEC algorithm (SMBus 3.x section 5.6). Used to validate
    the trailing PEC byte of a PEC-enabled block read.
    """
    crc = 0
    for byte in data:
        crc ^= byte & 0xFF
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def smbus_block_read_pec(addr: int, command: int, block: bytes) -> int:
    """Expected PEC byte for a block read.

    The PEC is the CRC-8 over the entire transaction as seen on the wire:
    ``[addr<<1|W, command, addr<<1|R, count, data...]``. ``block`` is the count
    byte followed by the ``count`` data bytes (i.e. the hub's response minus the
    trailing PEC byte).
    """
    seq = bytes([(addr << 1) & 0xFF, command & 0xFF, ((addr << 1) | 0x01) & 0xFF]) + bytes(block)
    return crc8_smbus(seq)


class I2cSpeed(IntEnum):
    HZ_100K = 0x00
    HZ_400K = 0x01
    HZ_1M = 0x02
    HZ_3M4 = 0x03


def _cmd(base: int, no_stop: bool) -> int:
    return base | CMD_FLAG_NO_STOP if no_stop else base


# --------------------------------------------------------------------------
# Payload encoders
# --------------------------------------------------------------------------


def _addr7(addr: int) -> int:
    """Validate a 7-bit I2C target address, raising rather than masking.

    Masking (``addr & 0xff``) would silently wrap an out-of-range value onto a
    real device address, so a caller bug (e.g. an accidental 10-bit or shifted
    address) could quietly poke the wrong target. Reject it instead.
    """
    if not 0 <= addr <= 0x7F:
        raise ValueError(f"I2C addr {addr:#x} out of 7-bit range (0x00..0x7f)")
    return addr


def _u16(name: str, val: int) -> int:
    """Validate a 16-bit wire field, raising rather than masking."""
    if not 0 <= val <= 0xFFFF:
        raise ValueError(f"I2C {name} {val:#x} out of range (0x0000..0xffff)")
    return val


def pack_read_req(addr: int, rd_len: int) -> bytes:
    return _READ_REQ.pack(_addr7(addr), _u16("rd_len", rd_len))


def pack_write_req(addr: int, data: bytes) -> bytes:
    return bytes([_addr7(addr)]) + bytes(data)


def pack_write_read_req(addr: int, wr_data: bytes, rd_len: int) -> bytes:
    return _ADDR_U16_PREFIX.pack(_addr7(addr), _u16("rd_len", rd_len)) + bytes(wr_data)


def pack_smbus_block_read_req(addr: int, wr_data: bytes, *, pec: bool = False) -> bytes:
    flags = SMBUS_FLAG_PEC if pec else 0
    return _ADDR_U16_PREFIX.pack(_addr7(addr), flags) + bytes(wr_data)


# --------------------------------------------------------------------------
# Commands (request_* return (status, body); the bare names raise on error)
# --------------------------------------------------------------------------


def request_read(
    transport, ch_id: int, addr: int, rd_len: int, *, no_stop: bool = False
) -> tuple[int, bytes]:
    """I2C READ returning ``(status, data)`` without raising on device error."""
    return transport.request(
        ch_id, _cmd(I2cCmd.READ, no_stop), pack_read_req(addr, rd_len), raise_on_error=False
    )


def read(transport, ch_id: int, addr: int, rd_len: int, *, no_stop: bool = False) -> bytes:
    """I2C READ that raises :class:`~lstp_proto.LstpStatusError` on non-SUCCESS."""
    _status, data = transport.request(
        ch_id, _cmd(I2cCmd.READ, no_stop), pack_read_req(addr, rd_len)
    )
    return data


def request_write(
    transport, ch_id: int, addr: int, data: bytes, *, no_stop: bool = False
) -> tuple[int, bytes]:
    """I2C WRITE returning ``(status, resp)`` without raising on device error."""
    return transport.request(
        ch_id, _cmd(I2cCmd.WRITE, no_stop), pack_write_req(addr, data), raise_on_error=False
    )


def write(transport, ch_id: int, addr: int, data: bytes, *, no_stop: bool = False) -> None:
    """I2C WRITE that raises on non-SUCCESS."""
    transport.request(ch_id, _cmd(I2cCmd.WRITE, no_stop), pack_write_req(addr, data))


def request_write_read(
    transport, ch_id: int, addr: int, wr_data: bytes, rd_len: int
) -> tuple[int, bytes]:
    """Combined WRITE_READ (repeated START) returning ``(status, data)``.

    The write phase (``wr_data``, typically a register/offset pointer) is
    followed by a repeated START and ``rd_len`` bytes read back, with no
    intervening STOP -- the opcode itself encodes the combined transfer.
    """
    return transport.request(
        ch_id, I2cCmd.WRITE_READ, pack_write_read_req(addr, wr_data, rd_len), raise_on_error=False
    )


def write_read(transport, ch_id: int, addr: int, wr_data: bytes, rd_len: int) -> bytes:
    """Combined WRITE_READ that raises on non-SUCCESS; returns the read data."""
    _status, data = transport.request(
        ch_id, I2cCmd.WRITE_READ, pack_write_read_req(addr, wr_data, rd_len)
    )
    return data


def request_smbus_block_read(
    transport, ch_id: int, addr: int, wr_data: bytes, *, pec: bool = False
) -> tuple[int, bytes]:
    """SMBus block read returning ``(status, body)`` without raising.

    Firmware may not implement this opcode (the driver falls back when the MCU
    rejects it), so callers should tolerate ``NOT_SUPP``.
    """
    return transport.request(
        ch_id,
        I2cCmd.SMBUS_BLOCK_READ,
        pack_smbus_block_read_req(addr, wr_data, pec=pec),
        raise_on_error=False,
    )


def request_bus_recovery(transport, ch_id: int) -> tuple[int, bytes]:
    """Issue BUS_RECOVERY (generate recovery clocks + STOP); returns (status, resp)."""
    return transport.request(ch_id, I2cCmd.BUS_RECOVERY, b"", raise_on_error=False)
