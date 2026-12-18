# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulator device files: the default hub, and variants that say only what they change.

A variant starts with ``extends: simulator_usb_hub`` (``utils.device_config.read_device_yaml``),
so it cannot drift from the default.  These tests pin down how the files are combined, and that
every file in the directory is one the tools know about.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from simulator import run_variants
from simulator.bench import SimulatorBench
from simulator.config import load_hub_settings
from simulator.run_variants import VARIANTS
from utils.checks import Checks
from utils.device_config import SIMULATORS_DIR, load_device_config, overlay, read_device_yaml
from wire.usb import test_descriptors

DEFAULT = "simulator_usb_hub"
VARIANT_STEMS = [stem for stem in VARIANTS if stem != DEFAULT]


def test_every_simulator_device_file_is_a_listed_variant() -> None:
    files = {path.stem for path in SIMULATORS_DIR.glob("simulator_*.yaml")}
    assert files == set(VARIANTS)


@pytest.mark.parametrize("stem", VARIANT_STEMS)
def test_variant_extends_the_default_hub(stem: str) -> None:
    data = yaml.safe_load((SIMULATORS_DIR / f"{stem}.yaml").read_text())
    assert data.get("extends") == DEFAULT


@pytest.mark.parametrize("stem", VARIANT_STEMS)
def test_variant_differs_from_the_default(stem: str) -> None:
    default = read_device_yaml(SIMULATORS_DIR / f"{DEFAULT}.yaml")
    assert read_device_yaml(SIMULATORS_DIR / f"{stem}.yaml") != default


@pytest.mark.parametrize("stem", VARIANTS)
def test_variant_builds_a_simulated_device_and_a_product_definition(stem: str) -> None:
    path = SIMULATORS_DIR / f"{stem}.yaml"
    assert load_hub_settings(path).channels
    assert load_device_config(path).channels


def test_server_hub_rejects_interrupt_endpoints_and_sizes() -> None:
    hub = load_device_config(SIMULATORS_DIR / f"{DEFAULT}.yaml")
    # Check a general Device against the hub profile, independent of what it advertises.
    bench = SimulatorBench(SIMULATORS_DIR / "simulator_interrupt_in_out.yaml")
    check = Checks()
    with bench.open() as link:
        test_descriptors.test_server_hub_endpoint_set(link, hub, check)
    failures = "\n".join(check.failures())
    assert "USB-040" in failures
    assert "wMaxWrInterruptSize" in failures
    assert "wMaxRdInterruptSize" in failures


def test_hub_profile_requires_a_boolean(tmp_path: Path) -> None:
    path = tmp_path / "device.yaml"
    path.write_text('name: Device\nusb_hub: "false"\n')
    with pytest.raises(ValueError, match="usb_hub must be true or false"):
        load_device_config(path)


# ---- how the files are combined


def test_a_mapping_is_merged_key_by_key() -> None:
    merged = overlay({"usb": {"product": "A", "vendor_id": 1}}, {"usb": {"product": "B"}})
    assert merged == {"usb": {"product": "B", "vendor_id": 1}}


def test_channels_are_merged_by_name_and_a_new_one_is_added() -> None:
    base = {"channels": [{"name": "GPIO", "pins": 16}, {"name": "UART", "peer": "loopback"}]}
    changes = {"channels": [{"name": "UART", "peer": "agent"}, {"name": "SPI", "pins": 4}]}
    assert overlay(base, changes)["channels"] == [
        {"name": "GPIO", "pins": 16},
        {"name": "UART", "peer": "agent"},
        {"name": "SPI", "pins": 4},
    ]


def test_a_list_without_names_is_replaced() -> None:
    merged = overlay(
        {"loopback": [{"output": 0, "input": 1}]}, {"loopback": [{"output": 2, "input": 3}]}
    )
    assert merged == {"loopback": [{"output": 2, "input": 3}]}


def test_the_datagram_variant_adds_wires_to_the_default_hub() -> None:
    default = load_hub_settings(SIMULATORS_DIR / f"{DEFAULT}.yaml").channels[0]
    datagram = load_hub_settings(SIMULATORS_DIR / "simulator_datagram.yaml").channels[0]
    assert datagram.datagram_notify and not default.datagram_notify
    assert set(default.wiring.loopback) < set(datagram.wiring.loopback)


