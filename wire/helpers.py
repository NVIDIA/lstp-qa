# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Shared assertion helpers for the raw (libusb) LSTP wire suite.
#
# Keeps the status-checking boilerplate out of the individual test modules so
# they read as intent ("this request must be rejected") rather than plumbing.
# Pure helpers -- they take a duck-typed transport and never touch USB directly.

from __future__ import annotations

from collections.abc import Iterable

import lstp_proto as proto

# Any non-SUCCESS status is a "rejection". Individual tests narrow this to the
# specific status they require (e.g. only TOO_LARGE) via ``allow=``.
REJECT_STATUSES: frozenset[int] = frozenset(s for s in proto.Status if s != proto.Status.SUCCESS)


def _status_name(status: int) -> str:
    try:
        return proto.Status(status).name
    except ValueError:
        return f"UNKNOWN(0x{status:02x})"


def _names(statuses: Iterable[int]) -> str:
    return "{" + ", ".join(sorted(_status_name(s) for s in statuses)) + "}"


def send(
    transport,
    ch_id: int,
    cmd: int,
    payload: bytes = b"",
    *,
    allow: Iterable[int],
    timeout_ms: int | None = None,
) -> tuple[int, bytes]:
    """Issue one exchange and assert the status is in *allow*.

    Returns ``(status, body)``. Never raises :class:`LstpStatusError` -- the
    caller states the acceptable status set explicitly, which is what makes
    negative tests readable.
    """
    allow = frozenset(allow)
    kwargs = {} if timeout_ms is None else {"timeout_ms": timeout_ms}
    status, body = transport.request(ch_id, cmd, payload, raise_on_error=False, **kwargs)
    assert status in allow, (
        f"ch_{ch_id} cmd 0x{cmd:02x}: got {_status_name(status)}, expected one of {_names(allow)}"
    )
    return status, body


def expect_success(transport, ch_id: int, cmd: int, payload: bytes = b"", **kwargs) -> bytes:
    """Assert the exchange succeeds; return the response body."""
    _status, body = send(transport, ch_id, cmd, payload, allow={proto.Status.SUCCESS}, **kwargs)
    return body


def expect_reject(
    transport,
    ch_id: int,
    cmd: int,
    payload: bytes = b"",
    *,
    allow: Iterable[int] = REJECT_STATUSES,
    **kwargs,
) -> int:
    """Assert the exchange is rejected; return the (non-SUCCESS) status.

    *allow* defaults to "any non-SUCCESS status"; narrow it when the protocol
    mandates a specific one (e.g. ``allow={proto.Status.TOO_LARGE}``).
    """
    allow = frozenset(allow)
    assert proto.Status.SUCCESS not in allow, "expect_reject cannot allow SUCCESS"
    status, _body = send(transport, ch_id, cmd, payload, allow=allow, **kwargs)
    return status
