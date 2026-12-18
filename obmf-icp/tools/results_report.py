# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The final report: which tests fail, and which requirements fail because of them.

    pytest wire --device <device> --junitxml=wire.xml
    python3 tools/results_report.py wire.xml driver.xml --html report.html \\
        --tests-csv tests.csv --requirements-csv requirements.csv [--device <stem>]

The input is any number of XUnit files that pytest wrote (``--junitxml``), or a file that
``tools/merge_xunit.py`` made of them.  Each test says its id and its requirements in the XUnit
file (conftest.py records them from the header comment of the test).

Status of a test (one per row, one row per test and run):

    pass          the test ran and every check held
    fail          a check failed, or the test raised an error
    xfail         the test is expected to fail (a known issue); it did
    not run       the test was skipped: the Device or the bench lacks something it needs, or
                  it is slow, or it is manual.  The reason is in the report.
    not required  outside the scope of this Device: the device file (its `not_required` section) or
                  the specification version of the Device says it does not apply

Status of a requirement, from the tests that cover it (the worst applies):

    fail > xfail > not run > pass

so a requirement is "pass" only when every test that covers it ran and passed.  It is "not
required" when every test that covers it is, or when the vendor file lists it.  A test that ran
in several files (for example one per device) counts once: fail if it failed anywhere, else pass
if it passed anywhere, else xfail, else not run.

The exit status is 0 whatever the tests did; 1 when an input is not XUnit.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from xml.etree import ElementTree

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from utils.inventory import NOT_REQUIRED  # noqa: E402  (stdlib only: no pyyaml needed here)

PASS, FAIL, XFAIL, NOT_RUN, NOT_REQUIRED_STATUS = "pass", "fail", "xfail", "not run", "not required"
STATUSES = (PASS, FAIL, XFAIL, NOT_RUN, NOT_REQUIRED_STATUS)
# The worst status of the tests of a requirement is the first of these that any test has.
WORST_FIRST = (FAIL, XFAIL, NOT_RUN, PASS)
CSS_CLASS = {
    PASS: "pass",
    FAIL: "fail",
    XFAIL: "xfail",
    NOT_RUN: "notrun",
    NOT_REQUIRED_STATUS: "notreq",
}

STYLE = """
body { font-family: system-ui, sans-serif; margin: 2em; color: #222; }
h1, h2 { margin-bottom: 0.3em; }
table { border-collapse: collapse; margin: 0.5em 0 1.5em; }
th, td { border: 1px solid #ccc; padding: 4px 10px; text-align: left; vertical-align: top; }
th { background: #f3f3f3; }
td.n { text-align: right; font-variant-numeric: tabular-nums; }
.pass { color: #1a7f37; } .fail { color: #b3261e; font-weight: bold; }
.xfail { color: #9a6700; } .notrun { color: #666; } .notreq { color: #0b5cad; }
.banner { display: inline-block; padding: 6px 14px; border-radius: 4px; color: white; }
.banner.ok { background: #1a7f37; } .banner.bad { background: #b3261e; }
pre { background: #f6f6f6; padding: 8px; overflow-x: auto; white-space: pre-wrap; }
details { margin: 0.3em 0; } summary { cursor: pointer; }
code { font-size: 0.95em; }
"""


@dataclass
class Case:
    run: str  # the XUnit file or suite the case came from (a device, a test run)
    test: str  # classname::name
    test_id: str  # TS-WIRE-USB-003, or "" for a test without a header
    title: str
    level: str
    requirements: tuple[str, ...]
    status: str
    reason: str  # why it was skipped or expected to fail, or the failure message
    details: str  # the traceback of a failure
    seconds: float


@dataclass
class RequirementResult:
    requirement: str
    status: str = NOT_REQUIRED_STATUS
    tests: dict[str, str] = field(default_factory=dict)  # test -> its status over all runs
    listed_as_not_required: str = ""  # the device file's reason

    def tests_with(self, status: str) -> list[str]:
        return sorted(test for test, found in self.tests.items() if found == status)


