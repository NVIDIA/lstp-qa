# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run the wire and manual suites against every simulated Device model, and show what never ran.

Some tests need a Device with a feature the default simulated hub lacks (no manufacturing mode,
no runtime configuration, a Consumer channel).  Each of those is a file in
``devices/simulator/`` (see the README there), and one pytest run per file covers them all.
After the runs this script lists every test that was skipped or failed in all of them: that list
is what the simulator cannot run.

The driver suite is not part of it: it needs Linux, the ``obmf`` module and the simulator over
USB/IP (``simulator/scripts/sim_attach``), see README.md, "Run the driver tests".

Usage, from ``obmf-icp/``:

    .venv/bin/python -m simulator.run_variants
    .venv/bin/python -m simulator.run_variants -- -k cfg      # extra arguments for pytest

The exit status is 1 when a test failed in any run or a run left no result, 2 for invalid usage.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from collections import defaultdict
from pathlib import Path

VARIANTS = (
    "simulator_usb_hub",  # the default hub: bulk endpoints only, what a USB hub implements
    "simulator_interrupt_in",  # Interrupt IN, no Interrupt OUT: answers go on Bulk OUT
    "simulator_interrupt_in_out",  # Interrupt IN and OUT, as a device that is not a hub may have
    "simulator_datagram",  # notifications are datagrams on a small Interrupt IN
    "simulator_no_manufacturing",  # no manufacturing mode
    "simulator_no_runtime_config",  # no runtime configuration
    "simulator_slow_apply",  # channel configuration validation finishes after the acknowledgement
    "simulator_uart_agent",  # a Consumer UART whose TX goes to an agent: flow control, carrier
)
SUITES = ("wire", "manual")
ROOT = Path(__file__).parent.parent


# pytest exit codes that leave a report to read: 0 all passed, 1 some failed, 5 nothing collected
EXIT_CODES_WITH_A_REPORT = (0, 1, 5)


def run_variant(stem: str, pytest_arguments: list[str]) -> dict[str, tuple[str, str]] | None:
    """Run the suites on one device file; returns ``test id -> (outcome, reason)``.

    ``None`` when the run left no result to read: pytest was interrupted, crashed or refused its
    arguments, so what it did run says nothing about the Device.
    """
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "report.xml"
        command = [
            sys.executable, "-m", "pytest", *SUITES, "--simulator", "--device", stem,
            "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *pytest_arguments,
        ]  # fmt: skip
        completed = subprocess.run(command, cwd=ROOT, check=False, stdout=subprocess.DEVNULL)
        if completed.returncode not in EXIT_CODES_WITH_A_REPORT or not report.exists():
            print(f"{stem}: pytest exited with {completed.returncode}; there is no usable result")
            return None
        return read_outcomes(report)


def read_outcomes(report: Path) -> dict[str, tuple[str, str]]:
    outcomes = {}
    for case in ElementTree.parse(report).getroot().iter("testcase"):
        test_id = f"{case.get('classname')}::{case.get('name')}"
        skipped = case.find("skipped")
        if skipped is not None:
            outcomes[test_id] = ("skipped", skipped.get("message", ""))
        elif case.find("failure") is not None or case.find("error") is not None:
            outcomes[test_id] = ("failed", "")
        else:
            outcomes[test_id] = ("passed", "")
    return outcomes


def main(arguments: list[str]) -> int:
    if arguments and arguments[0] != "--":
        print("usage: python -m simulator.run_variants [-- pytest arguments]", file=sys.stderr)
        return 2
    pytest_arguments = arguments[1:]
    outcomes_by_test: dict[str, list[tuple[str, str]]] = defaultdict(list)
    failed = False
    for stem in VARIANTS:
        outcomes = run_variant(stem, pytest_arguments)
        if outcomes is None:
            failed = True  # a variant that did not run is not a pass
            continue
        kinds = [kind for kind, _ in outcomes.values()]
        failed_count = kinds.count("failed")
        print(
            f"{stem:32} {kinds.count('passed'):4} passed {kinds.count('skipped'):4} skipped "
            f"{failed_count:3} failed"
        )
        failed = failed or failed_count > 0
        for test_id, outcome in outcomes.items():
            outcomes_by_test[test_id].append(outcome)
            if outcome[0] == "failed":  # it may pass on the other variants: name it here
                print(f"    failed   {test_id}")

    never_ran = {
        test_id: outcomes
        for test_id, outcomes in outcomes_by_test.items()
        if not any(kind == "passed" for kind, _ in outcomes)
    }
    ran = len(outcomes_by_test) - len(never_ran)
    print(f"\n{ran} of {len(outcomes_by_test)} tests passed in at least one run.")
    if never_ran:
        print(f"{len(never_ran)} never passed:")
        for test_id, outcomes in sorted(never_ran.items()):
            kind, reason = outcomes[0]
            print(f"  {kind:8} {test_id}  [{reason}]")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
