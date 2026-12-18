# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What each test says about itself in the comment above it: its id, title and requirements.

Every test starts with a header, written for the reader of the test specification:

    # TS-WIRE-USB-003  Zero-length packet ends an exact-multiple request  [Mandatory]
    # Covers: USB-014, 029
    # Needs: usb-host

This module reads those lines, so the id and the requirements of a test are data and not only
comments: the report names the failing requirements from them, and a vendor file refers to tests
and requirements by these ids.  ``029`` after ``USB-014`` is ``USB-029``: a bare number takes the
prefix of the id before it.

The file is read with ``ast``, so a header above a decorator or a class method is found the same
way as one above a plain function.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

TITLE_LINE = re.compile(r"#\s*(TS-[A-Z0-9-]+)\s+(?P<title>.*?)\s*(?:\[(?P<level>[^\]]*)\])?\s*$")
REQUIREMENT_ID = re.compile(r"[A-Z][A-Z0-9]*-\d+|(?<![\w-])\d+(?![\w-])")
SUITE_DIRECTORIES = ("wire", "driver", "manual", "system")
NOT_REQUIRED = "not required"  # a skip reason that starts with this is reported as "not required"


@dataclass(frozen=True)
class TestHeader:
    test_id: str  # TS-WIRE-USB-003
    title: str
    level: str  # Mandatory, Mandatory when present, Recommended, Optional
    requirements: tuple[str, ...]  # USB-014, USB-029

    __test__ = False  # not a test class, whatever its name starts with


def requirement_ids(text: str) -> tuple[str, ...]:
    """The ids in ``USB-014, 029``: a bare number takes the prefix of the id before it."""
    without_remarks = re.sub(r"\([^)]*\)", "", text)  # "(Errata 1: ...)" is not an id
    ids: list[str] = []
    prefix = ""
    for found in REQUIREMENT_ID.findall(without_remarks):
        if found.isdigit():
            found = f"{prefix}-{found.zfill(3)}"
        else:
            prefix = found.rsplit("-", 1)[0]
        ids.append(found)
    return tuple(ids)


def parse_header(comment_lines: list[str]) -> TestHeader | None:
    """The header in the comment lines above a test; ``None`` when there is no ``# TS-`` line."""
    test_id, title, level = "", "", ""
    covered: list[str] = []
    for line in comment_lines:
        stripped = line.strip()
        # A line-length exemption follows the level, not the test title.
        title_line = TITLE_LINE.match(stripped.removesuffix("# noqa: E501").rstrip())
        if title_line and not test_id:
            test_id = title_line.group(1)
            title = title_line.group("title")
            level = title_line.group("level") or ""
        elif stripped.startswith("# Covers:"):
            covered += requirement_ids(stripped.removeprefix("# Covers:"))
    if not test_id:
        return None
    return TestHeader(test_id, title, level, tuple(dict.fromkeys(covered)))


def comment_block_above(lines: list[str], first_line: int) -> list[str]:
    """The comment lines directly above line ``first_line`` (1-based), top to bottom."""
    block: list[str] = []
    index = first_line - 2
    while index >= 0 and lines[index].lstrip().startswith("#"):
        block.append(lines[index])
        index -= 1
    return block[::-1]


@cache
def headers_in(path: Path) -> dict[int, TestHeader]:
    """The header of each test of a file, by the line where the test starts.

    Both the line of the ``def`` and the line of its first decorator are keys, because the
    interpreter and ``ast`` do not agree on which one is "the first line" of a decorated function.
    """
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    found: dict[int, TestHeader] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test"):
            continue
        first = min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])
        header = parse_header(comment_block_above(lines, first))
        if header is not None:
            found[first] = found[node.lineno] = header
    return found


def header_of(path: Path, first_line: int) -> TestHeader | None:
    """The header of the test of ``path`` that starts at ``first_line`` (``co_firstlineno``)."""
    return headers_in(path).get(first_line)


def all_headers(root: Path) -> list[TestHeader]:
    """Every header under the suite directories of ``root``, for checks of the whole suite."""
    headers: list[TestHeader] = []
    for directory in SUITE_DIRECTORIES:
        for path in sorted((root / directory).rglob("test_*.py")):
            # headers_in lists one header object under two lines of the same test (its ``def``
            # and its first decorator).  Keep one per object, not one per value: two tests with
            # the same header text are two headers, and a duplicate id check has to see both.
            one_per_test = {id(header): header for header in headers_in(path).values()}
            headers += sorted(one_per_test.values(), key=lambda header: header.test_id)
    return headers