def status_of(testcase: ElementTree.Element) -> tuple[str, str, str]:
    """The status of one ``<testcase>``, with the reason or message and the traceback."""
    for child in testcase:
        message = child.get("message", "")
        if child.tag in ("failure", "error"):
            return FAIL, message, child.text or ""
        if child.tag == "skipped":
            if "xfail" in child.get("type", ""):
                return XFAIL, message, ""
            if message.removeprefix("Skipped: ").startswith(NOT_REQUIRED):
                return NOT_REQUIRED_STATUS, message.removeprefix("Skipped: "), ""
            return NOT_RUN, message, ""
    return PASS, "", ""


def properties_of(testcase: ElementTree.Element) -> dict[str, str]:
    return {
        prop.get("name", ""): prop.get("value", "")
        for prop in testcase.iterfind("properties/property")
    }


def run_name(suite: ElementTree.Element, path: Path) -> str:
    """The name of the run: the suite's own when it was named (a merged file), else the file's."""
    name = suite.get("name", "")
    if name and name != "pytest":
        return name
    return path.stem.removeprefix("junit-")


def read_cases(path: Path) -> list[Case]:
    root = ElementTree.parse(path).getroot()
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError(f"{path} is not XUnit: its root element is <{root.tag}>")
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases = []
    for suite in suites:
        for element in suite.iter("testcase"):
            status, reason, details = status_of(element)
            found = properties_of(element)
            name = f"{element.get('classname', '')}::{element.get('name', '')}".removeprefix("::")
            requirements = tuple(filter(None, found.get("requirements", "").split(",")))
            cases.append(
                Case(
                    run=run_name(suite, path),
                    test=name,
                    test_id=found.get("test_id", ""),
                    title=found.get("title", ""),
                    level=found.get("level", ""),
                    requirements=requirements,
                    status=status,
                    reason=reason,
                    details=details,
                    seconds=float(element.get("time", 0)),
                )
            )
    return cases


def combined_status(statuses: Iterable[str]) -> str:
    """One test's status over all the runs it appears in."""
    found = set(statuses)
    for status in (FAIL, PASS, XFAIL, NOT_RUN):
        if status in found:
            return status
    return NOT_REQUIRED_STATUS


def requirement_results(cases: list[Case], not_required: dict[str, str]) -> list[RequirementResult]:
    """One result per requirement that a test covers, worst test first (see the module doc)."""
    statuses_of_test: dict[str, list[str]] = defaultdict(list)
    covers: dict[str, tuple[str, ...]] = {}
    for case in cases:
        statuses_of_test[case.test].append(case.status)
        covers[case.test] = case.requirements
    results: dict[str, RequirementResult] = {}
    for test, requirements in covers.items():
        for requirement in requirements:
            result = results.setdefault(requirement, RequirementResult(requirement))
            result.tests[test] = combined_status(statuses_of_test[test])
    for result in results.values():
        found = set(result.tests.values())
        if result.requirement in not_required:
            result.listed_as_not_required = not_required[result.requirement]
            result.status = NOT_REQUIRED_STATUS
        else:
            result.status = next(
                (status for status in WORST_FIRST if status in found), NOT_REQUIRED_STATUS
            )
    return sorted(results.values(), key=lambda result: result.requirement)


def device_requirements(device: str) -> dict[str, str]:
    """The requirements the device file lists as not required (needs pyyaml, so read on demand)."""
    from utils.limitations import LimitationsError, load_limitations

    try:
        return load_limitations(device).requirements
    except LimitationsError as error:
        raise ValueError(str(error)) from error


def count(cases: list[Case], status: str) -> int:
    return sum(case.status == status for case in cases)


# ------------------------------------------------------------------ CSV


def write_tests_csv(cases: list[Case], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "test_id",
                "title",
                "level",
                "run",
                "test",
                "status",
                "reason",
                "requirements",
                "seconds",
            ]  # fmt: skip
        )
        for case in sorted(cases, key=lambda case: (case.test_id, case.test, case.run)):
            writer.writerow(
                [
                    case.test_id,
                    case.title,
                    case.level,
                    case.run,
                    case.test,
                    case.status,
                    case.reason,
                    " ".join(case.requirements),
                    f"{case.seconds:.3f}",
                ]  # fmt: skip
            )


