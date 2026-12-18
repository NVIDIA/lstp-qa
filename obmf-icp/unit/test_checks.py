# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Soft checks: which requirement ids are accepted, and what a test reports when its body stops.

The hook that reports the failed checks is in the root ``conftest.py``.  The tests below run a
small test file under that hook with ``pytester``, so they see what a test run reports.
"""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest
from utils.checks import Checks, known_requirements

pytest_plugins = ["pytester"]

ROOT = Path(__file__).resolve().parent.parent

# A conftest for the small test file: the hook and the fixture of the root conftest.py.
LOAD_ROOT_HOOKS = f"""
import importlib.util

path = r"{ROOT / "conftest.py"}"
spec = importlib.util.spec_from_file_location("obmf_root_conftest_checks", path)
root = importlib.util.module_from_spec(spec)
spec.loader.exec_module(root)

check = root.check
pytest_runtest_call = root.pytest_runtest_call
pytest_addoption = root.pytest_addoption
pytest_collection_modifyitems = root.pytest_collection_modifyitems
"""


@pytest.fixture
def run_tests(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch):
    """Run the given test file under the hook of the root conftest.py."""
    monkeypatch.setenv("PYTHONPATH", str(ROOT))  # the root conftest.py imports utils, simulator

    def run(source: str, *options: str) -> pytest.RunResult:
        pytester.makeconftest(LOAD_ROOT_HOOKS)
        pytester.makepyfile(test_body=source)
        return pytester.runpytest_subprocess(
            "-p", "no:cacheprovider", "-p", "no:randomly", *options
        )

    return run


@pytest.mark.parametrize("ordinary", [False, True])
def test_only_known_outcomes_are_expected_failures(run_tests, ordinary: bool) -> None:
    options = ["--run-known-issues"] if ordinary else []
    result = run_tests(
        """
        import pytest

        pytestmark = pytest.mark.known_issue("KI-1", reason="held I2C channel")

        def test_held(check):
            check.true("RAS-031", True, "GPIO read")
            check.true("RAS-031", False, "I2C transfer", known_issue=True)

        def test_also_wrong_data(check):
            check.equal("RAS-031", False, True, "I2C transfer", known_issue=True)
            check.equal("RAS-031", b"x", b"y", "wrong tty data")

        def test_unrelated_exception(check):
            check.true("RAS-031", False, "I2C transfer", known_issue=True)
            raise OSError("missing device")

        def test_unrelated_failure():
            pytest.fail("setup failed")

        def test_fixed(check):
            check.true("RAS-031", True, "I2C transfer")
        """,
        *options,
    )
    if ordinary:
        result.assert_outcomes(failed=4, passed=1)
    else:
        result.assert_outcomes(failed=3, xfailed=1, xpassed=1)
    result.stdout.fnmatch_lines(["*wrong tty data*", "*missing device*", "*setup failed*"])


# ---- the body stops early
def test_failed_checks_are_reported_when_the_body_then_raises_an_error(run_tests) -> None:
    result = run_tests(
        """
        def test_it(check):
            check.equal("USB-001", 1, 2, "the first check")
            raise RuntimeError("the Device went away")
        """
    )

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*1 of 1 checks failed:*",
            "*USB-001: the first check: expected 2, actual 1*",
            "*The test then stopped with RuntimeError: the Device went away*",
        ]
    )


def test_failed_checks_are_reported_when_the_body_then_fails_an_assertion(run_tests) -> None:
    result = run_tests(
        """
        def test_it(check):
            check.true("USB-002", False, "the Device lists an endpoint")
            assert False, "no Bulk IN"
        """
    )

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*USB-002*", "*The test then stopped with *no Bulk IN*"])


def test_failed_checks_are_reported_when_the_body_then_skips(run_tests) -> None:
    result = run_tests(
        """
        import pytest

        def test_it(check):
            check.true("USB-002", False, "the Device lists an endpoint")
            pytest.skip("the Device has no such channel")
        """
    )

    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*USB-002*", "*The test then stopped with Skipped: *no such*"])


def test_a_body_that_stops_after_only_passed_checks_keeps_its_own_outcome(run_tests) -> None:
    result = run_tests(
        """
        import pytest

        def test_skips(check):
            check.equal("USB-001", 1, 1)
            pytest.skip("not here")

        def test_errors(check):
            check.equal("USB-001", 1, 1)
            raise RuntimeError("broken")
        """
    )

    result.assert_outcomes(skipped=1, failed=1)
    result.stdout.fnmatch_lines(["*RuntimeError: broken*"])


def test_the_exception_that_stopped_the_body_is_the_cause_of_the_failure() -> None:
    checks = Checks()
    checks.equal("USB-001", 1, 2)
    error = RuntimeError("the Device went away")

    with pytest.raises(pytest.fail.Exception) as raised:
        checks.assert_all(stopped_by=error)

    assert raised.value.__cause__ is error


# ---- the report
def checks_in_xunit(path: Path) -> dict[str, list[str]]:
    """Test name -> the ``check`` properties of its ``<testcase>`` in the XUnit file."""
    return {
        case.get("name", ""): [
            prop.get("value", "") for prop in case.iterfind("properties/property[@name='check']")
        ]
        for case in ElementTree.parse(path).getroot().iter("testcase")
    }


def test_a_check_reads_as_one_line_whether_it_passed_or_failed() -> None:
    checks = Checks()
    checks.equal("USB-001", (0xEF, 0x09, 0x01), (0xEF, 0x09, 0x01), "interface class triple")
    checks.equal("USB-002", 3, 4, "endpoint count")
    checks.at_least("USB-011", 74, 74)
    checks.true("USB-012", False, "the Device lists an endpoint")

    assert checks.report_lines() == [
        "USB-001 pass: interface class triple",
        "USB-002 fail: endpoint count: expected 4, actual 3",
        "USB-011 pass: expected >= 74",
        "USB-012 fail: the Device lists an endpoint: expected true, actual False",
    ]


def test_every_check_of_a_test_is_recorded_in_the_xunit_file(run_tests, pytester) -> None:
    report = pytester.path / "junit.xml"
    result = run_tests(
        """
        def test_passes(check):
            check.equal("USB-001", 1, 1, "the first check")
            check.at_least("USB-002", 5, 4, "the second check")

        def test_fails(check):
            check.equal("USB-001", 1, 2, "the first check")
            check.true("USB-002", True, "the second check")
        """,
        f"--junitxml={report}",
    )

    result.assert_outcomes(passed=1, failed=1)
    assert checks_in_xunit(report) == {
        "test_passes": ["USB-001 pass: the first check", "USB-002 pass: the second check"],
        "test_fails": [
            "USB-001 fail: the first check: expected 2, actual 1",
            "USB-002 pass: the second check",
        ],
    }


def test_checks_are_recorded_when_the_body_then_raises_an_error(run_tests, pytester) -> None:
    report = pytester.path / "junit.xml"
    run_tests(
        """
        def test_it(check):
            check.equal("USB-001", 1, 1, "the first check")
            check.equal("USB-002", 1, 2, "the second check")
            raise RuntimeError("the Device went away")
        """,
        f"--junitxml={report}",
    )

    assert checks_in_xunit(report) == {
        "test_it": [
            "USB-001 pass: the first check",
            "USB-002 fail: the second check: expected 2, actual 1",
        ]
    }


def test_a_test_without_checks_has_no_check_properties(run_tests, pytester) -> None:
    report = pytester.path / "junit.xml"
    run_tests("def test_it():\n    pass\n", f"--junitxml={report}")

    assert checks_in_xunit(report) == {"test_it": []}


# ---- requirement ids
def test_an_id_that_is_not_shaped_like_a_requirement_is_refused() -> None:
    checks = Checks()

    with pytest.raises(ValueError, match="not a requirement id"):
        checks.equal("NOT-A-REQ-1", 1, 1)
    assert checks.results == []


def test_an_id_that_no_test_header_covers_is_refused() -> None:
    checks = Checks(known_requirements(ROOT))

    with pytest.raises(ValueError, match="USB-9999.*typo"):
        checks.equal("USB-9999", 1, 1)
    assert checks.results == []


def test_an_id_that_a_test_header_covers_is_accepted() -> None:
    known = known_requirements(ROOT)
    assert "USB-001" in known
    checks = Checks(known)

    checks.equal("USB-001", 1, 1)

    assert len(checks.results) == 1


def test_every_check_method_validates_its_id() -> None:
    checks = Checks({"USB-001"})
    calls = [
        lambda req: checks.equal(req, 1, 1),
        lambda req: checks.true(req, True, "what"),
        lambda req: checks.at_least(req, 1, 1),
        lambda req: checks.at_most(req, 1, 1),
        lambda req: checks.in_range(req, 1, 0, 2),
        lambda req: checks.one_of(req, 1, (1, 2)),
    ]

    for call in calls:
        with pytest.raises(ValueError, match="USB-999"):
            call("USB-999")


def test_a_suite_without_test_headers_has_no_inventory_and_only_the_shape_is_checked(
    run_tests,
) -> None:
    result = run_tests(
        """
        def test_unknown_but_well_shaped(check):
            check.equal("USB-9999", 1, 1)

        def test_shape(check):
            check.equal("not an id", 1, 1)
        """
    )

    result.assert_outcomes(failed=1, passed=1)
    result.stdout.fnmatch_lines(["*ValueError: 'not an id' is not a requirement id*"])
