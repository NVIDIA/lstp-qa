# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Per-target deviation registry (shared by the driver and wire suites).
#
# Lives next to ``board_config.py`` so both suites import the same module. The
# suite always asserts SADD-correct behaviour. When a device is seen to deviate,
# the test asks this registry whether that deviation is *declared* for the
# target under test, via the board YAML's ``known_deviations`` section.
#
#   declared    -> xfail, naming the finding. A known, triaged deviation.
#   undeclared  -> hard failure. Either a new defect, or a target inheriting
#                  another part's quirk. Both need a human.
#
# The point is regression control. With deviations recorded per target, each board
# YAML becomes an explicit, reviewable compliance record for one part, and a fresh
# firmware bug cannot hide inside a green-looking xfail that someone wrote for a
# different device.
#
# A declaration also carries a *disposition*, because "we accept this forever" and
# "this is broken and must be fixed" are different statements that both need to
# keep CI unblocked while a part stabilises:
#
#   status: open      -> an open defect. xfailed only so it does not block CI;
#                        the declaration is expected to be deleted once fixed.
#   status: accepted  -> a deliberate, reviewed waiver for this part.
#
# Board YAML accepts any of these forms; a bare string or id defaults to *open*,
# which is the right default while a part is still being stabilised:
#
#   known_deviations:
#     F1: "bulk-OUT framed per USB packet; overflow packet re-parsed"
#     F2:
#       status: open
#       note: "only the first LSTP frame per USB packet is processed"
#       ticket: LSTP-1234
#     F3:
#       status: accepted
#       note: "MMIO config is read-only by design on this part"
#
#   known_deviations: [F1, F2]
#   known_deviations: F12          # single bare id (open)
#
# Deviations that are unsafe to *observe* (probing them wedges the device until a
# power cycle) use :func:`unsafe_to_probe`, which reports without touching the
# device -- but only for a target that declares the finding, so a fixed part is
# never permanently assumed broken.

from __future__ import annotations

import re
from dataclasses import dataclass

import pytest

# A deviation message names its finding as "finding <ID>:". Anchoring on that
# phrase (rather than matching an id shape anywhere in the text) is what lets a
# finding id be target-qualified, e.g. "E4131-1": messages are full of SADD
# requirement ids of the same shape (GPIO-013, I2C-014), and a looser pattern
# would happily pick one of those up instead.
_FINDING_RE = re.compile(r"\bfinding\s+([^\s:]+)\s*:")

OPEN = "open"
ACCEPTED = "accepted"
_STATUSES = (OPEN, ACCEPTED)


@dataclass(frozen=True)
class Declaration:
    """One target's declaration of one finding."""

    fid: str
    status: str = OPEN
    note: str = ""
    ticket: str = ""

    @property
    def is_open(self) -> bool:
        return self.status == OPEN

    def headline(self) -> str:
        """How this declaration reads in a test verdict."""
        if self.is_open:
            ref = f", {self.ticket}" if self.ticket else ""
            return f"OPEN DEFECT {self.fid} (xfailed so it does not block CI{ref})"
        return f"ACCEPTED deviation {self.fid}"


_declared: dict[str, Declaration] = {}
_observed: set[str] = set()
_undeclared: set[str] = set()
_target: str = "(unset)"


def _parse(fid: str, spec) -> Declaration:
    """Build a Declaration from any of the accepted YAML spellings."""
    if isinstance(spec, dict):
        status = str(spec.get("status", OPEN)).strip().lower()
        if status not in _STATUSES:
            raise pytest.UsageError(
                f"known_deviations[{fid}].status must be one of "
                f"{', '.join(_STATUSES)}, got {status!r}"
            )
        return Declaration(
            fid=fid,
            status=status,
            note=str(spec.get("note") or ""),
            ticket=str(spec.get("ticket") or ""),
        )
    # Bare string (or nothing): an open defect, per the stabilisation default.
    return Declaration(fid=fid, status=OPEN, note=str(spec or ""))


