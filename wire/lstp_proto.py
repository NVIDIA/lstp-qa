# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L0 -- LSTP wire-protocol core for the raw (libusb) QA extension.
#
# Pure, dependency-free encode/decode of the LSTP on-wire format. This module
# is the single source of truth for the wire encoding on the Python side; the
# ops and transport layers build on it. Correctness is validated against a
# real device (discovery/functional over the wire), not against any external
# source tree.
#
# On-wire layout (all multi-byte fields little-endian, structs packed):
#   header        : u8 ch_id; u8 cmd/status (bit 7 = 0 req / 1 resp); __le16 length
#   ch0 read req  : u8 ch_id; __le16 offset; __le16 length
#   ch descriptor : u8 ch_type; u8 ch_flags; char ch_name[16]
#   ch0 write req : u8 ch_id; __le16 offset; <ch descriptor>; config[]
#   ch0 read resp : <ch descriptor>; config[]
#   ch0 config    : u8 lstp_version; u8 num_channels

from __future__ import annotations

import errno
import struct
from dataclasses import dataclass
from enum import IntEnum

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

LSTP_VERSION = 1
USB_RESPONSE_TIMEOUT_MS = 1000
USB_REQUEST_TIMEOUT_MS = 1000
# Per-command latency *policy* target (product goal for a management exchange),
# distinct from USB_RESPONSE_TIMEOUT_MS above, which is only the hard give-up
# ceiling. A compliant idle ch0 round-trip should land well under this; the
# timeout is what the host waits before declaring the command lost.
LSTP_LATENCY_TARGET_MS = 100
# Blocking drain window applied right after claiming the interface, to flush any
# stale IN frame and let a freshly-detached endpoint settle before the first
# request (see HostUsbTransport.open).
USB_OPEN_SETTLE_MS = 100
# After a USB port reset the device re-enumerates (new address, kernel re-probe).
# Upper bound the host waits for the LSTP interface to reappear before giving up
# (see HostUsbTransport.reset_and_reclaim).
USB_RESET_REENUM_MS = 5000
USB_EP_MIN_SIZE = 64
USB_EP_MAX_SIZE = 512
MAX_CHANNELS = 256  # includes channel 0
CH_NAME_LEN = 16
INTF_NAME_LEN = CH_NAME_LEN + 1

# ch0 READ_CONFIG length sentinels.
READ_CONFIG_MAX = 0xFFFF  # U16_MAX: "read up to the per-packet limit"
DEPRECATED_READ_CONFIG_MAX = 0  # noncompliant-firmware fallback

# Channel flag bits.
CH_FLAG_ENABLE = 1 << 0

# USB matching: an LSTP interface advertises class 0xFF / subclass 0x3F /
# protocol == LSTP_VERSION. The reference build enumerates under VID 0x0955.
USB_VID = 0x0955
USB_INTF_CLASS = 0xFF
USB_INTF_SUBCLASS = 0x3F
USB_INTF_PROTOCOL = LSTP_VERSION


# --------------------------------------------------------------------------
# Bit helpers
# --------------------------------------------------------------------------


def get_bit_7(byte: int) -> int:
    """Direction bit: 0 = request, 1 = response."""
    return (byte >> 7) & 0x01


def get_bit_0_6(byte: int) -> int:
    """cmd/status value with the direction bit masked off."""
    return byte & 0x7F


def set_u8_byte(bit_0_6: int, bit_7: int) -> int:
    """Compose the header cmd/status byte from value + direction bit."""
    return ((bit_7 & 0x01) << 7) | (bit_0_6 & 0x7F)


# --------------------------------------------------------------------------
# Enums
# --------------------------------------------------------------------------


class ChannelType(IntEnum):
    MGMT = 0x00
    SPI = 0x01
    GPIO = 0x02
    I2C = 0x03
    UART = 0x04
    IPMI = 0x05
    MMIO = 0x06


class Status(IntEnum):
    SUCCESS = 0x00
    ERROR = 0x01
    TIMEOUT = 0x02
    BUSY = 0x03
    NACK = 0x04
    ARB_LOST = 0x05
    NOT_SUPP = 0x06
    TOO_LARGE = 0x07


