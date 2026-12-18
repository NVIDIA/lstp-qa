# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""tools/results_report.py: failing tests, and the requirements that fail because of them."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from tools.results_report import main


def case(name: str, test_id: str, requirements: str, outcome: str = "") -> str:
    properties = (
        f'<properties><property name="test_id" value="{test_id}"/>'
        f'<property name="title" value="Title of {test_id}"/>'
        f'<property name="level" value="Mandatory"/>'
        f'<property name="requirements" value="{requirements}"/></properties>'
    )
    return f'<testcase classname="wire.x" name="{name}" time="0.5">{properties}{outcome}</testcase>'


FAILURE = '<failure message="assert 1 == 2">Traceback: boom &lt;here&gt;</failure>'
XFAIL = '<skipped type="pytest.xfail" message="KI-6: not writable"/>'
NOT_RUN = '<skipped type="pytest.skip" message="needs --run-slow"/>'
NOT_REQUIRED = '<skipped type="pytest.skip" message="not required (Acme): no pads"/>'


def suite(name: str, *cases: str) -> str:
    return f'<testsuite name="{name}">{"".join(cases)}</testsuite>'


def write_xunit(path: Path, *suites: str) -> Path:
    path.write_text(f"<testsuites>{''.join(suites)}</testsuites>")
    return path


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def run_report(tmp_path: Path, xunit: Path, *extra: str) -> tuple[list[dict], list[dict], str]:
    code = main(
        [
            str(xunit),
            "--html",
            str(tmp_path / "report.html"),
            "--tests-csv",
            str(tmp_path / "tests.csv"),
            "--requirements-csv",
            str(tmp_path / "requirements.csv"),
            *extra,
        ]
    )
    assert code == 0
    return (
        read_csv(tmp_path / "tests.csv"),
        read_csv(tmp_path / "requirements.csv"),
        (tmp_path / "report.html").read_text(),
    )


@pytest.fixture
def mixed(tmp_path: Path) -> Path:
    return write_xunit(
        tmp_path / "junit-device.xml",
        suite(
            "pytest",
            case("test_ok", "TS-WIRE-A-001", "A-001,A-002"),
            case("test_bad", "TS-WIRE-A-002", "A-002,A-003", FAILURE),
            case("test_known", "TS-WIRE-B-001", "B-001", XFAIL),
            case("test_slow", "TS-WIRE-B-002", "B-002", NOT_RUN),
            case("test_other", "TS-WIRE-C-001", "C-001", NOT_REQUIRED),
        ),
    )


def test_every_test_has_one_of_the_five_statuses(tmp_path: Path, mixed: Path) -> None:
    tests, _, _ = run_report(tmp_path, mixed)

    assert {row["test_id"]: row["status"] for row in tests} == {
        "TS-WIRE-A-001": "pass",
        "TS-WIRE-A-002": "fail",
        "TS-WIRE-B-001": "xfail",
        "TS-WIRE-B-002": "not run",
        "TS-WIRE-C-001": "not required",
    }


def test_the_csv_of_tests_says_why_and_which_requirements_and_run(
    tmp_path: Path, mixed: Path
) -> None:
    tests, _, _ = run_report(tmp_path, mixed)
    failed = next(row for row in tests if row["test_id"] == "TS-WIRE-A-002")

    assert failed["requirements"] == "A-002 A-003"
    assert failed["reason"] == "assert 1 == 2"
    assert failed["run"] == "device"  # the file name, junit- removed
    assert failed["title"] == "Title of TS-WIRE-A-002"


def test_a_requirement_fails_when_a_test_that_covers_it_fails(tmp_path: Path, mixed: Path) -> None:
    _, requirements, _ = run_report(tmp_path, mixed)
    status = {row["requirement"]: row["status"] for row in requirements}

    assert status == {
        "A-001": "pass",
        "A-002": "fail",  # test_ok passed, test_bad failed: the worst one counts
        "A-003": "fail",
        "B-001": "xfail",
        "B-002": "not run",
        "C-001": "not required",
    }
    assert (
        next(row for row in requirements if row["requirement"] == "A-002")["failing_tests"]
        == "wire.x::test_bad"
    )


def test_a_test_that_ran_on_two_devices_counts_once_and_fails_if_it_failed_on_either(
    tmp_path: Path,
) -> None:
    xunit = write_xunit(
        tmp_path / "merged.xml",
        suite("device_a", case("test_x", "TS-WIRE-A-001", "A-001")),
        suite("device_b", case("test_x", "TS-WIRE-A-001", "A-001", FAILURE)),
    )

    tests, requirements, _ = run_report(tmp_path, xunit)

    assert [row["run"] for row in tests] == ["device_a", "device_b"]
    assert [row["status"] for row in requirements] == ["fail"]
    assert requirements[0]["tests"] == "1"


def test_a_device_file_makes_its_requirements_not_required(tmp_path: Path, monkeypatch) -> None:
    from utils import limitations

    (tmp_path / "acme.yaml").write_text(
        "name: Acme\nnot_required:\n  requirements: {A-003: no such pin}\n"
    )
    monkeypatch.setattr(limitations, "find_device_file", lambda stem: tmp_path / f"{stem}.yaml")
    xunit = write_xunit(
        tmp_path / "junit-device.xml",
        suite("pytest", case("test_bad", "TS-WIRE-A-002", "A-002,A-003", FAILURE)),
    )

    _, requirements, _ = run_report(tmp_path, xunit, "--device", "acme")
    by_name = {row["requirement"]: row for row in requirements}

    assert by_name["A-002"]["status"] == "fail"
    assert by_name["A-003"]["status"] == "not required"
    assert by_name["A-003"]["reason_not_required"] == "no such pin"


def test_the_html_names_the_failing_tests_and_requirements(tmp_path: Path, mixed: Path) -> None:
    _, _, page = run_report(tmp_path, mixed)

    assert "TS-WIRE-A-002" in page
    assert "Traceback: boom &lt;here&gt;" in page  # the traceback is shown, escaped
    assert "1 tests fail, 2 requirements fail" in page


def test_a_file_that_is_not_xunit_is_refused(tmp_path: Path, capsys) -> None:
    source = tmp_path / "x.xml"
    source.write_text("<html/>")

    assert main([str(source)]) == 1
    assert "is not XUnit" in capsys.readouterr().err
