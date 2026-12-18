# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Soft checks: every check of a test runs, and the failures are reported together.

The test specification reports a check on its own, by requirement, so one failing check must not
hide the others in the same test.  The ``check`` fixture (see ``conftest.py``) hands one
``Checks`` object to the test; a hook in ``conftest.py`` calls ``assert_all`` after the test body,
also when the body stopped with an exception.  The same hook records every check, passed or
failed, as a ``check`` property of the test in the XUnit file (``report_lines``): a passing test
would otherwise leave no trace of what it checked.

A requirement id must look like ``USB-001`` and, when the inventory of the suite is known, be one
that a test header covers (``utils/inventory.py``): a mistyped id would otherwise report a check
against a requirement that does not exist.

    check.equal("USB-001", interface.class_triple, OBMF_CLASS_TRIPLE)
    check.at_least("USB-011", functional.w_max_wr_transfer_size, 74)
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from utils.inventory import all_headers

REQUIREMENT_SHAPE = re.compile(r"[A-Z][A-Z0-9]*-\d+")


@cache
def known_requirements(root: Path) -> frozenset[str]:
    """Every requirement id that a test header under ``root`` covers; empty without a suite."""
    return frozenset(req for header in all_headers(root) for req in header.requirements)


class KnownIssue(AssertionError):
    """Only checks matching the marked driver's known outcome failed."""


@dataclass(frozen=True)
class CheckResult:
    req: str
    ok: bool
    what: str
    expected: str
    actual: str
    known_issue: bool = False

    def __str__(self) -> str:
        what = f"{self.what}: " if self.what else ""
        return f"{self.req}: {what}expected {self.expected}, actual {self.actual}"

    def report_line(self) -> str:
        """The check as the report shows it: ``USB-001 pass: what`` or ``USB-001 fail: what: ...``.

        A passed check says what was checked (the expectation when ``what`` is empty); a failed
        one adds what was expected and what was found.
        """
        if self.ok:
            return f"{self.req} pass: {self.what or f'expected {self.expected}'}"
        what = f"{self.what}: " if self.what else ""
        return f"{self.req} fail: {what}expected {self.expected}, actual {self.actual}"


class Checks:
    """Collects the result of each check, keyed by requirement id (``"USB-004"``).

    ``known`` is the set of requirement ids that exist; without it only the shape of an id is
    checked.  An id that is refused raises ``ValueError`` where the check is written.
    """

    def __init__(self, known: Collection[str] | None = None) -> None:
        self.results: list[CheckResult] = []
        self._known = known

    def _validate(self, req: str) -> None:
        if not REQUIREMENT_SHAPE.fullmatch(req):
            raise ValueError(f"{req!r} is not a requirement id; they look like 'USB-001'")
        if self._known is not None and req not in self._known:
            raise ValueError(f"{req!r} is not covered by the header of any test: a typo?")

    def _record(
        self, req: str, ok: bool, what: str, expected: str, actual: Any, known_issue: bool = False
    ) -> None:
        self._validate(req)
        self.results.append(CheckResult(req, bool(ok), what, expected, repr(actual), known_issue))

    def equal(
        self, req: str, actual: Any, expected: Any, what: str = "", *, known_issue: bool = False
    ) -> None:
        self._record(req, actual == expected, what, repr(expected), actual, known_issue)

    def true(self, req: str, condition: bool, what: str, *, known_issue: bool = False) -> None:
        """``what`` says what was expected; it is the failure message."""
        self._record(req, condition, what, "true", bool(condition), known_issue)

    def at_least(self, req: str, value: float, minimum: float, what: str = "") -> None:
        self._record(req, value >= minimum, what, f">= {minimum}", value)

    def at_most(self, req: str, value: float, maximum: float, what: str = "") -> None:
        self._record(req, value <= maximum, what, f"<= {maximum}", value)

    def in_range(self, req: str, value: float, low: float, high: float, what: str = "") -> None:
        """``low <= value <= high``."""
        self._record(req, low <= value <= high, what, f"{low}..{high}", value)

    def one_of(self, req: str, value: Any, allowed: Collection[Any], what: str = "") -> None:
        self._record(req, value in allowed, what, f"one of {sorted(allowed)}", value)

    def failures(self) -> list[str]:
        """One line per failed check: requirement id, what, expected, actual."""
        return [str(result) for result in self.results if not result.ok]

    def report_lines(self) -> list[str]:
        """One line per check, passed or failed, in the order they ran (see ``report_line``)."""
        return [result.report_line() for result in self.results]

    def assert_all(self, stopped_by: BaseException | None = None) -> None:
        """Fail the test with every failed check listed; do nothing if all passed.

        ``stopped_by`` is the exception that ended the test body early (a skip, an error): the
        failure names it and carries it as its cause, so that neither the failed checks nor the
        reason the test stopped is lost.
        """
        failed = self.failures()
        if not failed:
            return
        message = f"{len(failed)} of {len(self.results)} checks failed:\n" + "\n".join(failed)
        if stopped_by is not None:
            message += f"\nThe test then stopped with {type(stopped_by).__name__}: {stopped_by}"
        elif all(result.ok or result.known_issue for result in self.results):
            raise KnownIssue(message)
        raise pytest.fail.Exception(message, pytrace=False) from stopped_by
