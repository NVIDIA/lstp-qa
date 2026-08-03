# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L2 -- channel 0 (management) operations over the wire.
#
# ch0 config read/write and channel discovery expressed as libusb command
# sequences. Depends only on the pure protocol layer; the transport is passed
# in (duck-typed) so this module needs no USB backend and stays importable
# without hardware.

from __future__ import annotations

import contextlib
import warnings
from dataclasses import dataclass

import lstp_proto as proto


@dataclass(frozen=True)
class ReadConfigResult:
    desc: proto.ChDesc
    config: bytes


@dataclass(frozen=True)
class DiscoveredChannel:
    ch_id: int
    ch_type: int
    name: str
    enabled: bool

    @property
    def type_name(self) -> str:
        try:
            return proto.ChannelType(self.ch_type).name
        except ValueError:
            return f"RESERVED(0x{self.ch_type:02x})"


@dataclass(frozen=True)
class Discovery:
    lstp_version: int
    intf_name: str
    num_channels: int  # excludes ch0
    channels: tuple[DiscoveredChannel, ...]


# ch0 config offsets are u16, so a whole config cannot exceed this. Bounds the
# assembly loop even if a channel keeps answering with fresh bytes.
_CONFIG_ASSEMBLY_MAX = 0x10000


def _max_config_len(transport) -> int:
    """Largest ch_config[] slice that fits one RX packet."""
    return transport.bulk_rx_size - proto.HEADER_SIZE - proto.CH0_READ_RESP_HEAD_SIZE


def max_config_len(transport) -> int:
    """Public wrapper: largest ch_config[] slice fitting one RX packet."""
    return _max_config_len(transport)


def request_read_config(transport, ch_id: int, offset: int, length: int) -> tuple[int, bytes]:
    """Raw ch0 READ_CONFIG returning ``(status, body)`` without raising.

    Low-level primitive for negative tests that need to inspect the status of
    an out-of-range offset / bad channel id / oversized read. *length* is sent
    verbatim (no per-packet clamping, no deprecated-max fallback).
    """
    req = proto.pack_ch0_read_req(ch_id, offset, length)
    return transport.request(0, proto.Ch0Cmd.READ_CONFIG, req, raise_on_error=False)


def read_all_config(transport, ch_id: int) -> ReadConfigResult:
    """Read a channel's full ch_config[], assembling across RX packets.

    ``read_config`` returns at most one packet's worth; this keeps reading at
    successive offsets until the channel reports no more bytes, so callers (e.g.
    the GPIO pin table) get the complete blob regardless of packet size.

    End-of-config is "this offset returned nothing", *not* "this response was
    shorter than the packet maximum": firmware is free to end a response on a
    record boundary instead of filling the packet, and treating that as the end
    silently truncates the table (e.g. a 17-pin GPIO map ending after 10 pins
    because 1 + 10 x 48 lands 9 bytes short of the packet limit).
    """
    first = read_config(transport, ch_id, 0, proto.READ_CONFIG_MAX)
    chunks = [first.config]
    total = len(first.config)
    while chunks[-1] and total < _CONFIG_ASSEMBLY_MAX:
        try:
            nxt = read_config(transport, ch_id, total, proto.READ_CONFIG_MAX)
        except proto.LstpStatusError:
            # Channel doesn't honor nonzero-offset reads (finding F3): the
            # first whole-config read already returned everything it can give.
            break
        if not nxt.config:
            break
        if len(chunks) == 1 and nxt.config == chunks[0]:
            # Offset ignored: the second read replayed the first slice, so
            # paging cannot make progress and would loop on the same bytes.
            break
        chunks.append(nxt.config)
        total += len(nxt.config)
    return ReadConfigResult(desc=first.desc, config=b"".join(chunks))


