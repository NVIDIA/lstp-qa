# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L2 -- GPIO channel operations over the wire.
#
# Encodes the LSTP GPIO command set (value get/set, IRQ config, LED pattern)
# and decodes the GPIO channel's config table (per-pin direction / name / LED
# support) read via ch0. Depends only on the pure protocol layer and ch0 ops;
# the transport is passed in (duck-typed), so this module needs no USB backend
# and stays importable without hardware.
#
# On-wire layout (little-endian, packed):
#   GET_VALUE      req: __le16 pin                      resp: u8 value
#   SET_VALUE      req: __le16 pin; u8 value            resp: (empty)
#   GET_IRQ_CONFIG req: __le16 pin                      resp: u8 irq_type
#   SET_IRQ_CONFIG req: __le16 pin; u8 irq_type         resp: (empty)
#   IRQ_EVENT      unsolicited req: __le16 pin; u8 value  (device -> host)
#   SET_LED_PATTERN req: __le16 pin; __le32 repeats; u8 num_steps; step[]
#   ch config      : u8 npins; pin[npins]
#   pin            : char pin_name[32]; pin_config
#   pin_config     : u8 direction; u8 default_output; u8 output_drive_config;
#                    u8 output_persist_state; u8 bias_pull_config;
#                    __le16 bias_pull_strength; __le16 output_drive_strength;
#                    __le16 slew_rate; __le16 input_debounce_time;
#                    u8 led_support; u8 reserved_0xE; u8 reserved_0xF

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

import lstp_proto as proto
from ops import ch0

PIN_NAME_LEN = 32


class GpioCmd(IntEnum):
    GET_VALUE = 0x00
    SET_VALUE = 0x01
    GET_IRQ_CONFIG = 0x02
    SET_IRQ_CONFIG = 0x03
    IRQ_EVENT = 0x04
    SET_LED_PATTERN = 0x05


class IrqType(IntEnum):
    NONE = 0x00
    RISING = 0x01
    FALLING = 0x02
    BOTH = 0x03
    HIGH = 0x04
    LOW = 0x05


class Direction(IntEnum):
    OUTPUT = 0x00
    INPUT = 0x01


class PinState(IntEnum):
    LOW = 0x00
    HIGH = 0x01


class LedSupport(IntEnum):
    NOT_LED = 0x00
    HOLD = 0x01
    INTERPOLATE = 0x02


# Wire request/response structs.
_GET_VALUE_REQ = struct.Struct("<H")  # pin
_GET_VALUE_RESP = struct.Struct("<B")  # value
_SET_VALUE_REQ = struct.Struct("<HB")  # pin, value
_GET_IRQ_REQ = struct.Struct("<H")  # pin
_GET_IRQ_RESP = struct.Struct("<B")  # irq_type
_SET_IRQ_REQ = struct.Struct("<HB")  # pin, irq_type
_IRQ_EVENT = struct.Struct("<HB")  # pin, value
_LED_STEP = struct.Struct("<BI")  # brightness, time_ms
_LED_REQ_HEAD = struct.Struct("<HIB")  # pin, repeats, num_steps

# ch config table.
_CFG_HEAD = struct.Struct("<B")  # npins
_PIN_CONFIG = struct.Struct("<BBBBBHHHHBBB")  # 16 bytes; see module header
PIN_CONFIG_SIZE = _PIN_CONFIG.size
PIN_SIZE = PIN_NAME_LEN + PIN_CONFIG_SIZE


@dataclass(frozen=True)
class PinConfig:
    direction: int
    default_output: int
    output_drive_config: int
    output_persist_state: int
    bias_pull_config: int
    bias_pull_strength: int
    output_drive_strength: int
    slew_rate: int
    input_debounce_time: int
    led_support: int

    @property
    def is_output(self) -> bool:
        return self.direction == Direction.OUTPUT

    @property
    def is_led(self) -> bool:
        return self.led_support in (LedSupport.HOLD, LedSupport.INTERPOLATE)


@dataclass(frozen=True)
class Pin:
    index: int
    name: str
    config: PinConfig


