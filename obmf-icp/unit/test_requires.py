# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``requires.py`` is the one table of skips, and every test uses it the same way.

* every name in a ``requires`` mark is in the table;
* every requirement in the table is used by a test (a stale one is deleted, not kept);
* no ``needs_*`` fixture comes back in a conftest, which would be a second way to skip;
* ``after=`` names requirements that exist, and does not loop.
"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

import pytest
from requires import REQUIREMENTS, require, unmet_reason
from unit.fake_device import configuration_descriptor
from utils.usb.descriptors import parse_configuration

ROOT = Path(__file__).parent.parent
SUITES = ("wire", "manual", "driver", "system")


def python_files(pattern: str) -> list[Path]:
    return [path for suite in SUITES for path in (ROOT / suite).rglob(pattern)]


def names_in_requires_marks(path: Path) -> list[str]:
    """Strings in ``pytest.mark.requires(...)``, and in the tuples such a call unpacks."""
    tree = ast.parse(path.read_text())
    tuples = {
        target.id: [part.value for part in node.value.elts if isinstance(part, ast.Constant)]
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    names: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "pytest.mark.requires"):
            continue
        for argument in node.args:
            if isinstance(argument, ast.Constant):
                names.append(argument.value)
            elif isinstance(argument, ast.Starred) and isinstance(argument.value, ast.Name):
                if argument.value.id not in tuples:
                    pytest.fail(
                        f"{path}: pytest.mark.requires(*{argument.value.id}) unpacks a name that "
                        "is not a tuple of strings assigned in the same file; write the tuple "
                        "there, or list the names in the mark"
                    )
                names += tuples[argument.value.id]
    return names


@pytest.fixture(scope="module")
def names_used() -> set[str]:
    return {name for path in python_files("*.py") for name in names_in_requires_marks(path)}


def test_every_name_used_by_a_test_is_in_the_table(names_used: set[str]) -> None:
    assert not names_used - REQUIREMENTS.keys()


def names_reached_through_after(names: set[str]) -> set[str]:
    """``names`` and every requirement that one of them comes ``after``, and so on."""
    reached = set(names)
    pending = [name for name in names if name in REQUIREMENTS]
    while pending:
        for earlier in REQUIREMENTS[pending.pop()].after:
            if earlier not in reached:
                reached.add(earlier)
                pending.append(earlier)
    return reached


def test_every_requirement_is_used_by_a_test(names_used: set[str]) -> None:
    # A requirement that only another one comes ``after`` is still needed at run time.
    unused = REQUIREMENTS.keys() - names_reached_through_after(names_used)
    assert not unused, f"no test requires these, delete them from requires.py: {sorted(unused)}"


def test_no_gate_fixture_is_left_in_a_conftest() -> None:
    gates = [
        f"{path.relative_to(ROOT)}:{node.name}"
        for path in python_files("conftest.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.FunctionDef) and node.name.startswith("needs_")
    ]

    assert not gates, f"add these to requires.py and use pytest.mark.requires: {gates}"


def test_every_requirement_comes_after_requirements_that_exist() -> None:
    for requirement in REQUIREMENTS.values():
        assert set(requirement.after) <= REQUIREMENTS.keys(), requirement.name


def test_a_requirement_does_not_come_after_itself() -> None:
    for name, requirement in REQUIREMENTS.items():
        prerequisites = names_reached_through_after(set(requirement.after))
        assert name not in prerequisites, f"cyclic prerequisite for {name}"


class FakeRequest:
    """Answers ``getfixturevalue`` from a dict, and records what was asked for."""

    def __init__(self, **fixtures: object) -> None:
        self.fixtures = fixtures
        self.asked: list[str] = []

    def getfixturevalue(self, name: str) -> object:
        self.asked.append(name)
        return self.fixtures[name]


class Uart:
    def __init__(self, peer: str | None, rx_buffer: int | None = 16) -> None:
        self.peer = peer
        self.rx_buffer = rx_buffer


def test_a_met_requirement_gives_no_reason() -> None:
    assert unmet_reason("agent_peer", FakeRequest(uart=Uart("agent"))) is None


@pytest.mark.parametrize(
    "out_size, in_size, write_limit, read_limit, should_run",
    [
        pytest.param(32, 64, 33, 64, True, id="only-out-spans-packets"),
        pytest.param(64, 32, 64, 33, True, id="only-in-spans-packets"),
        pytest.param(64, 32, 64, 32, False, id="each-fits-its-own-endpoint"),
    ],
)
def test_multi_packet_gate_uses_the_endpoint_for_each_direction(
    out_size: int, in_size: int, write_limit: int, read_limit: int, should_run: bool
) -> None:
    raw = configuration_descriptor(mps=in_size, out_mps=out_size)
    block = parse_configuration(raw).interfaces[0]
    limits = replace(
        block.functional[0], w_max_wr_transfer_size=write_limit, w_max_rd_transfer_size=read_limit
    )
    request = FakeRequest(obmf_interface_block=block, functional_descriptor=limits)

    reason = unmet_reason("messages_longer_than_a_packet", request)

    if should_run:
        assert reason is None
    else:
        assert reason is not None
        assert f"Bulk OUT {out_size}, Bulk IN {in_size}" in reason


def test_an_unmet_requirement_gives_the_reason_that_is_the_skip_message() -> None:
    reason = unmet_reason("agent_peer", FakeRequest(uart=Uart("loopback")))

    assert reason == "the device config does not say peer: agent"


def test_the_requirements_that_come_first_are_checked_first() -> None:
    """receive_buffer comes after agent_peer: with a loopback it says so, not 'rx_buffer'."""
    reason = unmet_reason("receive_buffer", FakeRequest(uart=Uart("loopback", rx_buffer=None)))

    assert reason == "the device config does not say peer: agent"


def test_a_requirement_reads_only_the_fixtures_it_names() -> None:
    request = FakeRequest(uart=Uart("agent"))

    unmet_reason("agent_peer", request)

    assert request.asked == ["uart"]


def test_require_skips_the_test_with_the_reason() -> None:
    with pytest.raises(pytest.skip.Exception, match="does not say peer: loopback"):
        require(FakeRequest(uart=Uart("agent")), "loopback_peer")


def test_a_requirement_reached_only_through_after_is_not_unused() -> None:
    dependent = next(requirement for requirement in REQUIREMENTS.values() if requirement.after)
    earlier = dependent.after[0]

    reached = names_reached_through_after({dependent.name})

    assert earlier in reached
    assert earlier not in {dependent.name}  # no test names it: only the chain does


def test_a_starred_name_that_is_not_a_tuple_of_the_same_file_is_reported_with_the_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "test_shared.py"
    path.write_text(
        "import pytest\nfrom helpers import SHARED\n\n"
        "@pytest.mark.requires(*SHARED)\ndef test_x():\n    pass\n"
    )

    with pytest.raises(pytest.fail.Exception, match=r"test_shared.py: .*\*SHARED"):
        names_in_requires_marks(path)
