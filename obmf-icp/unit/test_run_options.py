# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The device config's ``analyser:`` section and the ``known_issue`` mark of the driver run."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.checks import KnownIssue
from utils.device_config import AnalyserSettings, load_device_config

ROOT = Path(__file__).resolve().parent.parent


def device_file(tmp_path: Path, analyser: str) -> Path:
    path = tmp_path / "device.yaml"
    path.write_text("name: Bench\n" + analyser)
    return path


def test_a_device_with_no_analyser_section_has_no_analyser(tmp_path: Path) -> None:
    assert load_device_config(device_file(tmp_path, "")).analyser is None


def test_the_analyser_section_names_the_channels_the_device_is_wired_to(tmp_path: Path) -> None:
    path = device_file(
        tmp_path,
        """\
analyser:
  driver: fx2lafw
  connection: "1.12"
  samplerate_hz: 8000000
  startup_s: 2
  pads: {0: D0, 3: D1}
  i2c: {scl: D2, sda: D3}
  uart: {tx: D4}
""",
    )

    assert load_device_config(path).analyser == AnalyserSettings(
        driver="fx2lafw",
        pads={0: "D0", 3: "D1"},
        scl="D2",
        sda="D3",
        tx="D4",
        connection="1.12",
        samplerate_hz=8_000_000,
        startup_s=2.0,
    )


def test_the_analyser_needs_a_sigrok_driver(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="state the sigrok 'driver'"):
        load_device_config(device_file(tmp_path, "analyser:\n  pads: {0: D0}\n"))


def test_an_i2c_bus_needs_both_of_its_lines(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="both scl and sda"):
        load_device_config(
            device_file(tmp_path, "analyser:\n  driver: fx2lafw\n  i2c: {scl: D2}\n")
        )


class FakeTest:
    """Just enough of a pytest item for the collection hook: its marks, and what it was given."""

    def __init__(self, *marks: pytest.Mark) -> None:
        self._marks = list(marks)
        self.added: list[pytest.MarkDecorator] = []

    def get_closest_marker(self, name: str) -> pytest.Mark | None:
        return next((mark for mark in self._marks if mark.name == name), None)

    def iter_markers(self, name: str) -> list[pytest.Mark]:
        return [mark for mark in self._marks if mark.name == name]

    def add_marker(self, marker: pytest.MarkDecorator) -> None:
        self.added.append(marker)


def collection_hook():
    spec = importlib.util.spec_from_file_location("obmf_root_conftest", ROOT / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.pytest_collection_modifyitems


def run_hook(items: list[FakeTest], *, run_known_issues: bool = False) -> None:
    options = {"--run-known-issues": run_known_issues, "--run-slow": False}
    collection_hook()(SimpleNamespace(getoption=options.__getitem__), items)


def test_a_known_issue_is_expected_to_fail_without_being_required_to() -> None:
    marked = FakeTest(pytest.mark.known_issue("KI-6", reason="no serial settings").mark)
    plain = FakeTest()

    run_hook([marked, plain], run_known_issues=False)

    (xfail,) = marked.added
    assert xfail.mark.name == "xfail"
    assert xfail.mark.kwargs == {
        "reason": "KI-6: no serial settings",
        "strict": False,
        "raises": KnownIssue,
    }
    assert plain.added == []


def test_an_issue_can_match_only_its_specific_exception() -> None:
    marked = FakeTest(pytest.mark.known_issue("KI-7", raises=TimeoutError).mark)
    run_hook([marked])
    (xfail,) = marked.added
    assert xfail.mark.kwargs["raises"] is TimeoutError


def test_run_known_issues_makes_them_ordinary_tests() -> None:
    marked = FakeTest(pytest.mark.known_issue("KI-6", reason="no serial settings").mark)

    run_hook([marked], run_known_issues=True)

    assert marked.added == []


def test_an_incompatible_device_file_is_refused_before_use(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="only OBMF-ICP 1.0.0 with Errata 1"):
        load_device_config(device_file(tmp_path, "spec: unsupported\n"))
