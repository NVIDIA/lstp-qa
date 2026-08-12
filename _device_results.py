# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Per-device test outcome tracking for the driver and wire QA suites.
#
#   board_cfg["_results"][suite][device][test] = {"outcome": ..., "detail": ...}
#
# Suite-wide checks use device key ``"*"`` (e.g. unexpected devices).

from __future__ import annotations

from collections.abc import Callable

import pytest

import _deviations

PASSED = "passed"
FAILED = "failed"
SKIPPED = "skipped"
SUITE = "*"
SETUP_ERROR_KEY = "_error"
RESULT_DETAILS = "lstp_result_details"
_DETAILS_PRINTED = "_lstp_details_printed"

# requires entry: (suite, test) same device, or (suite, test, parent_key) for child devices
Require = tuple[str, str] | tuple[str, str, Callable[[str], str]]
RequireAll = tuple[str, str]


def _outcome(board_cfg: dict, suite: str, device: str, test: str) -> str | None:
    """Return stored outcome for suite/device/test, or None if missing."""
    entry = board_cfg.get("_results", {}).get(suite, {}).get(device, {}).get(test)
    return entry.get("outcome") if isinstance(entry, dict) else None


def _dep_reason(test: str, device: str) -> str:
    """Build the standardized dependency-skip message."""
    if device == SUITE:
        return f"{test} did not pass"
    return f"{test} did not pass for device {device!r}"


def has_passed(board_cfg: dict, suite: str, device: str, test: str) -> bool:
    """True when suite/device/test was recorded as passed."""
    return _outcome(board_cfg, suite, device, test) == PASSED


def skip_unless_passed(board_cfg: dict, suite: str, device: str, test: str) -> None:
    """Skip the calling test when a recorded prerequisite did not pass."""
    if not has_passed(board_cfg, suite, device, test):
        pytest.skip(_dep_reason(test, device))


def _collapsed_skip_reason(details: list[str]) -> str | None:
    """If all skips share one cause, return one message listing the devices."""
    if not details:
        return None
    causes: list[str] = []
    devices: list[str] = []
    marker = " for device "
    for detail in details:
        if marker in detail and detail.endswith("'"):
            cause, device = detail.split(marker, 1)
            causes.append(cause)
            devices.append(device.strip("'"))
        else:
            causes.append(detail)
    if len(set(causes)) != 1:
        return None
    cause = causes[0]
    devices = list(dict.fromkeys(devices))
    if not devices:
        return cause
    if len(devices) == 1:
        return f"{cause} for device {devices[0]!r}"
    return f"{cause} for devices {devices!r}"