def write_desc(
    transport,
    ch_id: int,
    offset: int,
    ch_type: int,
    ch_flags: int,
    ch_name: str | bytes,
    config: bytes = b"",
    *,
    raise_on_error: bool = True,
) -> tuple[int, bytes]:
    """Send a WRITE_CONFIG with an explicit descriptor head.

    Unlike :func:`write_config` (a read-modify-write that preserves the device
    descriptor), this sends *ch_type* / *ch_flags* / *ch_name* verbatim, so
    negative tests can probe how the device reacts to an unsupported type or a
    conflicting descriptor. *ch_name* may be a ``str`` (ASCII-encoded) or the
    raw name ``bytes`` (e.g. ``desc.ch_name_raw``) for a byte-exact round-trip.
    Returns ``(status, body)``.
    """
    raw = ch_name.encode("ascii") if isinstance(ch_name, str) else ch_name
    desc = proto.pack_ch_desc(ch_type, ch_flags, raw)
    payload = proto.pack_ch0_write_req(ch_id, offset, desc, config)
    return transport.request(0, proto.Ch0Cmd.WRITE_CONFIG, payload, raise_on_error=raise_on_error)


def read_config(
    transport, ch_id: int, offset: int = 0, length: int = proto.READ_CONFIG_MAX
) -> ReadConfigResult:
    """ch0 READ_CONFIG for *ch_id*.

    ``length == READ_CONFIG_MAX`` reads up to the per-packet limit; if the
    device rejects the explicit max with LSTP_ERROR, retry once with the
    deprecated length=0 form (the documented fallback for noncompliant
    firmware).
    """
    max_cfg = _max_config_len(transport)
    config_len = max_cfg if length == proto.READ_CONFIG_MAX else length
    if length != proto.READ_CONFIG_MAX and length > max_cfg:
        raise ValueError(f"length {length} exceeds per-packet max {max_cfg}")

    req = proto.pack_ch0_read_req(ch_id, offset, config_len)
    status, body = transport.request(0, proto.Ch0Cmd.READ_CONFIG, req, raise_on_error=False)
    if status == proto.Status.ERROR and offset == 0 and length == proto.READ_CONFIG_MAX:
        req = proto.pack_ch0_read_req(ch_id, offset, proto.DEPRECATED_READ_CONFIG_MAX)
        status, body = transport.request(0, proto.Ch0Cmd.READ_CONFIG, req, raise_on_error=False)
    if status != proto.Status.SUCCESS:
        raise proto.LstpStatusError(status, ch_id, proto.Ch0Cmd.READ_CONFIG)

    if len(body) < proto.CH0_READ_RESP_HEAD_SIZE:
        raise proto.LstpProtocolError(
            f"ch_{ch_id}: READ_CONFIG reply {len(body)} < head {proto.CH0_READ_RESP_HEAD_SIZE}"
        )
    desc = proto.parse_ch_desc(body[: proto.CH0_READ_RESP_HEAD_SIZE])
    config = body[proto.CH0_READ_RESP_HEAD_SIZE :]
    return ReadConfigResult(desc=desc, config=config)


def write_config(transport, ch_id: int, offset: int, config: bytes) -> None:
    """ch0 WRITE_CONFIG: re-read desc, then write it back.

    Every WRITE_CONFIG re-sends the descriptor head, so this is a
    read-modify-write. There is no host-side lock, so callers must serialize
    concurrent writers.
    """
    current = read_config(transport, ch_id, 0, proto.READ_CONFIG_MAX)
    desc = proto.pack_ch_desc(current.desc.ch_type, current.desc.ch_flags, current.desc.ch_name_raw)
    payload = proto.pack_ch0_write_req(ch_id, offset, desc, config)
    transport.request(0, proto.Ch0Cmd.WRITE_CONFIG, payload)


