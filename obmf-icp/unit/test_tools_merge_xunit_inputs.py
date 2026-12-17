# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""tools/merge_xunit.py: an input that is not a file is reported, not dropped without a word."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

import pytest
from tools.merge_xunit import main

ONE_PASSING_TEST = """<testsuites><testsuite name="pytest" tests="1" failures="0" skipped="0"
 time="0.5"><testcase classname="wire.a" name="ok" time="0.5"/></testsuite></testsuites>"""


@pytest.fixture
def wire_report(tmp_path: Path) -> Path:
    path = tmp_path / "junit-wire.xml"
    path.write_text(ONE_PASSING_TEST)
    return path


def test_a_missing_input_is_named_on_stderr_and_the_others_are_merged(
    tmp_path: Path, wire_report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    driver_report = tmp_path / "junit-driver.xml"  # the driver job crashed before it wrote it
    merged = tmp_path / "merged.xml"

    status = main([str(wire_report), str(driver_report), "-o", str(merged)])

    assert status == 0
    assert f"warning: {driver_report} is not a file" in capsys.readouterr().err
    assert [suite.get("name") for suite in ElementTree.parse(merged).getroot()] == ["wire"]


def test_an_input_that_exists_gives_no_warning(
    tmp_path: Path, wire_report: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(wire_report), "-o", str(tmp_path / "merged.xml")]) == 0
    assert "warning" not in capsys.readouterr().err


def test_no_input_that_exists_is_an_error_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    merged = tmp_path / "merged.xml"

    status = main([str(tmp_path / "junit-*.xml"), "-o", str(merged)])  # a glob nothing matched

    assert status == 1
    assert "no XUnit file to merge" in capsys.readouterr().err
    assert not merged.exists()