class DeviceRunner:
    """Run one pytest item over multiple devices and record each outcome."""

    def __init__(
        self,
        board_cfg: dict,
        suite: str,
        test: str,
        *,
        requires: list[Require] | None = None,
        requires_all: list[RequireAll] | None = None,
        skip: str | None = None,
        finding: str = "",
        request=None,
    ) -> None:
        """Track outcomes for one suite test; optional same/parent/all-device deps.

        *finding* is a deviation id: a failing aggregate is XFAIL on a board that
        declares it, and fails as usual on one that does not.
        """
        self.board_cfg = board_cfg
        self.suite = suite
        self.test = test
        self.requires = requires or []
        self.requires_all = requires_all or []
        self.skip_message = skip
        self.finding = finding
        self.request = request
        self._devices: dict[str, dict] = {}
        self._details: dict[str, list[str]] = {}

    def _label(self, device: str) -> str:
        """Display name for a device key (suite-wide uses the test name)."""
        return self.test if device == SUITE else device

    def _record(self, device: str, outcome: str, detail: str = "") -> None:
        """Store one device outcome in board_cfg and this runner's local map."""
        self.board_cfg.setdefault("_results", {}).setdefault(self.suite, {}).setdefault(device, {})[
            self.test
        ] = {"outcome": outcome, "detail": detail}
        self._devices[device] = {"outcome": outcome, "detail": detail}

    def _deps_met(self, device: str) -> str | None:
        """Return skip reason when a dependency failed, else None."""
        for req in self.requires:
            dep_device = req[2](device) if len(req) == 3 else device
            if _outcome(self.board_cfg, req[0], dep_device, req[1]) != PASSED:
                return _dep_reason(req[1], dep_device)
        for req_suite, req_test in self.requires_all:
            # Only keys that recorded *req_test* — ignore sibling keys in the suite.
            bucket = self.board_cfg.get("_results", {}).get(req_suite, {})
            ran = [tests[req_test] for tests in bucket.values() if req_test in tests]
            if ran and all(entry.get("outcome") == PASSED for entry in ran):
                continue
            return _dep_reason(req_test, SUITE)
        return None

    def failed(self, device: str, detail: str) -> None:
        """Record a setup/config failure for *device* without running a body."""
        self._record(device, FAILED, detail)

    def outcome(self, device: str) -> str | None:
        """Outcome recorded for *device* by this runner, or None if it never ran."""
        entry = self._devices.get(device)
        return entry["outcome"] if entry else None

    def add_detail(self, device: str, detail: str) -> None:
        """Attach detail to a device's PASSED line in finish()."""
        self._details.setdefault(device, []).append(detail)

    @staticmethod
    def _clean_exc(exc: BaseException) -> str:
        """Strip pytest assert noise from an exception message."""
        if isinstance(exc, AssertionError) and exc.args:
            msg = str(exc.args[0])
        else:
            msg = str(exc) or exc.__class__.__name__
        for marker in ("\nassert ", "\nassert\n"):
            if marker in msg:
                return msg.split(marker, 1)[0].rstrip() or "failed"
        return msg or "failed"

    def run(self, device: str, fn, *, when: bool = True, skip: str = "") -> None:
        """Check deps, optional *when* gate, run *fn*, record pass/fail/skip.

        ``pytest.xfail`` propagates (a part-wide deviation, not a per-device fail).
        """
        if reason := self._deps_met(device):
            self._record(device, SKIPPED, reason)
            return
        if not when:
            self._record(device, SKIPPED, skip or "skipped")
            return
        try:
            fn()
        except pytest.xfail.Exception:
            raise
        except pytest.skip.Exception as e:
            self._record(device, SKIPPED, str(e) or "skipped")
        except pytest.fail.Exception as e:
            self._record(device, FAILED, self._clean_exc(e))
        except Exception as e:  # noqa: BLE001
            self._record(device, FAILED, self._clean_exc(e))
        else:
            self._record(device, PASSED)

    def _outcome_lines(self, device: str, entry: dict, *, extra: str = "") -> list[str]:
        """Format the complete outcome block for one device."""
        label = self._label(device)
        outcome, detail = entry["outcome"], entry.get("detail") or ""
        if outcome == PASSED:
            line = f"{label}: PASSED"
            return [f"{line}: {extra}" if extra else line]
        if outcome == FAILED:
            detail_lines = [line for line in detail.splitlines() if line.strip()]
            if detail_lines and detail_lines[0].startswith("expected >="):
                label = f"{label} ({detail_lines[0]})"
                detail_lines = detail_lines[1:]
            if len(detail_lines) == 1:
                return [f"{label}: FAILED: {detail_lines[0]}"]
            if detail_lines:
                return [f"{label}: FAILED", *(f"  {line}" for line in detail_lines)]
            return [f"{label}: FAILED"]
        if detail:
            return [f"{label}: SKIPPED: {detail}"]
        return [f"{label}: SKIPPED"]

    def _report_lines(self, *, breakdown: bool) -> list[str]:
        """Build attached detail lines; fold bandwidth extras onto PASSED."""
        lines: list[str] = []
        for device, entry in self._devices.items():
            extras = self._details.get(device)
            if not breakdown and not extras:
                continue
            extra = " ".join(extras) if extras and entry["outcome"] == PASSED else ""
            lines.extend(self._outcome_lines(device, entry, extra=extra))
        return lines

    def _attach_details(self, lines: list[str]) -> None:
        """Attach indented detail lines to the current pytest item."""
        if self.request is not None and lines:
            test_message(self.request, details=lines)

    def finish(self) -> None:
        """Aggregate outcomes (fail > skip > pass) and raise pytest fail/skip."""
        if not self._devices:
            pytest.skip(self.skip_message or f"no devices to run for {self.test}")

        outcomes = [e["outcome"] for e in self._devices.values()]
        skip_details = [
            e["detail"] for e in self._devices.values() if e["outcome"] == SKIPPED and e["detail"]
        ]
        collapsed = _collapsed_skip_reason(skip_details)
        # Shared skip: every device skipped for the same cause → inline reason, no breakdown.
        shared_skip = all(o == SKIPPED for o in outcomes) and (
            collapsed is not None or len(self._devices) <= 1
        )
        breakdown_lines = self._report_lines(breakdown=True)

        if FAILED in outcomes:
            if self.finding and (reason := _deviations.declared_note(self.finding)):
                # An xfailed item has no FAILURES section, so attach the same
                # per-device breakdown under the result line instead.
                self._attach_details(breakdown_lines)
                pytest.xfail(reason)
            # Live header: bare FAILED only. Full per-device dump goes in FAILURES.
            pytest.fail("\n".join(breakdown_lines) or "failed")
        if SKIPPED in outcomes and not shared_skip:
            self._attach_details(self._report_lines(breakdown=True))
        elif self._details:
            self._attach_details(self._report_lines(breakdown=shared_skip))

        if SKIPPED in outcomes:
            if shared_skip:
                pytest.skip(
                    collapsed
                    or (skip_details[0] if skip_details else None)
                    or self.skip_message
                    or f"no devices to run for {self.test}"
                )
            pytest.skip("")


def test_message(request, *, details: list[str] | None = None) -> None:
    """Attach an indented detail block to the test report."""
    if details:
        request.node.user_properties.append((RESULT_DETAILS, "\n".join(details)))


def get_result_details(report) -> str | None:
    """Read indented detail lines from a pytest report, if any."""
    return next((v for k, v in report.user_properties if k == RESULT_DETAILS), None)


def report_details(config, report) -> None:
    """Print a report's detail block below its result line, at most once.

    Both suite conftests call this; the report marker prevents double-printing
    when the wire suite is collected from the repo root.
    """
    if config is None or getattr(report, _DETAILS_PRINTED, False):
        return
    if report.when != "call" and not (
        report.when in ("setup", "teardown") and (report.failed or report.skipped)
    ):
        return
    details = get_result_details(report)
    if not details:
        return
    terminal = config.pluginmanager.getplugin("terminalreporter")
    if terminal is None:
        return
    setattr(report, _DETAILS_PRINTED, True)
    # Finish the PASSED/FAILED [NN%] line, then print indented details with no
    # trailing newline — the next test's location line supplies the separator.
    terminal.ensure_newline()
    terminal.write(
        "\n".join(f"  {line}" if line.strip() else line for line in details.splitlines())
    )
    terminal.currentfspath = -2
