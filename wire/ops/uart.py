# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L2 -- UART channel operations over the wire.
#
# Encodes the LSTP UART command set. Mirrors the kernel driver's ``lstp-uart.c``
# wire layout exactly. Depends only on the pure protocol layer and ch0 ops; the
# transport is passed in (duck-typed), so this module needs no USB backend and
# stays importable without hardware.
#
# On-wire layout (little-endian, packed):
#   WRITE (host->dev TX)   req: u8 data[]              resp: (empty; SUCCESS/NACK)
#   WRITE (dev->host RX)   unsolicited req: u8 data[]  -> host replies with a
#                          zero-payload response header carrying a status byte.
#
# The command byte is  [7]=req/resp  [6:2]=tags  [1:0]=command(=WRITE 0):
#   host->dev tag: GEN_BREAK (0x08)
#   dev->host tags: BREAK_DET (0x10), TX_OVERRUN (0x20), CARRIER_DOWN (0x40)
#
# ch0 UART config = __le32 speed; u8 data_bits; u8 stop_bits; u8 parity_flow
#   parity_flow: [3:0] parity (:class:`Parity`), [7:4] flow (:class:`Flow`).

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

import lstp_proto as proto
from ops import ch0

CMD_MASK = 0x03


class UartCmd(IntEnum):
    WRITE = 0x00


# Tag bits OR'd into the command byte.
TAG_GEN_BREAK = 0x08  # host -> dev: send a break
TAG_BREAK_DET = 0x10  # dev -> host: break detected
TAG_TX_OVERRUN = 0x20  # dev -> host: TX data dropped (RX overrun on the link)
TAG_CARRIER_DOWN = 0x40  # dev -> host: carrier lost


class Parity(IntEnum):
    NONE = 0
    ODD = 1
    EVEN = 2
    MARK = 3
    SPACE = 4


class Flow(IntEnum):
    NONE = 0
    XONXOFF = 1
    RTSCTS = 2
    DTRDSR = 3


# __le32 speed; u8 data_bits; u8 stop_bits; u8 parity_flow  (7 bytes)
_CONFIG = struct.Struct("<IBBB")
CONFIG_SIZE = _CONFIG.size


@dataclass(frozen=True)
class UartConfig:
    speed: int
    data_bits: int
    stop_bits: int
    parity: int
    flow: int


@dataclass(frozen=True)
class RxFrame:
    """A device->host UART frame: received bytes plus decoded status tags."""

    data: bytes
    break_det: bool
    tx_overrun: bool
    carrier_down: bool


# --------------------------------------------------------------------------
# Config (read via ch0 on the UART channel)
# --------------------------------------------------------------------------


def read_config(transport, ch_id: int) -> UartConfig:
    """Read and decode the UART channel's ch0 config block."""
    blob = ch0.read_all_config(transport, ch_id).config
    if len(blob) < CONFIG_SIZE:
        raise proto.LstpProtocolError(
            f"ch_{ch_id}: UART config too short: {len(blob)} < {CONFIG_SIZE}"
        )
    speed, data_bits, stop_bits, parity_flow = _CONFIG.unpack_from(blob, 0)
    return UartConfig(
        speed=speed,
        data_bits=data_bits,
        stop_bits=stop_bits,
        parity=parity_flow & 0x0F,
        flow=(parity_flow >> 4) & 0x0F,
    )


# --------------------------------------------------------------------------
# TX (host -> device)
# --------------------------------------------------------------------------


def request_write(transport, ch_id: int, data: bytes) -> tuple[int, bytes]:
    """UART TX WRITE returning ``(status, resp)`` without raising.

    Firmware NACKs when its TX FIFO is full; callers that care about
    backpressure should inspect the status rather than let it raise.
    """
    return transport.request(ch_id, UartCmd.WRITE, bytes(data), raise_on_error=False)


def write(transport, ch_id: int, data: bytes) -> None:
    """UART TX WRITE that raises on non-SUCCESS."""
    transport.request(ch_id, UartCmd.WRITE, bytes(data))


def gen_break(transport, ch_id: int) -> tuple[int, bytes]:
    """Ask the device to generate a line break (WRITE | GEN_BREAK, no data)."""
    return transport.request(ch_id, UartCmd.WRITE | TAG_GEN_BREAK, b"", raise_on_error=False)


# --------------------------------------------------------------------------
# RX (device -> host): unsolicited WRITE frames + the required ack response
# --------------------------------------------------------------------------


def send_rx_ack(transport, ch_id: int, status: int = proto.Status.SUCCESS) -> None:
    """Acknowledge a received RX frame with a zero-payload response header.

    The firmware expects a response for every unsolicited RX packet (the driver
    NACKs when its buffer is full so firmware retries). Mirroring that here
    keeps the link from backing up during sustained RX.
    """
    transport.send_raw(proto.pack_header(ch_id, status, 0, is_response=True))


def read_rx(transport, ch_id: int, *, timeout_ms: int = 1000, ack: bool = True) -> RxFrame | None:
    """Read one unsolicited UART RX frame; ack it (SUCCESS) unless disabled.

    Returns an :class:`RxFrame` (data + decoded tags) or None on timeout.
    """
    got = transport.read_unsolicited(ch_id=ch_id, cmd=None, timeout_ms=timeout_ms)
    if got is None:
        return None
    hdr, body = got
    if (hdr.code & CMD_MASK) != UartCmd.WRITE:
        raise proto.LstpProtocolError(f"ch_{ch_id}: unexpected UART RX cmd 0x{hdr.code:02x}")
    if ack:
        send_rx_ack(transport, ch_id)
    return RxFrame(
        data=body,
        break_det=bool(hdr.code & TAG_BREAK_DET),
        tx_overrun=bool(hdr.code & TAG_TX_OVERRUN),
        carrier_down=bool(hdr.code & TAG_CARRIER_DOWN),
    )


def read_rx_until(
    transport, ch_id: int, want: int, *, timeout_ms: int = 2000, ack: bool = True
) -> RxFrame:
    """Collect RX frames until *want* data bytes arrive or the timeout elapses.

    Returns a synthetic :class:`RxFrame` whose ``data`` is the concatenation of
    everything received; tag flags are OR-reduced across the collected frames.
    """
    import time

    deadline = time.monotonic() + timeout_ms / 1000.0
    chunks: list[bytes] = []
    total = 0
    brk = ovr = dcd = False
    while total < want:
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            break
        frame = read_rx(transport, ch_id, timeout_ms=remaining_ms, ack=ack)
        if frame is None:
            break
        chunks.append(frame.data)
        total += len(frame.data)
        brk |= frame.break_det
        ovr |= frame.tx_overrun
        dcd |= frame.carrier_down
    return RxFrame(data=b"".join(chunks), break_det=brk, tx_overrun=ovr, carrier_down=dcd)
