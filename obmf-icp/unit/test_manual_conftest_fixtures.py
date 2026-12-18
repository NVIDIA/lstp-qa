# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The conftest files of ``manual/`` get the fixtures of ``wire/`` and ``driver/`` by a star import.

A star import takes every public name of the module, unless the module defines ``__all__``; then
it takes only the names listed there and the fixtures that are left out disappear from ``manual/``
without an error until a test asks for one.  The first test fails as soon as a module that is
star-imported defines ``__all__``; the second checks that each star import names a conftest that
exists, so a rename in ``wire/`` or ``driver/`` shows here and not as a collection error.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
MANUAL_CONFTESTS = sorted((ROOT / "manual").rglob("conftest.py"))


def star_imported_modules(conftest: Path) -> list[str]:
    """Dotted names of the modules this conftest imports with ``from <module> import *``."""
    tree = ast.parse(conftest.read_text())
    return [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module
        and any(alias.name == "*" for alias in node.names)
    ]


def module_file(dotted_name: str) -> Path:
    return ROOT.joinpath(*dotted_name.split(".")).with_suffix(".py")


STAR_IMPORTS = [
    pytest.param(conftest, module, id=f"{conftest.parent.relative_to(ROOT)}-{module}")
    for conftest in MANUAL_CONFTESTS
    for module in star_imported_modules(conftest)
]


def test_manual_conftests_star_import_something() -> None:
    assert STAR_IMPORTS, "no manual conftest star-imports fixtures: this check has gone stale"


@pytest.mark.parametrize(("conftest", "module"), STAR_IMPORTS)
def test_star_imported_conftest_exists(conftest: Path, module: str) -> None:
    assert module_file(module).is_file(), f"{conftest.relative_to(ROOT)} imports {module}"


@pytest.mark.parametrize(("conftest", "module"), STAR_IMPORTS)
def test_star_imported_conftest_has_no_all(conftest: Path, module: str) -> None:
    tree = ast.parse(module_file(module).read_text())
    assigned = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert "__all__" not in assigned, (
        f"{module} defines __all__, so `from {module} import *` in "
        f"{conftest.relative_to(ROOT)} drops every fixture it does not list"
    )
