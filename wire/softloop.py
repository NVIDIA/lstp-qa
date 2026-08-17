# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Safe helpers for exercising the LSTP UART channel when its far end is a live
# serial console (a login getty) rather than a passive hardware loopback.
#
# On a hub-in-a-host rig the UART TX/RX pair is commonly cabled to one of the
# host's own UARTs, which runs a kernel console + getty. That peer still echoes
# bytes (so the TX->RX data path round-trips), but it is a *login prompt*: a
# CR/LF submits whatever we transmitted as a username. To use it as a "soft"
# loopback without ever risking a login -- and without touching the getty or any
# system config -- these helpers enforce two invariants:
#
#   1. Never transmit CR (0x0d) or LF (0x0a): nothing is ever submitted, so no
#      login attempt can occur regardless of what the console has buffered.
#   2. Bracket each exchange with Ctrl-U (VKILL): the canonical line discipline
#      clears its pending input buffer (echoing a BS/SP/BS erase run) without
#      signalling the getty, so the prompt is left clean and we never approach
#      the terminal's MAX_CANON line limit.
#
# Only printable, newline-free bytes (0x21..0x7e) survive a canonical-mode
# console verbatim, so soft loopback is limited to that alphabet. Byte-exact
# *binary* loopback needs a real hardware TX<->RX short (opt in with
# ``--uart-loopback-raw``); see the coverage doc.

from __future__ import annotations

import time

import lstp_proto as proto
from ops import uart

CR = 0x0D
LF = 0x0A
VKILL = 0x15  # Ctrl-U -- canonical kill-line
PRINT_LO = 0x21
PRINT_HI = 0x7E


def assert_no_submit(payload: bytes) -> None:
    """Guard: refuse to transmit anything that could submit to a login prompt.

    Defense-in-depth for the soft-loopback path -- a stray CR/LF in a payload
    would turn a benign echo test into a login attempt on the console peer.
    """
    if CR in payload or LF in payload:
        raise AssertionError(
            "UART soft-loopback payload contains CR/LF; refusing to transmit "
            "(would submit to the serial-console login). Use --uart-loopback-raw "
            "only with a real hardware TX<->RX short."
        )


def printable(n: int, seed: int = 0) -> bytes:
    """*n* printable, CR/LF-free bytes that echo through a console verbatim."""
    span = PRINT_HI - PRINT_LO + 1
    return bytes(PRINT_LO + ((seed + i) % span) for i in range(n))


def flush_rx(transport, ch_id: int, *, quiet_ms: int = 250, max_ms: int = 2500) -> bytes:
    """Read + ack this channel's RX frames until quiet for *quiet_ms*.

    Returns everything drained (useful for asserting on an erase/echo burst).
    Only unsolicited frames for *ch_id* are collected and ack'd -- an unrelated
    channel's unsolicited frame is not consumed as ours nor ack'd on the wrong
    channel (that would desync the other channel and miscount our echo).
    """
    deadline = time.monotonic() + max_ms / 1000.0
    quiet_deadline = time.monotonic() + quiet_ms / 1000.0
    out = bytearray()
    while time.monotonic() < deadline and time.monotonic() < quiet_deadline:
        frame = transport.try_recv_raw(timeout_ms=30)
        if frame is None:
            continue
        hdr = proto.parse_header(frame)
        if not hdr.is_response and hdr.ch_id == ch_id:
            out += frame[proto.HEADER_SIZE : proto.HEADER_SIZE + hdr.length]
            uart.send_rx_ack(transport, ch_id)
        quiet_deadline = time.monotonic() + quiet_ms / 1000.0
    return bytes(out)


def clear_line(transport, ch_id: int, *, strict: bool = True) -> None:
    """Empty the console's canonical input buffer with Ctrl-U (no submit).

    Drains any still-arriving echo first so the Ctrl-U ``WRITE`` reads its own
    response rather than a stray unsolicited RX echo frame, then drains the
    BS/SP/BS erase burst the kill-line produces.

    The Ctrl-U ``WRITE`` status is checked: a rejected kill-line leaves the
    console buffer in an unknown state, so a following echo comparison would
    report a bogus payload mismatch instead of the real cause. Teardown paths
    pass ``strict=False`` -- raising from a finalizer would mask the failure the
    test was actually reporting.
    """
    flush_rx(transport, ch_id, quiet_ms=120, max_ms=2000)
    status, _ = uart.request_write(transport, ch_id, bytes([VKILL]))
    if status != proto.Status.SUCCESS and strict:
        raise AssertionError(
            f"UART clear-line (Ctrl-U) write -> {proto.Status(status).name}; "
            "cannot guarantee a clean console buffer"
        )
    flush_rx(transport, ch_id, quiet_ms=150, max_ms=1500)