def test_extending_a_file_that_does_not_exist_is_an_error(tmp_path) -> None:
    path = tmp_path / "variant.yaml"
    path.write_text("extends: no_such_device\nname: X\n")
    with pytest.raises(ValueError, match="no_such_device"):
        read_device_yaml(path)


# ---- run_variants: a run that left no result is not a pass, and the failures are named
JUNIT_ONE_FAILED_ONE_PASSED = """<testsuites><testsuite>
<testcase classname="wire.cfg.test_a" name="test_passes"/>
<testcase classname="wire.cfg.test_a" name="test_fails"><failure message="x"/></testcase>
</testsuite></testsuites>"""


class FakePytest:
    """Stands in for the pytest subprocess: exits with a code and (maybe) writes the report."""

    def __init__(self, returncode: int, report: str | None) -> None:
        self.returncode = returncode
        self.report = report

    def __call__(self, command: list[str], **_: object) -> FakePytest:
        report_path = next(a for a in command if a.startswith("--junitxml=")).split("=", 1)[1]
        if self.report is not None:
            Path(report_path).write_text(self.report)
        return self


def run_with(monkeypatch: pytest.MonkeyPatch, fake: FakePytest):
    monkeypatch.setattr(run_variants.subprocess, "run", fake)
    return run_variants.run_variant(DEFAULT, [])


@pytest.mark.parametrize("returncode", [2, 3, 4, 130])  # interrupted, internal, usage, Ctrl-C
def test_a_pytest_run_that_did_not_finish_has_no_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], returncode: int
) -> None:
    assert run_with(monkeypatch, FakePytest(returncode, JUNIT_ONE_FAILED_ONE_PASSED)) is None
    assert DEFAULT in capsys.readouterr().out  # says which variant it was


def test_a_pytest_run_without_a_report_has_no_result(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_with(monkeypatch, FakePytest(0, None)) is None


def test_a_run_with_a_failing_test_is_read_as_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    outcomes = run_with(monkeypatch, FakePytest(1, JUNIT_ONE_FAILED_ONE_PASSED))

    assert outcomes == {
        "wire.cfg.test_a::test_passes": ("passed", ""),
        "wire.cfg.test_a::test_fails": ("failed", ""),
    }


def test_variant_runner_rejects_unknown_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_variants, "run_variant", lambda *_: pytest.fail("unexpected run"))
    assert run_variants.main(["--unknown"]) == 2


def test_variant_runner_forwards_pytest_arguments_to_every_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = []

    def record_run(stem: str, arguments: list[str]) -> dict:
        runs.append((stem, arguments))
        return {}

    monkeypatch.setattr(run_variants, "run_variant", record_run)
    assert run_variants.main(["--", "-k", "cfg"]) == 0
    assert runs == [(stem, ["-k", "cfg"]) for stem in VARIANTS]


def test_the_exit_status_is_1_and_the_failed_test_is_named_when_a_variant_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run_variants, "VARIANTS", (DEFAULT, "simulator_datagram"))
    results = {
        DEFAULT: {"t::passes_here": ("passed", ""), "t::fails_here": ("failed", "")},
        "simulator_datagram": {"t::passes_here": ("passed", ""), "t::fails_here": ("passed", "")},
    }  # fails_here passes on the other variant: it must still be named
    monkeypatch.setattr(run_variants, "run_variant", lambda stem, arguments: results[stem])

    assert run_variants.main([]) == 1

    assert "failed   t::fails_here" in capsys.readouterr().out


def test_the_exit_status_is_1_when_a_variant_left_no_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_variants, "VARIANTS", (DEFAULT, "simulator_datagram"))
    results = {DEFAULT: {"t::passes": ("passed", "")}, "simulator_datagram": None}
    monkeypatch.setattr(run_variants, "run_variant", lambda stem, arguments: results[stem])

    assert run_variants.main([]) == 1


def test_the_exit_status_is_0_when_every_variant_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_variants, "VARIANTS", (DEFAULT,))
    monkeypatch.setattr(
        run_variants, "run_variant", lambda stem, arguments: {"t::passes": ("passed", "")}
    )

    assert run_variants.main([]) == 0
