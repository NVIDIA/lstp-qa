# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""tools/merge_xunit.py: the XUnit files of several runs, side by side in one file."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest
from tools.merge_xunit import job_name, main

PYTEST_REPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests"><testsuite name="pytest" errors="0" failures="{failures}"
 skipped="{skipped}" tests="{tests}" time="{time}">{cases}</testsuite></testsuites>"""
CASE = '<testcase classname="wire.a" name="{name}" time="0.1">{outcome}</testcase>'


def write_report(path: Path, *, passed: int = 0, failed: int = 0, skipped: int = 0) -> None:
    cases = [CASE.format(name=f"ok{n}", outcome="") for n in range(passed)]
    cases += [CASE.format(name=f"bad{n}", outcome="<failure>x</failure>") for n in range(failed)]
    cases += [CASE.format(name=f"skip{n}", outcome="<skipped/>") for n in range(skipped)]
    path.write_text(
        PYTEST_REPORT.format(
            failures=failed,
            skipped=skipped,
            tests=passed + failed + skipped,
            time="1.5",
            cases="".join(cases),
        )  # fmt: skip
    )


def test_the_job_is_named_after_the_file() -> None:
    assert job_name(Path("junit-obmf_wire_simulator_simulator_datagram.xml")) == (
        "obmf_wire_simulator_simulator_datagram"
    )


def test_the_merged_file_has_one_suite_per_job_and_the_totals(tmp_path: Path) -> None:
    write_report(tmp_path / "junit-wire.xml", passed=3, skipped=1)
    write_report(tmp_path / "junit-driver.xml", passed=2, failed=1)
    merged = tmp_path / "xunit.xml"

    status = main(
        [str(tmp_path / "junit-wire.xml"), str(tmp_path / "junit-driver.xml"), "-o", str(merged)]
    )

    root = ElementTree.parse(merged).getroot()
    assert status == 0
    assert [suite.get("name") for suite in root] == ["driver", "wire"]
    assert (root.get("tests"), root.get("failures"), root.get("skipped")) == ("7", "1", "1")
    assert len(list(root.iter("testcase"))) == 7


def test_a_failed_test_does_not_fail_the_merge(tmp_path: Path) -> None:
    write_report(tmp_path / "junit-a.xml", failed=2)
    assert main([str(tmp_path / "junit-a.xml"), "-o", str(tmp_path / "out.xml")]) == 0


def test_no_input_is_an_error(tmp_path: Path) -> None:
    assert main([str(tmp_path / "junit-missing.xml"), "-o", str(tmp_path / "out.xml")]) == 1


def test_a_file_that_is_not_xunit_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "junit-bad.xml").write_text("<html/>")
    assert main([str(tmp_path / "junit-bad.xml"), "-o", str(tmp_path / "out.xml")]) == 1


@pytest.mark.parametrize("count", [1, 2])
def test_a_report_with_testsuite_at_the_root_is_accepted(tmp_path: Path, count: int) -> None:
    for number in range(count):
        (tmp_path / f"junit-{number}.xml").write_text(
            '<testsuite name="pytest" tests="1" failures="0" errors="0" skipped="0" time="0.1">'
            '<testcase classname="a" name="b"/></testsuite>'
        )
    paths = [str(tmp_path / f"junit-{number}.xml") for number in range(count)]
    assert main([*paths, "-o", str(tmp_path / "out.xml")]) == 0