def write_requirements_csv(results: list[RequirementResult], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "requirement",
                "status",
                "tests",
                *(f"tests {status}" for status in STATUSES),
                "failing_tests",
                "xfail_tests",
                "reason_not_required",
            ]  # fmt: skip
        )
        for result in results:
            counts = [len(result.tests_with(status)) for status in STATUSES]
            writer.writerow(
                [
                    result.requirement,
                    result.status,
                    len(result.tests),
                    *counts,
                    " ".join(result.tests_with(FAIL)),
                    " ".join(result.tests_with(XFAIL)),
                    result.listed_as_not_required,
                ]  # fmt: skip
            )


# ------------------------------------------------------------------ HTML


def anchor(run: str) -> str:
    return "run-" + "".join(ch if ch.isalnum() else "-" for ch in run)


def status_cell(status: str) -> str:
    return f'<td class="{CSS_CLASS[status]}">{status}</td>'


def banner(cases: list[Case], results: list[RequirementResult]) -> str:
    if not cases:
        # An empty XUnit file is not a pass: the run that wrote it did not run a test.
        return '<span class="banner bad">no test results in the input</span>'
    failing_tests = count(cases, FAIL)
    failing_requirements = sum(result.status == FAIL for result in results)
    if failing_tests:
        return (
            f'<span class="banner bad">{failing_tests} tests fail, '
            f"{failing_requirements} requirements fail</span>"
        )
    return '<span class="banner ok">no test fails</span>'


def totals_row(label: str, cases: list[Case]) -> str:
    cells = "".join(
        f'<td class="n {CSS_CLASS[status]}">{count(cases, status)}</td>' for status in STATUSES
    )
    return f'<td>{label}</td>{cells}<td class="n">{sum(case.seconds for case in cases):.0f}</td>'


def runs_section(cases: list[Case]) -> str:
    runs: dict[str, list[Case]] = defaultdict(list)
    for case in cases:
        runs[case.run].append(case)
    heading = "".join(f"<th>{status}</th>" for status in STATUSES)
    rows = [
        f"<tr>{totals_row(f'<a href=#{anchor(run)}>{escape(run)}</a>', runs[run])}</tr>"
        for run in sorted(runs)
    ]
    rows.append(f"<tr>{totals_row(f'<b>all {len(runs)} runs</b>', cases)}</tr>")
    return (
        f"<h2>Runs</h2><table><tr><th>run</th>{heading}<th>seconds</th></tr>{''.join(rows)}</table>"
    )


def failing_requirements_section(results: list[RequirementResult]) -> str:
    failing = [result for result in results if result.status == FAIL]
    if not failing:
        return "<h2>Failing requirements</h2><p>None.</p>"
    rows = "".join(
        f"<tr><td>{escape(result.requirement)}</td>"
        f"<td>{escape(', '.join(result.tests_with(FAIL)))}</td></tr>"
        for result in failing
    )
    return (
        f"<h2>Failing requirements ({len(failing)})</h2>"
        f"<table><tr><th>requirement</th><th>failing tests</th></tr>{rows}</table>"
    )


def failing_tests_section(cases: list[Case]) -> str:
    failing = [case for case in cases if case.status == FAIL]
    if not failing:
        return "<h2>Failing tests</h2><p>None.</p>"
    items = [
        f'<details open><summary class="fail">{escape(case.run)}: {escape(case.test_id)} '
        f"<code>{escape(case.test)}</code></summary>"
        f"<p>Requirements: {escape(', '.join(case.requirements) or 'none stated')}.<br>"
        f"{escape(case.reason)}</p><pre>{escape(case.details)}</pre></details>"
        for case in failing
    ]
    return f"<h2>Failing tests ({len(failing)})</h2>{''.join(items)}"


def reasons_section(cases: list[Case], status: str, heading: str, note: str) -> str:
    chosen = [case for case in cases if case.status == status]
    if not chosen:
        return f"<h2>{heading}</h2><p>None.</p>"
    by_reason: dict[str, set[str]] = defaultdict(set)
    for case in chosen:
        by_reason[case.reason or "(no reason given)"].add(case.test)
    parts = []
    for reason, tests in sorted(by_reason.items(), key=lambda item: -len(item[1])):
        listing = "".join(f"<li><code>{escape(name)}</code></li>" for name in sorted(tests))
        parts.append(
            f"<details><summary>{len(tests)} x {escape(reason)}</summary>"
            f"<ul>{listing}</ul></details>"
        )
    return f"<h2>{heading} ({len({case.test for case in chosen})} tests)</h2>{note}{''.join(parts)}"


