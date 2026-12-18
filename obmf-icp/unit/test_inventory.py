# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""utils/inventory.py: the id and the requirements a test states in its header comment."""

from __future__ import annotations

from pathlib import Path

import pytest
from utils.inventory import (
    SUITE_DIRECTORIES,
    TestHeader,
    all_headers,
    header_of,
    headers_in,
    parse_header,
    requirement_ids,
)

ROOT = Path(__file__).resolve().parent.parent


def test_line_length_exemption_does_not_hide_the_test_level() -> None:
    header = parse_header(
        ["# TS-WIRE-I2CC-044  SMBALERT# interrupt  [Mandatory when present]  # noqa: E501"]
    )
    assert header == TestHeader(
        "TS-WIRE-I2CC-044", "SMBALERT# interrupt", "Mandatory when present", ()
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("USB-014, 029", ("USB-014", "USB-029")),
        ("GPIO-001, GPIO-002", ("GPIO-001", "GPIO-002")),
        ("I2CC-008", ("I2CC-008",)),
        ("CFG-022 (Errata 1: CHANNEL_ENABLE takes effect with the apply)", ("CFG-022",)),
        ("USB-001, 2, MSG-005, 6", ("USB-001", "USB-002", "MSG-005", "MSG-006")),
    ],
)
def test_a_bare_number_takes_the_prefix_of_the_id_before_it(text: str, expected: tuple) -> None:
    assert requirement_ids(text) == expected


SOURCE = """\
import pytest


# TS-WIRE-USB-003  Zero-length packet ends an exact-multiple request  [Mandatory]
# Covers: USB-014, 029
# Needs: usb-host
def test_plain():
    pass


# TS-WIRE-USB-004  A decorated test  [Mandatory when present]
# Covers: USB-030
@pytest.mark.requires("x")
@pytest.mark.slow
def test_decorated():
    pass


def test_without_a_header():
    pass


class TestGroup:
    # TS-WIRE-USB-005  A method  [Optional]
    # Covers: USB-031
    def test_method(self):
        pass
"""


def test_the_header_is_found_above_a_plain_a_decorated_and_a_method_test(tmp_path: Path) -> None:
    path = tmp_path / "test_x.py"
    path.write_text(SOURCE)

    found = {header.test_id: header for header in set(headers_in(path).values())}

    assert found["TS-WIRE-USB-003"] == TestHeader(
        "TS-WIRE-USB-003",
        "Zero-length packet ends an exact-multiple request",
        "Mandatory",
        ("USB-014", "USB-029"),
    )
    assert found["TS-WIRE-USB-004"].level == "Mandatory when present"
    assert found["TS-WIRE-USB-005"].requirements == ("USB-031",)
    assert len(found) == 3  # the test without a header has none


def test_the_header_is_found_by_the_first_line_of_the_function_or_of_its_decorator(
    tmp_path: Path,
) -> None:
    path = tmp_path / "test_y.py"
    path.write_text(SOURCE)
    decorator_line = SOURCE.splitlines().index('@pytest.mark.requires("x")') + 1

    assert header_of(path, decorator_line).test_id == "TS-WIRE-USB-004"
    assert header_of(path, decorator_line + 2).test_id == "TS-WIRE-USB-004"  # the def line


def test_every_test_of_the_suite_has_a_header_with_requirements() -> None:
    headers = all_headers(ROOT)

    assert len(headers) > 300
    assert all(header.requirements for header in headers), [
        header.test_id for header in headers if not header.requirements
    ]
    assert len({header.test_id for header in headers}) == len(headers), "a test id is used twice"
    assert set(SUITE_DIRECTORIES) >= {"wire", "driver"}


def test_server_hub_policy_has_an_independent_report_result() -> None:
    # A test's status counts for every requirement in its header, even on a non-hub.
    policy = [header for header in all_headers(ROOT) if "USB-040" in header.requirements]
    assert [header.test_id for header in policy] == ["TS-WIRE-USB-020"]
    assert policy[0].requirements == ("USB-040",)


def test_two_tests_of_one_file_with_the_same_header_are_two_headers(tmp_path: Path) -> None:
    (tmp_path / "wire").mkdir()
    (tmp_path / "wire" / "test_copied.py").write_text(
        "# TS-WIRE-USB-003  Zero-length packet  [Mandatory]\n"
        "# Covers: USB-014\n"
        "def test_original():\n    pass\n\n\n"
        "# TS-WIRE-USB-003  Zero-length packet  [Mandatory]\n"
        "# Covers: USB-014\n"
        "@pytest.mark.slow\n"
        "def test_copy_that_kept_the_header():\n    pass\n"
    )

    headers = all_headers(tmp_path)

    assert [header.test_id for header in headers] == ["TS-WIRE-USB-003", "TS-WIRE-USB-003"]