def request_write_body(
    transport, ch_id: int, config: bytes, *, offset: int = 0
) -> tuple[int, bytes]:
    """WRITE_CONFIG a full config *body* under the channel's current descriptor.

    Read-modify-write that re-sends the device's own {type, flags, name} head so
    only the config payload changes, and returns ``(status, body)`` without
    raising -- the primitive the Tier-4 config tests use to program a field and
    inspect the status. Pair with :func:`config_restored` to guarantee the
    channel is put back regardless of whether the device applied the write.
    """
    cur = read_config(transport, ch_id, 0, proto.READ_CONFIG_MAX)
    desc = proto.pack_ch_desc(cur.desc.ch_type, cur.desc.ch_flags, cur.desc.ch_name_raw)
    payload = proto.pack_ch0_write_req(ch_id, offset, desc, bytes(config))
    return transport.request(0, proto.Ch0Cmd.WRITE_CONFIG, payload, raise_on_error=False)


def read_config_mode(transport):
    """Return the device config mode (:class:`proto.ConfigMode`) or ``None``.

    Issues READ_CONFIG_MODE (0x0B), a read-only query. Returns ``None`` if the
    device does not answer with a decodable 1-byte mode.
    """
    status, body = transport.request(0, proto.Ch0Cmd.READ_CONFIG_MODE, b"", raise_on_error=False)
    if status != proto.Status.SUCCESS or not body:
        return None
    try:
        return proto.ConfigMode(body[0])
    except ValueError:
        return None


def write_config_mode(transport, mode) -> int:
    """Set the device config mode via WRITE_CONFIG_MODE (0x0A); return the status.

    ``mode`` is a :class:`proto.ConfigMode`. VOLATILE (0x02) routes subsequent
    WRITE_CONFIG to RAM (power-cycle reverts); NON_VOLATILE (0x00) routes to
    Flash/OTP. Never pass FUSED_LOCKED (0x01) outside an explicitly
    destructive-gated test -- it is irreversible.
    """
    status, _ = transport.request(
        0, proto.Ch0Cmd.WRITE_CONFIG_MODE, bytes([int(mode)]), raise_on_error=False
    )
    return status


#: Session override, set by the wire conftest from the board-YAML key
#: ``UNSAFE_ignore_write_config_mode_result``. When true, :func:`volatile_config`
#: proceeds even though VOLATILE (To-RAM) mode could not be confirmed, so config
#: writes may persist to Flash/OTP. Bringup / development silicon only.
IGNORE_CONFIG_MODE_RESULT = False


@contextlib.contextmanager
def volatile_config(transport):
    """Put the device in VOLATILE (To-RAM) config mode for the duration.

    On entry, snapshots the current mode and switches to VOLATILE so any
    WRITE_CONFIG issued inside the block lands in RAM only -- a power cycle (or
    the explicit restore done by :func:`config_restored`) reverts it, so
    config-mutation tests are non-destructive. On exit the prior mode is put
    back.

    Safety: this is a test-support context manager, so if VOLATILE cannot be
    *verified* active -- the device does not report a mode (``None``) or the
    switch is not confirmed by read-back -- it ``pytest.skip``\\ s rather than
    let a WRITE_CONFIG risk a persistent (Flash/OTP) write. Yields
    :data:`proto.ConfigMode.VOLATILE` once verified.

    :data:`IGNORE_CONFIG_MODE_RESULT` (board YAML
    ``UNSAFE_ignore_write_config_mode_result``) overrides that refusal for targets
    whose firmware never confirms the switch: the block then runs and yields the
    mode actually in effect, accepting that writes may persist.
    """
    import warnings

    import pytest  # test-support CM: skip rather than risk a persistent write

    prior = read_config_mode(transport)
    switched = False
    verified = prior == proto.ConfigMode.VOLATILE
    if prior is not None and not verified:
        if write_config_mode(transport, proto.ConfigMode.VOLATILE) == proto.Status.SUCCESS:
            switched = read_config_mode(transport) == proto.ConfigMode.VOLATILE
        verified = switched
    if not verified:
        if not IGNORE_CONFIG_MODE_RESULT:
            pytest.skip(
                "device is not in, and could not be verified switched to, VOLATILE "
                "config mode (READ_CONFIG_MODE unsupported or switch unconfirmed); "
                "refusing a config-write test that could persist to Flash/OTP"
            )
        warnings.warn(
            "writing config without confirmed VOLATILE mode (device reports "
            f"{prior!r}): board YAML sets UNSAFE_ignore_write_config_mode_result, "
            "so this write may persist to Flash/OTP",
            stacklevel=3,
        )
    try:
        yield proto.ConfigMode.VOLATILE if verified else prior
    finally:
        if switched:
            write_config_mode(transport, prior)