def soft_loopback(
    transport, ch_id: int, payload: bytes, *, timeout_ms: int = 3000, attempts: int = 3
) -> bytes:
    """Clear the line, transmit *payload*, and return exactly the echoed bytes.

    Enforces the no-CR/LF guard and resets the console buffer first so the echo
    is exactly ``len(payload)`` bytes. This rig's peer is a getty *console*, so a
    Ctrl-U erase burst (``\\b \\b`` per pending char) echoes asynchronously and
    can straggle into the payload-echo read -- and its embedded space (0x20) is
    indistinguishable, byte-wise, from a real space in the payload, so it cannot
    be filtered by content alone. Instead, when the echo does not match the
    transmitted payload the whole exchange is retried up to *attempts* times
    (each retry re-clears the line and drains stale echo first). Transient
    console noise clears on a retry; genuine data corruption mismatches on every
    attempt and is returned to the caller, so the retry never hides a real
    mismatch.
    """
    assert_no_submit(payload)
    echoed = b""
    for _ in range(max(1, attempts)):
        clear_line(transport, ch_id)
        # Discard any straggling erase-burst echo still in flight before TX so it
        # is not miscounted as part of the payload echo.
        transport.drain()
        status, _ = uart.request_write(transport, ch_id, payload)
        if status != proto.Status.SUCCESS:
            raise AssertionError(f"UART TX {len(payload)} B -> {proto.Status(status).name}")
        echoed = uart.read_rx_until(transport, ch_id, len(payload), timeout_ms=timeout_ms).data
        if echoed == payload:
            return echoed
    return echoed


# --------------------------------------------------------------------------
# Mux-aware variants: the ChannelMux reader owns bulk-IN, so RX echo frames
# arrive on the per-channel *event* queue and are ack'd via mux.send_raw. These
# let the multichannel/concurrency tests drive the console peer just as safely.
# --------------------------------------------------------------------------


def _mux_drain_echo(mux, ch_id: int, *, quiet_ms: int = 150, max_ms: int = 2000) -> bytes:
    """Read + ack UART RX event frames until the line is quiet for *quiet_ms*."""
    deadline = time.monotonic() + max_ms / 1000.0
    quiet = time.monotonic() + quiet_ms / 1000.0
    out = bytearray()
    while time.monotonic() < deadline and time.monotonic() < quiet:
        ev = mux.read_event(ch_id, timeout_ms=30)
        if ev is None:
            continue
        _hdr, body = ev
        out += body
        mux.send_raw(proto.pack_header(ch_id, proto.Status.SUCCESS, 0, is_response=True))
        quiet = time.monotonic() + quiet_ms / 1000.0
    return bytes(out)


def mux_clear_line(mux, ch_id: int, *, strict: bool = True) -> None:
    """Ctrl-U line reset over the mux (drains + acks the erase burst).

    Mirrors :func:`clear_line`: the Ctrl-U ``WRITE`` status is checked so a
    rejected kill-line fails here rather than surfacing later as a phantom echo
    mismatch. See that function for the ``strict=False`` teardown case.
    """
    _mux_drain_echo(mux, ch_id, quiet_ms=120, max_ms=2000)
    status, _ = mux.request(ch_id, uart.UartCmd.WRITE, bytes([VKILL]), raise_on_error=False)
    if status != proto.Status.SUCCESS and strict:
        raise AssertionError(
            f"UART clear-line (Ctrl-U) write -> {proto.Status(status).name}; "
            "cannot guarantee a clean console buffer"
        )
    _mux_drain_echo(mux, ch_id, quiet_ms=150, max_ms=1500)


def mux_soft_loopback(mux, ch_id: int, payload: bytes, *, timeout_ms: int = 3000) -> bytes:
    """Safe soft loopback over the mux: clear, transmit, return echoed bytes."""
    assert_no_submit(payload)
    mux_clear_line(mux, ch_id)
    status, _ = mux.request(ch_id, uart.UartCmd.WRITE, payload, raise_on_error=False)
    if status != proto.Status.SUCCESS:
        raise AssertionError(f"UART TX {len(payload)} B -> {proto.Status(status).name}")
    got = bytearray()
    deadline = time.monotonic() + timeout_ms / 1000.0
    while len(got) < len(payload) and time.monotonic() < deadline:
        ev = mux.read_event(ch_id, timeout_ms=300)
        if ev is None:
            break
        _hdr, body = ev
        got += body
        mux.send_raw(proto.pack_header(ch_id, proto.Status.SUCCESS, 0, is_response=True))
    return bytes(got)
