# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""tools/results_report.py: a report with no test result must not read as a pass."""

from __future__ import annotations

from pathlib import Path

from tools.results_report import banner, main

EMPTY_SUITE = '<testsuites><testsuite name="pytest" tests="0"></testsuite></testsuites>'
PASSING_SUITE = (
    '<testsuites><testsuite name="pytest"><testcase classname="wire.a" name="ok" time="0.1"/>'
    "</testsuite></testsuites>"
)


def html_of_report(tmp_path: Path, xunit: str) -> str:
    source = tmp_path / "junit-run.xml"
    source.write_text(xunit)
    page = tmp_path / "report.html"
    assert main([str(source), "--html", str(page)]) == 0
    return page.read_text()


def test_an_empty_banner_says_there_are_no_results_and_is_not_green() -> None:
    text = banner([], [])

    assert "no test results in the input" in text
    assert "banner bad" in text
    assert "no test fails" not in text


def test_a_report_of_an_empty_xunit_file_has_no_green_banner(tmp_path: Path) -> None:
    page = html_of_report(tmp_path, EMPTY_SUITE)

    assert "no test results in the input" in page
    assert "no test fails" not in page


def test_a_run_with_tests_and_no_failure_still_says_no_test_fails(tmp_path: Path) -> None:
    page = html_of_report(tmp_path, PASSING_SUITE)

    assert "banner ok" in page
    assert "no test fails" in page
    assert "no test results in the input" not in page