def _restore_config(transport, ch_id: int, before: ReadConfigResult) -> None:
    """Best-effort restore of a channel's descriptor + config body.

    In VOLATILE config mode (which :func:`config_restored` guarantees) the hub
    applies a *full-body* WRITE_CONFIG: the original body is written back in one
    request. Partial/offset writes, by contrast, are ACKed but may not latch
    (finding F12), so a full-body write is the reliable restore. If the body
    still differs afterwards we fall back to per-byte offset writes and, as a
    last resort, warn naming the residual offsets rather than silently leaving
    the channel mutated. The captured descriptor {type, flags, name} is restored
    explicitly (via :func:`write_desc`), so a test that mutated the descriptor is
    reverted too, not just the config body.
    """
    desc = proto.pack_ch_desc(before.desc.ch_type, before.desc.ch_flags, before.desc.ch_name_raw)
    orig = before.config
    # Primary path: rewrite the captured descriptor head + whole body in one
    # request (applies in VOLATILE). Use the snapshot's own descriptor rather
    # than request_write_body (which re-sends the device's *current* head), so a
    # test that mutated the descriptor -- ENABLE flag, flags, name -- is reverted
    # too, not just the config body.
    write_desc(
        transport,
        ch_id,
        0,
        before.desc.ch_type,
        before.desc.ch_flags,
        before.desc.ch_name_raw,
        config=orig,
        raise_on_error=False,
    )
    try:
        cur = read_all_config(transport, ch_id).config
    except (proto.LstpProtocolError, proto.LstpStatusError):
        transport.drain()
        return
    if cur == orig:
        transport.drain()
        return
    # Fallback: rewrite only the differing bytes with minimal offset writes.
    # Writing the exact original bytes back is idempotent in content, so this
    # cannot corrupt an untouched field.
    n = min(len(cur), len(orig))
    for off in range(n):
        if cur[off] != orig[off]:
            transport.request(
                0,
                proto.Ch0Cmd.WRITE_CONFIG,
                proto.pack_ch0_write_req(ch_id, off, desc, orig[off : off + 1]),
                raise_on_error=False,
            )
    transport.drain()
    try:
        after = read_all_config(transport, ch_id).config
    except (proto.LstpProtocolError, proto.LstpStatusError):
        return
    if after != orig:
        residual = [off for off in range(min(len(after), len(orig))) if after[off] != orig[off]]
        warnings.warn(
            f"ch{ch_id}: config_restored could not fully restore the config "
            f"body; the hub rejected the restore writes (finding F12). Residual "
            f"diff at offsets {residual}.",
            stacklevel=3,
        )


@contextlib.contextmanager
def config_restored(transport, ch_id: int):
    """Capture a channel's config and restore it on exit, in VOLATILE mode.

    Safety wrapper for mutating config-write tests. It first switches the device
    to VOLATILE (To-RAM) config mode (:func:`volatile_config`), so every
    WRITE_CONFIG issued by the test lands in RAM only and a power cycle reverts
    it -- this is what makes these tests non-destructive (no Flash/OTP writes)
    and, on this hub, is also what lets config-body writes actually apply
    (finding F12: writes are refused/ignored while in the default To-Flash mode).
    It then snapshots the whole config body, yields it, restores it via
    :func:`_restore_config`, and finally restores the prior config mode. If the
    hub refuses a restore write, a warning names the residual offsets. The
    yielded :class:`ReadConfigResult` lets callers verify the restore.
    """
    with volatile_config(transport):
        before = read_all_config(transport, ch_id)
        try:
            yield before
        finally:
            _restore_config(transport, ch_id, before)


