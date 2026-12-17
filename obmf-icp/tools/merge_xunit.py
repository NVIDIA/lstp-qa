# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Merge the XUnit (JUnit) files of several test runs into one file.

Every run writes a file (``pytest --junitxml=junit-<run>.xml``).  This puts them side by side
in one file: one ``<testsuite>`` per run, named after the run, with the totals of all of them on
the root.  Nothing is dropped or recounted: a test case is copied as it is.

    python3 tools/merge_xunit.py junit-*.xml --output merged.xml

It prints one line per run.  The exit status is 0 whatever the tests did (the runs that made them
have failed already); it is 1 when there is no input, or an input is not XUnit.  A named input
that is not a file (a job that crashed before pytest wrote its XML) is reported on stderr and
left out, so the missing run does not pass for one that was never asked for.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

COUNTED = ("tests", "failures", "errors", "skipped")


@dataclass
class Totals:
    tests: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    seconds: float = 0.0

    def add(self, suite: ElementTree.Element) -> None:
        self.tests += int(suite.get("tests", 0))
        self.failures += int(suite.get("failures", 0))
        self.errors += int(suite.get("errors", 0))
        self.skipped += int(suite.get("skipped", 0))
        self.seconds += float(suite.get("time", 0))

    @property
    def passed(self) -> int:
        return self.tests - self.failures - self.errors - self.skipped


def job_name(path: Path) -> str:
    """``junit-wire_usb_hub.xml`` is the report of the run ``wire_usb_hub``."""
    return path.stem.removeprefix("junit-")


def suites_of(path: Path) -> list[ElementTree.Element]:
    root = ElementTree.parse(path).getroot()
    if root.tag == "testsuite":
        return [root]
    if root.tag == "testsuites":
        return list(root.iter("testsuite"))
    raise ValueError(f"{path} is not XUnit: its root element is <{root.tag}>")


def merge(inputs: list[Path]) -> tuple[ElementTree.Element, dict[str, Totals]]:
    """The merged ``<testsuites>`` element, and the totals of each run by name."""
    merged = ElementTree.Element("testsuites", name="obmf-icp")
    per_job: dict[str, Totals] = {}
    for path in sorted(inputs):
        job = job_name(path)
        totals = per_job.setdefault(job, Totals())
        for suite in suites_of(path):
            suite.set("name", job)
            merged.append(suite)
            totals.add(suite)
    everything = Totals()
    for suite in merged:
        everything.add(suite)
    for name, value in zip(
        COUNTED,
        (everything.tests, everything.failures, everything.errors, everything.skipped),
        strict=True,
    ):
        merged.set(name, str(value))
    merged.set("time", f"{everything.seconds:.3f}")
    return merged, per_job


def summary_line(name: str, totals: Totals) -> str:
    return (
        f"{name:60} {totals.passed:5} passed {totals.failures + totals.errors:4} failed "
        f"{totals.skipped:4} skipped {totals.seconds:8.1f} s"
    )


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inputs", nargs="+", type=Path, help="the junit-*.xml files")
    parser.add_argument("--output", "-o", type=Path, required=True, help="the merged file")
    options = parser.parse_args(arguments)

    existing = [path for path in options.inputs if path.is_file()]
    for path in options.inputs:
        if path not in existing:
            print(f"warning: {path} is not a file, so that run is not merged", file=sys.stderr)
    if not existing:
        print("no XUnit file to merge", file=sys.stderr)
        return 1
    try:
        merged, per_job = merge(existing)
    except (ValueError, ElementTree.ParseError) as error:
        print(error, file=sys.stderr)
        return 1

    ElementTree.indent(merged)
    ElementTree.ElementTree(merged).write(options.output, encoding="utf-8", xml_declaration=True)
    for name, totals in per_job.items():
        print(summary_line(name, totals))
    total = Totals()
    for suite in merged:
        total.add(suite)
    print(summary_line(f"all {len(per_job)} runs -> {options.output}", total))
    return 0


if __name__ == "__main__":
    sys.exit(main())
