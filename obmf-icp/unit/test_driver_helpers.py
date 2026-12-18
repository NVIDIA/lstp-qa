# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The small helpers the driver cases use: bounded reads, bounded waits, background edges.

None needs a Device: the I2C tool, the capture and the pin driver are stand-ins.
"""

from __future__ import annotations

import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from driver import conftest as fixtures
from utils import capture_waits, driver
from utils.gpio import interrupt_requests, tools
from utils.gpio.edges import rising_edges_in_background
from utils.gpio.interrupt_requests import NO_RESPONSE, wait_for_interrupt_config_requests
from utils.gpio.libgpiod import LineInfo
from utils.gpio.lines import PinLine
from utils.i2c import memory_reads
from utils.i2c.memory_reads import read_from_pointer_0
from utils.i2c.tools import ToolResult
from utils.linux import root_scripts
from utils.linux.kernel_log import KernelLog
from utils.linux.root_scripts import TIMED_OUT_EXIT_STATUS, run_as_root
from utils.linux.sysfs import Sysfs
from utils.usb.usb import UsbLocation

LOCATION = UsbLocation(1, (2,), "1-2:1.0")


def test_usb_reset_uses_the_current_usbfs_node(monkeypatch, tmp_path: Path) -> None:
    devices = tmp_path / "bus/usb/devices"
    (devices / "1-2").mkdir(parents=True)
    (devices / "1-2/devnum").write_text("15\n")
    (devices / LOCATION.sysfs_name).mkdir()
    sysfs = Sysfs(tmp_path)
    node = tmp_path / "usbfs/001/015"
    node.parent.mkdir(parents=True)
    node.touch()
    ioctl = Mock()
    discovery = Mock()
    monkeypatch.setattr(driver, "_discovery_reports", lambda location: 7)
    monkeypatch.setattr(driver, "_wait_for_discovery", discovery)
    monkeypatch.setattr(driver.fcntl, "ioctl", ioctl)
    monkeypatch.setattr(driver, "USBFS_ROOT", tmp_path / "usbfs")
    driver.reset_usb_port(LOCATION, sysfs)
    usb, operation = ioctl.call_args.args
    assert Path(usb.name) == node and usb.closed
    assert operation == 0x5514
    discovery.assert_called_once_with(LOCATION, sysfs, 7)


def test_exercise_uses_only_the_named_test_pins(monkeypatch) -> None:
    pins = SimpleNamespace(a=PinLine(4, "A"), c=PinLine(5, "C"))
    sysfs = Mock(spec=Sysfs)
    sysfs.gpiochips.return_value = ["chip"]
    sysfs.i2c_adapters.return_value = [8]
    sysfs.ttys.return_value = ["tty"]
    lines = [
        LineInfo(0, "other-output", "output", ()),
        LineInfo(1, "other-input", "input", ()),
        LineInfo(4, "A", "output", ()),
        LineInfo(5, "C", "input", ()),
    ]
    get, hold = Mock(), Mock(return_value=nullcontext())
    monkeypatch.setattr(tools, "gpioinfo", lambda chip: lines)
    monkeypatch.setattr(tools, "gpioget", get)
    monkeypatch.setattr(tools, "gpioset_running", hold)
    monkeypatch.setattr("utils.i2c.tools.i2cget", Mock())
    monkeypatch.setattr("utils.uart.tty.write_to_tty", Mock())
    driver.exercise_every_channel(LOCATION, pins, sysfs)
    get.assert_called_once_with("chip", ["C"])
    hold.assert_called_once_with("chip", {"A": 0})
    lines.append(LineInfo(6, "A", "output", ()))
    with pytest.raises(pytest.fail.Exception, match="expected 'A'"):
        driver.exercise_every_channel(LOCATION, pins, sysfs)
    assert hold.call_count == 1


def test_lab_pin_driver_releases_both_inputs_even_after_failure() -> None:
    lab = Mock()
    bench = Mock()
    bench.pin_driver.return_value = lab
    pins = SimpleNamespace(c=PinLine(5, "C"), d=PinLine(9, "D"))
    fixture = fixtures.pin_driver.__wrapped__(bench, Mock(), LOCATION, pins)
    stimulus = next(fixture)
    stimulus.set_level(pins.c.index, 0)
    stimulus.pulse_high(pins.d.index, 200)
    lab.pulse_high.assert_called_once_with(9, 200)
    lab.release.side_effect = [OSError("failed to release D"), None]
    with pytest.raises(OSError, match="release D"):
        fixture.close()
    assert [call.args for call in lab.release.call_args_list] == [(9,), (5,)]


def test_a_bind_timeout_fails_before_polling_function_devices(monkeypatch: pytest.MonkeyPatch):
    sysfs = Mock(spec=Sysfs)
    sysfs.driver_is_bound.return_value = False
    monkeypatch.setattr(driver, "DISCOVERY_LIMIT_S", 0)
    with pytest.raises(pytest.fail.Exception, match="did not bind to 1-2:1.0"):
        driver._wait_for_discovery(LOCATION, sysfs)
    sysfs.function_devices.assert_not_called()


@pytest.mark.parametrize("published", [False, True])
def test_discovery_without_a_log_requires_a_function_device(monkeypatch, published):
    sysfs = Mock(spec=Sysfs)
    sysfs.driver_is_bound.return_value = True
    sysfs.function_devices.return_value = [Mock()] if published else []
    monkeypatch.setattr(driver, "DISCOVERY_REPORT_LIMIT_S", 0)
    monkeypatch.setattr(driver, "DISCOVERY_QUIET_S", 0)
    monkeypatch.setattr(driver, "REBIND_SETTLE_S", 0)
    monkeypatch.setattr(driver, "_discovery_reports", lambda location, log: 1)
    if published:
        driver._wait_for_discovery(LOCATION, sysfs, reports_before=1)
        assert sysfs.driver_is_bound.call_count == 2
    else:
        with pytest.raises(pytest.fail.Exception, match="no discovery result"):
            driver._wait_for_discovery(LOCATION, sysfs, reports_before=1)


def test_only_a_refusal_case_can_inspect_an_unbound_driver(monkeypatch: pytest.MonkeyPatch):
    sysfs = Mock(spec=Sysfs)
    sysfs.driver_is_bound.return_value = False
    log = Mock(spec=KernelLog)
    log.lines.return_value = []
    reason = "unsupported OBMF-ICP version 2.0"
    log.since.return_value = [f"obmf {LOCATION.sysfs_name}: {reason}"]
    monkeypatch.setattr(driver, "DISCOVERY_LIMIT_S", 0)
    with pytest.raises(pytest.fail.Exception, match="did not bind"):
        driver.rebind_driver(LOCATION, sysfs, log)
    refused = driver.rebind_driver(LOCATION, sysfs, log, allow_bind_refusal=True)
    assert refused.log == [reason]


def test_a_driver_that_detaches_during_discovery_is_not_bound(monkeypatch: pytest.MonkeyPatch):
    sysfs = Mock(spec=Sysfs)
    sysfs.driver_is_bound.side_effect = [True, False]
    sysfs.function_devices.return_value = []
    monkeypatch.setattr(driver, "DISCOVERY_QUIET_S", 0)
    monkeypatch.setattr(driver, "REBIND_SETTLE_S", 0)
    with pytest.raises(pytest.fail.Exception, match="detached"):
        driver._wait_for_discovery(LOCATION, sysfs)


def printed(data: bytes) -> str:
    return " ".join(f"0x{byte:02x}" for byte in data)


class FakeTransfer:
    """An ``i2ctransfer`` that answers each read from a memory, and then fails or goes empty."""

    def __init__(self, memory: bytes, fail_after: int | None = None, empty: bool = False) -> None:
        self.memory, self.fail_after, self.empty, self.calls = memory, fail_after, empty, 0

    def __call__(self, adapter: int, *messages: list[str]) -> ToolResult:
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            return ToolResult("", 1, 0.0)
        if self.empty:
            return ToolResult("", 0, 0.0)
        offset = int(messages[0][-1], 16)
        length = int(messages[1][0].removeprefix("r").split("@")[0])
        return ToolResult(printed(self.memory[offset : offset + length]), 0, 0.0)


def test_read_from_pointer_0_reads_in_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    transfer = FakeTransfer(bytes(range(256)))
    monkeypatch.setattr(memory_reads, "i2ctransfer", transfer)
    assert read_from_pointer_0(1, 200) == bytes(range(200))
    assert transfer.calls == 4  # 64 + 64 + 64 + 8


def test_read_from_pointer_0_stops_when_a_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_reads, "i2ctransfer", FakeTransfer(bytes(range(256)), fail_after=1))
    assert read_from_pointer_0(1, 200) == bytes(range(64))


def test_read_from_pointer_0_stops_when_a_read_returns_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transfer = FakeTransfer(bytes(range(256)), empty=True)
    monkeypatch.setattr(memory_reads, "i2ctransfer", transfer)
    assert read_from_pointer_0(1, 200) == b""
    assert transfer.calls == 1


def test_read_from_pointer_0_refuses_what_a_one_byte_pointer_cannot_reach() -> None:
    with pytest.raises(ValueError, match="one byte"):
        read_from_pointer_0(1, 257)


def test_run_as_root_reports_a_timeout_as_a_result(monkeypatch: pytest.MonkeyPatch) -> None:
    def runs_too_long(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(root_scripts.subprocess, "run", runs_too_long)
    result = run_as_root("/usr/local/sbin/obmf_module_unload", timeout_s=0.5)
    assert result.returncode == TIMED_OUT_EXIT_STATUS
    assert "timed out after 0.5 s" in result.stderr


def test_run_as_root_passes_the_script_through_sudo(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    def records(command, **options):
        seen.append((command, options["timeout"]))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(root_scripts.subprocess, "run", records)
    assert run_as_root(sys.executable, timeout_s=3).returncode == 0
    assert seen == [(["sudo", "-n", sys.executable], 3)]


class FakeCapture:
    """A capture whose packet counts the test sets."""

    def __init__(self) -> None:
        self.out_packets: list[int] = []

    def bulk_out(self) -> list[int]:
        return self.out_packets

    def bulk_in(self) -> list[int]:
        return []


def test_wait_until_bus_is_quiet_returns_when_nothing_arrives() -> None:
    assert capture_waits.wait_until_bus_is_quiet(FakeCapture(), quiet_s=0.1, timeout_s=2.0)


def test_wait_until_bus_is_quiet_gives_up_on_a_busy_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    capture = FakeCapture()
    real_bulk_out = capture.bulk_out

    def keeps_growing() -> list[int]:
        capture.out_packets.append(0)
        return real_bulk_out()

    monkeypatch.setattr(capture, "bulk_out", keeps_growing)
    assert not capture_waits.wait_until_bus_is_quiet(capture, quiet_s=0.2, timeout_s=0.3)


def test_wait_for_interrupt_config_requests_waits_for_the_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from utils.driver import InterruptConfigRequest

    polls = iter([[], [InterruptConfigRequest(3, NO_RESPONSE)]])
    answered = [InterruptConfigRequest(3, 0)]

    def requests(capture, pin):
        return next(polls, answered)

    monkeypatch.setattr(interrupt_requests, "interrupt_config_requests", requests)
    assert wait_for_interrupt_config_requests(object(), 7, 1, timeout_s=2.0) == answered


def test_wait_for_interrupt_config_requests_returns_what_there_is_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(interrupt_requests, "interrupt_config_requests", lambda *_: [])
    assert wait_for_interrupt_config_requests(object(), 7, 1, timeout_s=0.1) == []


class FakePinDriver:
    def __init__(self, fail: bool = False) -> None:
        self.pulses: list[int] = []
        self.fail = fail

    def pulse(self, pin: int) -> None:
        if self.fail:
            raise OSError("the wire is gone")
        self.pulses.append(pin)


def test_edges_in_background_raises_all_the_edges() -> None:
    driver = FakePinDriver()
    with rising_edges_in_background(driver, 4, 3, spacing_s=0.01):
        pass
    assert driver.pulses == [4, 4, 4]


def test_edges_in_background_stop_when_the_block_raises() -> None:
    driver = FakePinDriver()
    with pytest.raises(RuntimeError):
        with rising_edges_in_background(driver, 4, 1000, spacing_s=0.05):
            raise RuntimeError("the test failed")
    count = len(driver.pulses)
    assert count < 1000  # told to stop, not left to finish


def test_edges_in_background_report_a_failed_pulse() -> None:
    with pytest.raises(pytest.fail.Exception, match="the wire is gone"):
        with rising_edges_in_background(FakePinDriver(fail=True), 4, 2, spacing_s=0.01):
            pass