class Ch0Cmd(IntEnum):
    READ_CONFIG = 0x08
    WRITE_CONFIG = 0x09
    # Sets the config mode / lock state (1-byte request payload, see ConfigMode).
    # 0x02 (VOLATILE / To-RAM) makes subsequent WRITE_CONFIG land in RAM only, so
    # a power cycle reverts it -- the basis for running config-mutation tests
    # non-destructively. 0x01 (FUSED_LOCKED) is irreversible.
    WRITE_CONFIG_MODE = 0x0A
    # Read-only query returning the config-mode / lock state (1-byte response).
    READ_CONFIG_MODE = 0x0B


# Config-mode / lock state carried by WRITE_CONFIG_MODE / READ_CONFIG_MODE.
class ConfigMode(IntEnum):
    NON_VOLATILE = 0x00  # writes persist To Flash/OTP; not locked
    FUSED_LOCKED = 0x01  # config is fused/locked (irreversible)
    VOLATILE = 0x02  # writes go To RAM only; not locked, power-cycle reverts


# LSTP status -> negative errno, following the host errno convention
# (0 on success).
_STATUS_TO_ERRNO = {
    Status.SUCCESS: 0,
    Status.ERROR: -errno.EIO,
    Status.TIMEOUT: -errno.ETIMEDOUT,
    Status.BUSY: -errno.EBUSY,
    Status.NACK: -errno.ENXIO,
    Status.ARB_LOST: -errno.EAGAIN,
    Status.NOT_SUPP: -errno.EOPNOTSUPP,
    Status.TOO_LARGE: -errno.EFBIG,
}


def status_to_errno(status: int) -> int:
    """Map an LSTP status code to a negative errno.

    Unknown/out-of-range status codes map to ``-EIO``.
    """
    return _STATUS_TO_ERRNO.get(status, -errno.EIO)


# --------------------------------------------------------------------------
# Wire structs (little-endian, packed)
# --------------------------------------------------------------------------

# header: u8 ch_id; u8 cmd/status; __le16 length  (4 bytes)
_HEADER = struct.Struct("<BBH")
HEADER_SIZE = _HEADER.size

# ch0 read req: u8 ch_id; __le16 offset; __le16 length  (5 bytes)
_CH0_READ_REQ = struct.Struct("<BHH")
CH0_READ_REQ_SIZE = _CH0_READ_REQ.size

# ch descriptor: u8 ch_type; u8 ch_flags; char ch_name[16]  (18 bytes)
_CH_DESC = struct.Struct(f"<BB{CH_NAME_LEN}s")
CH_DESC_SIZE = _CH_DESC.size

# ch0 write req head: u8 ch_id + __le16 offset, followed by the descriptor
_CH0_WRITE_REQ_PREFIX = struct.Struct("<BH")
CH0_WRITE_REQ_HEAD_SIZE = _CH0_WRITE_REQ_PREFIX.size + CH_DESC_SIZE

# ch0 read resp head is exactly the channel descriptor; config[] follows
CH0_READ_RESP_HEAD_SIZE = CH_DESC_SIZE

# ch0 config: u8 lstp_version; u8 num_channels  (2 bytes)
_CH0_CONFIG = struct.Struct("<BB")
CH0_CONFIG_SIZE = _CH0_CONFIG.size


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------


class LstpProtocolError(Exception):
    """Malformed or unexpected LSTP frame (framing/direction/length)."""


class LstpStatusError(Exception):
    """Device returned a non-SUCCESS LSTP status in a response header."""

    def __init__(self, status: int, ch_id: int, cmd: int):
        self.status = status
        self.ch_id = ch_id
        self.cmd = cmd
        self.errno = status_to_errno(status)
        try:
            name = Status(status).name
        except ValueError:
            name = "UNKNOWN"
        super().__init__(
            f"ch_{ch_id}: cmd 0x{cmd:02x} returned LSTP status "
            f"0x{status:02x} ({name}, errno={self.errno})"
        )


