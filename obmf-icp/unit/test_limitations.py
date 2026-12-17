# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The not_required section of a device file: what does not apply to that Device."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils import limitations
from utils.inventory import all_headers
from utils.limitations import Limitations, LimitationsError, load_limitations

ROOT = Path(__file__).resolve().parent.parent
LIMITS = Limitations(
    device="Acme",
    tests={"TS-WIRE-USB-011": "no pad driver"},
    requirements={"GPIO-010": "no drive strength", "GPIO-011": "no slew rate"},
)


def test_a_listed_test_is_not_required() -> None:
    assert LIMITS.reason_not_required("TS-WIRE-USB-011", ("USB-020",)) == "no pad driver"


def test_a_test_is_not_required_when_every_requirement_it_covers_is_listed() -> None:
    reason = LIMITS.reason_not_required("TS-WIRE-GPIO-040", ("GPIO-010", "GPIO-011"))

    assert reason == "no drive strength; no slew rate"


def test_a_test_that_also_covers_an_unlisted_requirement_still_runs() -> None:
    assert LIMITS.reason_not_required("TS-WIRE-GPIO-041", ("GPIO-010", "GPIO-001")) is None


def test_a_test_with_no_requirements_and_no_listing_still_runs() -> None:
    assert LIMITS.reason_not_required("TS-WIRE-X-001", ()) is None


def use_device_directory(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    def find(stem: str) -> Path | None:
        path = directory / f"{stem}.yaml"
        return path if path.is_file() else None

    monkeypatch.setattr(limitations, "find_device_file", find)


def test_the_section_is_read_from_the_device_file_by_its_stem(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "acme.yaml").write_text(
        "name: Acme Hub\nnot_required:\n  tests: {TS-WIRE-USB-011: no pad driver}\n"
        "  requirements: {GPIO-010: no drive strength}\n"
    )
    use_device_directory(monkeypatch, tmp_path)

    loaded = load_limitations("acme")

    assert loaded == Limitations(
        "Acme Hub", {"TS-WIRE-USB-011": "no pad driver"}, {"GPIO-010": "no drive strength"}
    )


def test_a_device_file_without_the_section_has_no_limitations(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "acme.yaml").write_text("name: Acme Hub\n")
    use_device_directory(monkeypatch, tmp_path)

    assert load_limitations("acme") == Limitations("Acme Hub")


def test_an_unknown_device_file_is_refused(tmp_path: Path, monkeypatch) -> None:
    use_device_directory(monkeypatch, tmp_path)

    with pytest.raises(LimitationsError, match="no device file other.yaml"):
        load_limitations("other")


def test_an_entry_without_a_reason_is_refused(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "acme.yaml").write_text("not_required:\n  tests: {TS-WIRE-USB-011: ''}\n")
    use_device_directory(monkeypatch, tmp_path)

    with pytest.raises(LimitationsError, match="no empty reason"):
        load_limitations("acme")


def test_a_section_other_than_tests_and_requirements_is_refused(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "acme.yaml").write_text("not_required:\n  channels: {gpio: no}\n")
    use_device_directory(monkeypatch, tmp_path)

    with pytest.raises(LimitationsError, match="use tests: and requirements:"):
        load_limitations("acme")


def test_every_device_file_names_tests_and_requirements_that_exist() -> None:
    headers = all_headers(ROOT)
    test_ids = {header.test_id for header in headers}
    requirements = {requirement for header in headers for requirement in header.requirements}

    for path in sorted((ROOT / "devices").rglob("*.yaml")):
        loaded = load_limitations(path.stem)
        assert set(loaded.tests) <= test_ids, f"{path.name}: {set(loaded.tests) - test_ids}"
        assert set(loaded.requirements) <= requirements, (
            f"{path.name}: {set(loaded.requirements) - requirements}"
        )


# ------------------------------------------------------------- the hook of conftest.py


class CollectedTest:
    """Just enough of a pytest item for ``pytest_itemcollected``."""

    def __init__(self, tmp_path: Path, conftest, limits: Limitations | None) -> None:
        source = tmp_path / "test_drive.py"
        source.write_text(
            "# TS-WIRE-GPIO-040  Output drive types  [Optional]\n"
            "# Covers: GPIO-010, 011\n"
            "def test_drive():\n    pass\n"
        )
        namespace: dict = {}
        exec(compile(source.read_text(), str(source), "exec"), namespace)  # noqa: S102
        self.path = source
        self.function = namespace["test_drive"]
        self.user_properties: list[tuple[str, str]] = []
        self.added: list[pytest.MarkDecorator] = []
        stash = pytest.Stash()
        if limits is not None:
            stash[conftest.LIMITATIONS] = limits
        self.config = SimpleNamespace(stash=stash)

    def add_marker(self, marker: pytest.MarkDecorator) -> None:
        self.added.append(marker)


def load_root_conftest():
    spec = importlib.util.spec_from_file_location("obmf_root_conftest", ROOT / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_collected_test_carries_its_id_and_requirements_into_the_report(tmp_path: Path) -> None:
    conftest = load_root_conftest()
    item = CollectedTest(tmp_path, conftest, limits=None)

    conftest.pytest_itemcollected(item)

    assert dict(item.user_properties) == {
        "test_id": "TS-WIRE-GPIO-040",
        "title": "Output drive types",
        "level": "Optional",
        "requirements": "GPIO-010,GPIO-011",
    }
    assert item.added == []


def test_a_test_the_vendor_does_not_need_is_skipped_as_not_required(tmp_path: Path) -> None:
    conftest = load_root_conftest()
    item = CollectedTest(tmp_path, conftest, limits=LIMITS)

    conftest.pytest_itemcollected(item)

    (skip,) = item.added
    assert skip.mark.name == "skip"
    assert skip.mark.kwargs["reason"] == "not required (Acme): no drive strength; no slew rate"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("extends: no_such_device\n", "no_such_device"),
        ("not_required: [GPIO-010]\n", "not_required is a mapping"),
        ("not_required: 'GPIO-010'\n", "not_required is a mapping"),
        ("not_required: [{GPIO-010: no drive strength}]\n", "not_required is a mapping"),
        ("name: [unclosed\n", "acme.yaml"),
    ],
)
def test_every_kind_of_bad_device_file_is_a_limitations_error_that_names_the_file(
    tmp_path: Path, monkeypatch, text: str, problem: str
) -> None:
    (tmp_path / "acme.yaml").write_text(text)
    use_device_directory(monkeypatch, tmp_path)

    with pytest.raises(LimitationsError, match=problem) as raised:
        load_limitations("acme")

    assert "acme.yaml" in str(raised.value)