@dataclass(frozen=True)
class GpioConfig:
    #: Pin count the device declares in the config head byte.
    npins: int
    #: Pin descriptors actually supplied, which may be fewer than ``npins``.
    pins: tuple[Pin, ...]

    @property
    def is_self_consistent(self) -> bool:
        """Does the declared pin count match the descriptors actually supplied?"""
        return self.npins == len(self.pins)

    def by_name(self, name: str) -> Pin | None:
        for pin in self.pins:
            if pin.name == name:
                return pin
        return None

    @property
    def outputs(self) -> tuple[Pin, ...]:
        return tuple(p for p in self.pins if p.config.is_output and not p.config.is_led)

    @property
    def inputs(self) -> tuple[Pin, ...]:
        return tuple(p for p in self.pins if not p.config.is_output and not p.config.is_led)


# --------------------------------------------------------------------------
# Config table (read via ch0 on the GPIO channel)
# --------------------------------------------------------------------------


def _parse_pin(index: int, buf: bytes) -> Pin:
    raw_name = buf[:PIN_NAME_LEN]
    name = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    fields = _PIN_CONFIG.unpack_from(buf, PIN_NAME_LEN)
    cfg = PinConfig(
        direction=fields[0],
        default_output=fields[1],
        output_drive_config=fields[2],
        output_persist_state=fields[3],
        bias_pull_config=fields[4],
        bias_pull_strength=fields[5],
        output_drive_strength=fields[6],
        slew_rate=fields[7],
        input_debounce_time=fields[8],
        led_support=fields[9],
    )
    return Pin(index=index, name=name, config=cfg)


# Field offset (within a 16-byte pin_config) and little-endian format for each
# writable pin_config field -- see the module header for the on-wire layout.
_PIN_FIELDS = {
    "direction": (0, "<B"),
    "default_output": (1, "<B"),
    "output_drive_config": (2, "<B"),
    "output_persist_state": (3, "<B"),
    "bias_pull_config": (4, "<B"),
    "bias_pull_strength": (5, "<H"),
    "output_drive_strength": (7, "<H"),
    "slew_rate": (9, "<H"),
    "input_debounce_time": (11, "<H"),
    "led_support": (13, "<B"),
}


def pin_field_offset(pin_index: int, field: str) -> int:
    """Absolute byte offset of *field* in pin *pin_index* within the config body."""
    off, _fmt = _PIN_FIELDS[field]
    return _CFG_HEAD.size + pin_index * PIN_SIZE + PIN_NAME_LEN + off


def set_pin_field(body: bytes, pin_index: int, field: str, value: int) -> bytes:
    """Return *body* with a single pin_config field overwritten, else unchanged.

    Byte-exact round-trip helper for the config-write tests: only the named
    field's bytes are replaced (via its declared LE format), so writing the
    result back mutates exactly one field and preserves every reserved byte.
    """
    _off, fmt = _PIN_FIELDS[field]
    buf = bytearray(body)
    struct.pack_into(fmt, buf, pin_field_offset(pin_index, field), value)
    return bytes(buf)


def pack_pin_field(field: str, value: int) -> bytes:
    """Return the little-endian on-wire bytes for a single pin_config *field*."""
    _off, fmt = _PIN_FIELDS[field]
    return struct.pack(fmt, value)


def write_pin_field(transport, ch_id: int, pin_index: int, field: str, value: int):
    """WRITE_CONFIG a single pin_config *field* via a minimal offset write.

    Writes only the 1-2 bytes of the named field at its absolute offset in the
    config body (rather than a full-body read-modify-write). This is the form
    the hub can accept: a full-body write is rejected with LSTP_TOO_LARGE, and
    the accepted config-write size is small and inconsistent (finding F12).
    Returns ``(status, resp)`` without raising, so callers can branch on the
    device's response.
    """
    return ch0.request_write_body(
        transport, ch_id, pack_pin_field(field, value), offset=pin_field_offset(pin_index, field)
    )