# --------------------------------------------------------------------------
# Header / packet encode-decode
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class LstpHeader:
    ch_id: int
    raw: int  # cmd/status byte including direction bit
    length: int  # payload length from the wire

    @property
    def is_response(self) -> bool:
        return get_bit_7(self.raw) == 1

    @property
    def code(self) -> int:
        """cmd (request) or status (response) with the direction bit masked."""
        return get_bit_0_6(self.raw)


def pack_header(ch_id: int, cmd: int, length: int, *, is_response: bool = False) -> bytes:
    """Encode a header. ``cmd`` is a bare value; direction bit is applied here."""
    raw = set_u8_byte(cmd, 1 if is_response else 0)
    return _HEADER.pack(ch_id & 0xFF, raw, length & 0xFFFF)


def parse_header(buf: bytes) -> LstpHeader:
    if len(buf) < HEADER_SIZE:
        raise LstpProtocolError(f"short frame: {len(buf)} bytes < header {HEADER_SIZE}")
    ch_id, raw, length = _HEADER.unpack_from(buf)
    return LstpHeader(ch_id=ch_id, raw=raw, length=length)


def build_request(ch_id: int, cmd: int, payload: bytes = b"") -> bytes:
    """Frame a request packet (direction bit = 0)."""
    return pack_header(ch_id, cmd, len(payload)) + payload


# --------------------------------------------------------------------------
# ch0 request/response encode-decode
# --------------------------------------------------------------------------


def pack_ch0_read_req(ch_id: int, offset: int, length: int) -> bytes:
    return _CH0_READ_REQ.pack(ch_id & 0xFF, offset & 0xFFFF, length & 0xFFFF)


def pack_ch_desc(ch_type: int, ch_flags: int, ch_name: bytes) -> bytes:
    return _CH_DESC.pack(ch_type & 0xFF, ch_flags & 0xFF, ch_name[:CH_NAME_LEN])


@dataclass(frozen=True)
class ChDesc:
    ch_type: int
    ch_flags: int
    ch_name: str  # NUL-trimmed, for display/compare (lossy for non-ASCII bytes)
    ch_name_raw: bytes  # exact CH_NAME_LEN-byte name field, for byte-exact write-back

    @property
    def enabled(self) -> bool:
        return bool(self.ch_flags & CH_FLAG_ENABLE)


def parse_ch_desc(buf: bytes) -> ChDesc:
    if len(buf) < CH_DESC_SIZE:
        raise LstpProtocolError(f"ch_desc too short: {len(buf)} < {CH_DESC_SIZE}")
    ch_type, ch_flags, raw_name = _CH_DESC.unpack_from(buf)
    # ``ch_name`` is a NUL-trimmed display string; a non-ASCII byte decodes to
    # U+FFFD, which is NOT ASCII-encodable, so re-encoding it for a write-back
    # would corrupt the name or raise. Keep the exact wire bytes in
    # ``ch_name_raw`` and re-pack from those (read-modify-write stays lossless).
    name = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    return ChDesc(ch_type=ch_type, ch_flags=ch_flags, ch_name=name, ch_name_raw=raw_name)


def pack_ch0_write_req(ch_id: int, offset: int, desc: bytes, config: bytes = b"") -> bytes:
    """Frame a WRITE_CONFIG payload: ch_id, offset, desc head, config[]."""
    if len(desc) != CH_DESC_SIZE:
        raise LstpProtocolError(f"desc must be {CH_DESC_SIZE} bytes, got {len(desc)}")
    return _CH0_WRITE_REQ_PREFIX.pack(ch_id & 0xFF, offset & 0xFFFF) + desc + config


@dataclass(frozen=True)
class Ch0Config:
    lstp_version: int
    num_channels: int  # excludes ch0


def parse_ch0_config(buf: bytes) -> Ch0Config:
    if len(buf) < CH0_CONFIG_SIZE:
        raise LstpProtocolError(f"ch0 config too short: {len(buf)} < {CH0_CONFIG_SIZE}")
    version, num = _CH0_CONFIG.unpack_from(buf)
    return Ch0Config(lstp_version=version, num_channels=num)
