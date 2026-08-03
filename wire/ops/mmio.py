# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L2 -- MMIO channel operations over the wire.
#
# Encodes the LSTP MMIO command set: a register/window READ and WRITE at a
# caller-supplied 32-bit offset. Mirrors the kernel driver's ``lstp-mmio.c``
# wire structs exactly. Depends only on the pure protocol layer; the transport
# is passed in (duck-typed), so this module needs no USB backend and stays
# importable without hardware.
#
# On-wire layout (little-endian, packed) -- matches struct lstp_mmio_*_req:
#   READ  req: __le32 offset; __le16 length     resp: u8 data[length]
#   WRITE req: __le32 offset; u8 data[]          resp: (empty)
#
# DEVICE RESET (SADD 8.9): a WRITE with a *zero-length data payload* is
# repurposed as a device-reset trigger. Per the SADD 4.7.2 WRITE request format
# the 4-byte ``Offset`` is a mandatory field and ``Data`` is ``N*1B`` with N
# inferred from the header length; "zero-length data payload" means N = 0, so
# the request is header + offset(4) + no data (LSTP header length = 4). The
# device queues a header-only response, waits ~10 ms for the host to receive
# it, then resets; the hub and the entire downstream USB tree re-enumerate.
#
# This is the shape :func:`request_device_reset` sends and matches the kernel
# driver's ``!count`` path in ``lstp_mmio_write`` (``sizeof(*req) == 4``, the
# offset). On targets affected by F20, every encoding is rejected with
# ``LSTP_NOT_SUPP`` because MMIO writes are unsupported.
#
# NOTE: the MMIO channel exposes a raw register window; the *meaning* of any
# offset (e.g. which register triggers a soft reset) is a silicon register-map
# concern that lives outside this driver. Writes are therefore potentially
# destructive and are never issued by the default test suite.

from __future__ import annotations

import struct
from enum import IntEnum

import lstp_proto as proto

# READ req: __le32 offset; __le16 length  (6 bytes)
_MMIO_READ_REQ = struct.Struct("<IH")
# WRITE req prefix: __le32 offset, followed by the data bytes
_MMIO_WRITE_PREFIX = struct.Struct("<I")


class MmioCmd(IntEnum):
    READ = 0x00
    WRITE = 0x01


def _u32(name: str, val: int) -> int:
    """Validate a 32-bit wire field, raising rather than masking.

    Masking (``val & 0xffffffff``) would silently wrap an out-of-range offset,
    hiding a caller bug behind a plausible-looking MMIO access. Reject it.
    """
    if not 0 <= val <= 0xFFFFFFFF:
        raise ValueError(f"MMIO {name} {val:#x} out of range (0x0..0xffffffff)")
    return val


def _u16(name: str, val: int) -> int:
    """Validate a 16-bit wire field, raising rather than masking."""
    if not 0 <= val <= 0xFFFF:
        raise ValueError(f"MMIO {name} {val:#x} out of range (0x0..0xffff)")
    return val


def pack_read_req(offset: int, length: int) -> bytes:
    return _MMIO_READ_REQ.pack(_u32("offset", offset), _u16("length", length))


def pack_write_req(offset: int, data: bytes) -> bytes:
    return _MMIO_WRITE_PREFIX.pack(_u32("offset", offset)) + bytes(data)


def request_read(transport, ch_id: int, offset: int, length: int) -> tuple[int, bytes]:
    """MMIO READ returning ``(status, data)`` without raising on device error."""
    return transport.request(
        ch_id, MmioCmd.READ, pack_read_req(offset, length), raise_on_error=False
    )


def read(transport, ch_id: int, offset: int, length: int) -> bytes:
    """MMIO READ that raises :class:`LstpStatusError` on a non-SUCCESS status."""
    _, data = transport.request(ch_id, MmioCmd.READ, pack_read_req(offset, length))
    return data


def request_write(transport, ch_id: int, offset: int, data: bytes) -> tuple[int, bytes]:
    """MMIO WRITE returning ``(status, resp)`` without raising on device error.

    Destructive by nature (writes a raw register window); callers gate this
    behind an explicit opt-in.
    """
    return transport.request(
        ch_id, MmioCmd.WRITE, pack_write_req(offset, data), raise_on_error=False
    )


# Grace period (ms) the device waits after acking the reset before it resets, so
# the host can receive the header-only response (SADD 8.9). Callers should allow
# at least this long -- plus USB re-enumeration time -- before expecting the
# device back.
RESET_SETTLE_MS = 10


def request_device_reset(transport, ch_id: int, *, offset: int = 0) -> tuple[int, bytes]:
    """SADD 8.9: trigger a DEVICE RESET via a zero-length-data MMIO WRITE.

    Sends an MMIO ``WRITE`` whose *data* payload is empty. Per the SADD 4.7.2
    WRITE format the 4-byte ``Offset`` is mandatory, so the wire request is the
    offset only (``pack_write_req(offset, b"")``, LSTP header length = 4) with
    N = 0 data bytes -- the same shape as the driver's ``count == 0`` path. The
    device queues a header-only response, waits ~10 ms (:data:`RESET_SETTLE_MS`)
    for the host to receive it, then resets; the hub and the entire downstream
    USB tree re-enumerate.

    Returns ``(status, body)`` from the header-only ack (``body`` is empty).
    Does NOT raise on a device error, and does NOT wait for the settle window or
    re-open the re-enumerated device -- the current transport handle is stale
    once the reset fires, so re-discovery is the caller's responsibility.

    On targets affected by F20, this is answered with ``LSTP_NOT_SUPP`` because
    MMIO writes are unsupported.

    This is destructive (drops every downstream USB device); it is never issued
    by the default suite and belongs to explicit opt-in / manual tooling.
    """
    return transport.request(
        ch_id, MmioCmd.WRITE, pack_write_req(offset, b""), raise_on_error=False
    )