def configure(target: str | None, board_cfg: dict | None) -> None:
    """Load the declared deviations for the target under test."""
    global _target
    _target = target or "(unknown target)"
    _declared.clear()
    _observed.clear()
    _undeclared.clear()
    raw = (board_cfg or {}).get("known_deviations") or {}
    if isinstance(raw, dict):
        items = raw.items()
    elif isinstance(raw, str):
        # A bare string is one finding id, not an iterable of characters.
        items = ((raw, None),)
    else:
        items = ((k, None) for k in raw)
    for key, spec in items:
        fid = str(key).strip()
        if not fid:
            raise pytest.UsageError(
                f"known_deviations entries must be non-empty finding ids (got {key!r})"
            )
        _declared[fid] = _parse(fid, spec)


def target() -> str:
    """Name of the target under test, for messages."""
    return _target


def is_declared(fid: str) -> bool:
    """Whether *fid* is declared for the target under test."""
    return fid in _declared


def declared_ids() -> tuple[str, ...]:
    return tuple(sorted(_declared))


def unobserved_ids() -> tuple[str, ...]:
    """Declared findings this run never saw -- possibly fixed, possibly untested."""
    return tuple(sorted(set(_declared) - _observed))


def undeclared_ids() -> tuple[str, ...]:
    """Deviations seen this run that the target does not declare (hard failures)."""
    return tuple(sorted(_undeclared))


def report_rows() -> tuple[dict, ...]:
    """Per-finding record of this run, for the terminal summary and artifacts."""
    rows = [
        {
            "finding": d.fid,
            "status": d.status,
            "observed": d.fid in _observed,
            "ticket": d.ticket,
            "note": d.note,
        }
        for d in sorted(_declared.values(), key=lambda d: d.fid)
    ]
    rows += [
        {
            "finding": fid,
            "status": "undeclared",
            "observed": True,
            "ticket": "",
            "note": "seen this run but not declared for this target",
        }
        for fid in sorted(_undeclared)
    ]
    return tuple(rows)


def _finding_id(message: str) -> str:
    """Extract the finding id a deviation message names."""
    found = _FINDING_RE.search(message)
    if not found:
        raise pytest.UsageError(
            "deviation message must name its finding id as 'finding <ID>: ...' "
            "(e.g. 'finding F12: ...' or 'finding E4131-1: ...'), got: "
            f"{message[:120]!r}"
        )
    return found.group(1)


def declared_note(fid: str) -> str:
    """Record *fid* and return its board note, or an empty string if undeclared."""
    decl = _declared.get(fid)
    if decl is None:
        return ""
    _observed.add(fid)
    return decl.note or fid


def xfail(message: str) -> None:
    """Report an observed deviation: xfail when declared, fail when not.

    Drop-in replacement for ``pytest.xfail`` at a deviation site. The *message*
    must name its finding id, which is what decides the verdict.
    """
    fid = _finding_id(message)
    _observed.add(fid)
    decl = _declared.get(fid)
    if decl is not None:
        detail = f" -- {decl.note}" if decl.note else ""
        pytest.xfail(f"{decl.headline()} on {_target}{detail}: {message}")
    _undeclared.add(fid)
    pytest.fail(
        f"UNDECLARED deviation {fid} on target {_target}: {message}\n\n"
        f"The device deviates from SADD here, but {_target}'s board YAML does not "
        f"list {fid} under known_deviations. Either this is a new defect (raise it), "
        f"or it is a known one that has to be declared for this target before the "
        f"suite will accept it as expected behaviour."
    )


def unsafe_to_probe(fid: str, message: str) -> None:
    """Report a declared deviation *without* probing for it; otherwise return.

    For deviations whose observation is itself damaging -- e.g. a flag toggle that
    wedges a bus until a power cycle. When the target declares *fid* the test
    xfails having touched nothing. When it does not, this returns so the caller
    runs the real check: a part that fixed the defect must be able to prove it.
    """
    decl = _declared.get(fid)
    if decl is not None:
        _observed.add(fid)
        detail = f" -- {decl.note}" if decl.note else ""
        pytest.xfail(
            f"{decl.headline()} on {_target}{detail}: {message} (not probed: "
            "observing this deviation damages the device until a power cycle)"
        )
