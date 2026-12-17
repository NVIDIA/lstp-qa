# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A pytest plugin that writes the fixtures each collected test uses, as JSON.

Used by ``test_no_instruments_outside_manual.py``, which runs pytest in a child process with
``-p fixture_report_plugin`` and ``FIXTURE_REPORT=<file>``.  The list is the whole closure: it
includes the fixtures that other fixtures ask for, and those that the requirements of a
``requires`` mark read (they are fetched while the test runs, so pytest does not list them).
"""

from __future__ import annotations

import json
import os

from requires import REQUIREMENTS


def fixtures_of(item) -> set[str]:
    names = set(item.fixturenames)
    for marker in item.iter_markers("requires"):
        for requirement in marker.args:
            names |= set(REQUIREMENTS[requirement].fixtures())
    return names


def pytest_collection_finish(session) -> None:
    report = {item.nodeid: sorted(fixtures_of(item)) for item in session.items}
    with open(os.environ["FIXTURE_REPORT"], "w") as out:
        json.dump(report, out)
