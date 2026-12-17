# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The split between the unattended suites and ``manual/`` holds.

``wire/`` and ``driver/`` run on any host and need nothing connected but the USB cable (and
the wires and the power switch that the device file declares).  A test that needs an instrument on
the Device's pins, buses or power belongs in ``manual/`` (``manual/driver/`` for the driver run).
Both directions are checked, on the fixtures each test uses, the ones that other fixtures and
``requires`` marks ask for included:

    * no ``wire/`` or ``driver/`` test uses an instrument;
    * every ``manual/`` test uses one, otherwise it should move back.

An instrument is a fixture of ``INSTRUMENTS``.  Add the name when a new tool is added.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
INSTRUMENTS = {
    "i2c_fixture",  # holds SCL or SDA low, plays targets
    "i2c_analyser",  # records the I2C bus
    "i2c_injector",  # spikes and Host Notify
    "line_analyser",  # measures the UART TX line
    "logic_analyser",  # sees an undriven GPIO pad, records transitions
    "lab_pin_driver",  # a pin driver that does not go through the Device
    "uart_peer",  # the agent at the other end of the UART
    "speed_control",  # forces the USB link to a speed
}


def fixtures_used(directory: str, tmp_path: Path) -> dict[str, list[str]]:
    report = tmp_path / f"{directory}.json"
    environment = {
        **os.environ,
        "FIXTURE_REPORT": str(report),
        "PYTHONPATH": str(Path(__file__).parent),
    }
    command = [
        sys.executable, "-m", "pytest", directory, "--collect-only", "-q", "--simulator",
        "-p", "no:cacheprovider", "-p", "fixture_report_plugin",
    ]  # fmt: skip
    result = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True, check=False
    )
    assert report.exists(), f"collecting {directory} failed:\n{result.stdout}\n{result.stderr}"
    return json.loads(report.read_text())


@pytest.fixture(scope="module")
def wire_tests(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    return fixtures_used("wire", tmp_path_factory.mktemp("wire"))


@pytest.fixture(scope="module")
def driver_tests(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    return fixtures_used("driver", tmp_path_factory.mktemp("driver"))


@pytest.fixture(scope="module")
def manual_tests(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    return fixtures_used("manual", tmp_path_factory.mktemp("manual"))


def instruments_used(tests: dict[str, list[str]]) -> dict[str, list[str]]:
    return {
        test_id: sorted(INSTRUMENTS & set(fixtures))
        for test_id, fixtures in tests.items()
        if INSTRUMENTS & set(fixtures)
    }


def test_no_wire_test_needs_an_instrument(wire_tests: dict[str, list[str]]) -> None:
    offenders = instruments_used(wire_tests)

    assert not offenders, f"move these to manual/ (the instruments they use): {offenders}"


def test_no_driver_test_needs_an_instrument(driver_tests: dict[str, list[str]]) -> None:
    offenders = instruments_used(driver_tests)

    assert not offenders, f"move these to manual/driver/ (the instruments they use): {offenders}"


def test_every_manual_test_needs_an_instrument(manual_tests: dict[str, list[str]]) -> None:
    idle = [
        test_id for test_id, fixtures in manual_tests.items() if not INSTRUMENTS & set(fixtures)
    ]

    assert not idle, f"these need no instrument, so they belong in wire/: {idle}"


def test_every_directory_has_tests(
    wire_tests: dict[str, list[str]],
    driver_tests: dict[str, list[str]],
    manual_tests: dict[str, list[str]],
) -> None:
    """A collection that found nothing would make the checks above pass for nothing."""
    assert wire_tests
    assert driver_tests
    assert manual_tests