def set_enable(transport, ch_id: int, enable: bool) -> None:
    """Flip LSTP_CH_FLAG_ENABLE, keeping type/name from the device."""
    current = read_config(transport, ch_id, 0, proto.READ_CONFIG_MAX)
    flags = current.desc.ch_flags
    if enable:
        flags |= proto.CH_FLAG_ENABLE
    else:
        flags &= ~proto.CH_FLAG_ENABLE
    desc = proto.pack_ch_desc(current.desc.ch_type, flags, current.desc.ch_name_raw)
    payload = proto.pack_ch0_write_req(ch_id, 0, desc)
    transport.request(0, proto.Ch0Cmd.WRITE_CONFIG, payload)


def discover(transport) -> Discovery:
    """Enumerate channels via ch0.

    ch0's config carries {lstp_version, num_channels}; channels
    1..num_channels each report their {type, flags, name} descriptor.
    """
    ch0 = read_config(transport, 0, 0, proto.READ_CONFIG_MAX)
    if ch0.desc.ch_type != proto.ChannelType.MGMT:
        raise proto.LstpProtocolError(f"ch_0: wrong type {ch0.desc.ch_type} (expected MGMT)")
    cfg = proto.parse_ch0_config(ch0.config)
    intf_name = ch0.desc.ch_name or "LSTP"

    channels: list[DiscoveredChannel] = []
    for ch_id in range(1, cfg.num_channels + 1):
        res = read_config(transport, ch_id, 0, proto.READ_CONFIG_MAX)
        channels.append(
            DiscoveredChannel(
                ch_id=ch_id,
                ch_type=res.desc.ch_type,
                name=res.desc.ch_name,
                enabled=res.desc.enabled,
            )
        )
    return Discovery(
        lstp_version=cfg.lstp_version,
        intf_name=intf_name,
        num_channels=cfg.num_channels,
        channels=tuple(channels),
    )


# --------------------------- channel capabilities ---------------------------
#
# Config read/write support varies per channel and per firmware: MMIO here
# rejects nonzero-offset reads and WRITE_CONFIG (finding F3, read-only config),
# while GPIO/I2C/UART honor offset reads and accept WRITE_CONFIG -- both an
# idempotent descriptor write and a full config-body write, which is applied but
# *not validated* (finding F12; the earlier "GPIO rejects a config-body write"
# F4 was a misdiagnosis and is refuted on ehub). These probes let
# capability-sensitive tests target a capable channel (or skip) instead of
# assuming every channel behaves the same. All probes are side-effect-free
# (read-only, or an idempotent write of the channel's own descriptor).


def supports_desc_write(transport, ch_id: int) -> bool:
    """True if the channel accepts an idempotent descriptor-only WRITE_CONFIG."""
    try:
        cur = read_config(transport, ch_id, 0, proto.READ_CONFIG_MAX)
    except (proto.LstpStatusError, proto.LstpProtocolError):
        return False
    status, _ = write_desc(
        transport,
        ch_id,
        0,
        cur.desc.ch_type,
        cur.desc.ch_flags,
        cur.desc.ch_name_raw,
        raise_on_error=False,
    )
    return status == proto.Status.SUCCESS


def supports_partial_read(transport, ch_id: int) -> bool:
    """True if the channel honors a nonzero-offset READ_CONFIG."""
    status, _ = request_read_config(transport, ch_id, 1, 4)
    return status == proto.Status.SUCCESS


def first_partial_read_channel(discovery, transport):
    """First discovered channel honoring nonzero-offset reads, or None."""
    for ch in discovery.channels:
        if supports_partial_read(transport, ch.ch_id):
            return ch
    return None