def requirements_section(results: list[RequirementResult]) -> str:
    rows = "".join(
        f"<tr><td>{escape(result.requirement)}</td>{status_cell(result.status)}"
        f'<td class="n">{len(result.tests)}</td></tr>'
        for result in results
    )
    return (
        f"<h2>All requirements ({len(results)})</h2><details><summary>show</summary>"
        f"<table><tr><th>requirement</th><th>status</th><th>tests</th></tr>{rows}</table></details>"
    )


def all_tests_section(cases: list[Case]) -> str:
    runs: dict[str, list[Case]] = defaultdict(list)
    for case in cases:
        runs[case.run].append(case)
    parts = []
    for run in sorted(runs):
        rows = "".join(
            f"<tr><td>{escape(case.test_id)}</td><td><code>{escape(case.test)}</code></td>"
            f"{status_cell(case.status)}<td class='n'>{case.seconds:.2f}</td></tr>"
            for case in runs[run]
        )
        parts.append(
            f'<details id="{anchor(run)}"><summary>{escape(run)} ({len(runs[run])} tests)</summary>'
            f"<table><tr><th>id</th><th>test</th><th>status</th><th>seconds</th></tr>{rows}</table>"
            "</details>"
        )
    return f"<h2>All tests</h2>{''.join(parts)}"


def render_html(cases: list[Case], results: list[RequirementResult], sources: str) -> str:
    sections = [
        runs_section(cases),
        failing_requirements_section(results),
        failing_tests_section(cases),
        reasons_section(
            cases,
            XFAIL,
            "Expected failures",
            "<p>Marked <code>known_issue</code>: the driver or the Device is known not to do this "
            "yet.</p>",
        ),  # fmt: skip
        reasons_section(cases, NOT_RUN, "Not run", ""),
        reasons_section(
            cases,
            NOT_REQUIRED_STATUS,
            "Not required",
            "<p>Outside the scope of the Device: listed in its vendor file, or not part of the "
            "specification version it follows.</p>",
        ),  # fmt: skip
        requirements_section(results),
        all_tests_section(cases),
    ]
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>OBMF-ICP test report</title><style>{STYLE}</style></head><body>"
        f"<h1>OBMF-ICP test report</h1><p>{banner(cases, results)} &nbsp; from "
        f"<code>{escape(sources)}</code></p>{''.join(sections)}</body></html>"
    )


# ------------------------------------------------------------------ command line


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inputs", nargs="+", type=Path, help="XUnit files written by pytest")
    parser.add_argument("--html", type=Path, help="write the report as one HTML page")
    parser.add_argument("--tests-csv", type=Path, help="write one row per test and run")
    parser.add_argument("--requirements-csv", type=Path, help="write one row per requirement")
    parser.add_argument(
        "--device",
        metavar="STEM",
        help="a file of devices/: the requirements its not_required section lists are not required",
    )
    options = parser.parse_args(arguments)

    try:
        cases = [case for path in options.inputs for case in read_cases(path)]
        not_required = device_requirements(options.device) if options.device else {}
    except (OSError, ValueError, ElementTree.ParseError) as error:
        print(error, file=sys.stderr)
        return 1

    results = requirement_results(cases, not_required)
    if options.html:
        sources = ", ".join(path.name for path in options.inputs)
        options.html.write_text(render_html(cases, results, sources), encoding="utf-8")
    if options.tests_csv:
        write_tests_csv(cases, options.tests_csv)
    if options.requirements_csv:
        write_requirements_csv(results, options.requirements_csv)

    print(f"{len(cases)} test results, " + ", ".join(f"{count(cases, s)} {s}" for s in STATUSES))
    failing = [result.requirement for result in results if result.status == FAIL]
    print(
        f"{len(failing)} of {len(results)} requirements fail"
        + (f": {' '.join(failing)}" if failing else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