def read_gpio_config(transport, ch_id: int) -> GpioConfig:
    """Read and decode the GPIO channel's per-pin config table via ch0."""
    blob = ch0.read_all_config(transport, ch_id).config
    if len(blob) < _CFG_HEAD.size:
        raise proto.LstpProtocolError(
            f"ch_{ch_id}: GPIO config too short: {len(blob)} < {_CFG_HEAD.size}"
        )
    (npins,) = _CFG_HEAD.unpack_from(blob, 0)
    # Decode the descriptors that are actually present rather than trusting the
    # declared count. A device whose config response caps below npins x PIN_SIZE
    # (and which cannot page the rest, e.g. because it ignores the read offset)
    # would otherwise make every GPIO test error out in fixture setup. The
    # declared-vs-supplied mismatch is asserted by GPIO-002 instead, so it is
    # reported once, as a real finding, rather than as a wall of setup errors.
    supplied = max(0, (len(blob) - _CFG_HEAD.size) // PIN_SIZE)
    pins = []
    for i in range(min(npins, supplied)):
        start = _CFG_HEAD.size + i * PIN_SIZE
        pins.append(_parse_pin(i, blob[start : start + PIN_SIZE]))
    return GpioConfig(npins=npins, pins=tuple(pins))


# --------------------------------------------------------------------------
# GPIO commands
# --------------------------------------------------------------------------


def get_value(transport, ch_id: int, pin: int) -> int:
    """GET_VALUE: read a pin's logical level (0/1)."""
    _status, body = transport.request(ch_id, GpioCmd.GET_VALUE, _GET_VALUE_REQ.pack(pin & 0xFFFF))
    if len(body) < _GET_VALUE_RESP.size:
        raise proto.LstpProtocolError(
            f"ch_{ch_id}: GET_VALUE reply {len(body)} < {_GET_VALUE_RESP.size}"
        )
    (value,) = _GET_VALUE_RESP.unpack_from(body)
    return value


def set_value(transport, ch_id: int, pin: int, value: int) -> None:
    """SET_VALUE: drive an output pin (value coerced to 0/1)."""
    transport.request(
        ch_id, GpioCmd.SET_VALUE, _SET_VALUE_REQ.pack(pin & 0xFFFF, 1 if value else 0)
    )


def get_irq_config(transport, ch_id: int, pin: int) -> int:
    """GET_IRQ_CONFIG: read a pin's IRQ type (:class:`IrqType`)."""
    _status, body = transport.request(
        ch_id, GpioCmd.GET_IRQ_CONFIG, _GET_IRQ_REQ.pack(pin & 0xFFFF)
    )
    if len(body) < _GET_IRQ_RESP.size:
        raise proto.LstpProtocolError(
            f"ch_{ch_id}: GET_IRQ_CONFIG reply {len(body)} < {_GET_IRQ_RESP.size}"
        )
    (irq_type,) = _GET_IRQ_RESP.unpack_from(body)
    return irq_type


def set_irq_config(transport, ch_id: int, pin: int, irq_type: int) -> None:
    """SET_IRQ_CONFIG: set a pin's IRQ trigger type."""
    transport.request(
        ch_id, GpioCmd.SET_IRQ_CONFIG, _SET_IRQ_REQ.pack(pin & 0xFFFF, irq_type & 0xFF)
    )


def pack_led_pattern(pin: int, repeats: int, steps: list[tuple[int, int]]) -> bytes:
    """Encode a SET_LED_PATTERN payload: pin, repeats, then (brightness, ms) steps."""
    out = _LED_REQ_HEAD.pack(pin & 0xFFFF, repeats & 0xFFFFFFFF, len(steps) & 0xFF)
    for brightness, time_ms in steps:
        out += _LED_STEP.pack(brightness & 0xFF, time_ms & 0xFFFFFFFF)
    return out


def parse_irq_event(body: bytes) -> tuple[int, int]:
    """Decode an IRQ_EVENT payload into ``(pin, value)``.

    Shared by the blocking :func:`read_irq_event` path and the mux event path
    (which demultiplexes the frame itself and passes only the payload).
    """
    if len(body) < _IRQ_EVENT.size:
        raise proto.LstpProtocolError(f"IRQ_EVENT payload {len(body)} < {_IRQ_EVENT.size}")
    pin, value = _IRQ_EVENT.unpack_from(body)
    return pin, value


def read_irq_event(transport, *, ch_id: int, timeout_ms: int = 1000):
    """Wait for one unsolicited GPIO IRQ_EVENT; return ``(pin, value)`` or None."""
    got = transport.read_unsolicited(ch_id=ch_id, cmd=GpioCmd.IRQ_EVENT, timeout_ms=timeout_ms)
    if got is None:
        return None
    _hdr, body = got
    return parse_irq_event(body)
