# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which observed driver outcomes are allowed to fail as known issues."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from driver.cfg import test_host_configuration as cfg
from driver.i2c import test_driver_i2c_tools as smbus
from driver.reliability import test_host_recovery as recovery
from driver.serial import settings
from driver.serial import test_driver_serial_settings as serial
from driver.usb import test_error_recovery as stalls
from driver.usb import test_packet_size as usb
from utils.checks import Checks, KnownIssue
from utils.i2c.tools import TIMED_OUT, ToolResult
from utils.linux.clients import ClientResult
from utils.obmf.configuration import serial_configuration
from utils.obmf.serial_settings import SerialSetting, line_control
from utils.uart.tty import tty_settings_of
from utils.usb.usb import UsbLocation

LOCATION = UsbLocation(1, (2,), "1-2:1.0")
READ_FAILED = ToolResult("", 2, 0.01)


@pytest.mark.parametrize("count, known", [(0, True), (1, False)])
def test_no_gpio_write_is_known_but_a_partial_sequence_is_not(monkeypatch, count, known):
    writes = [Mock()] * count
    monkeypatch.setattr(cfg, "ensure_channel_enabled", Mock())
    monkeypatch.setattr(cfg, "discovery_layout", Mock())
    monkeypatch.setattr(cfg, "change_one_gpio_line", Mock())
    monkeypatch.setattr(cfg, "configuration_data_writes", Mock(return_value=writes))
    monkeypatch.setattr(cfg, "channel0_writes", Mock(return_value=writes))
    checks = Checks()
    cfg.test_host_restarts_an_interrupted_configuration_sequence(
        LOCATION, Mock(), nullcontext(), Mock(), checks
    )
    with pytest.raises(KnownIssue if known else pytest.fail.Exception):
        checks.assert_all()


@pytest.mark.parametrize("both_cleared", [True, False])
def test_no_second_reset_is_known_only_when_both_halts_cleared(monkeypatch, both_cleared):
    clear = [stalls.CLEAR_ENDPOINT_HALT + b"\x81\x00\x00\x00"]
    capture = Mock()
    capture.control_requests.side_effect = [clear if both_cleared else [], clear]
    log = Mock()
    log.since.return_value = []
    monkeypatch.setattr(stalls, "KernelLog", lambda: log)
    monkeypatch.setattr(stalls, "skip_without_i2c_adapter", Mock())
    monkeypatch.setattr(stalls, "ensure_driver_bound", Mock())
    monkeypatch.setattr(stalls, "read_through_the_driver", Mock())
    checks = Checks()
    stalls.test_host_escalates_usb_error_recovery(LOCATION, nullcontext(capture), Mock(), checks)
    with pytest.raises(KnownIssue if both_cleared else pytest.fail.Exception):
        checks.assert_all()


@pytest.mark.parametrize(
    "second, logged, count, known",
    [
        (READ_FAILED, True, 1, True),
        (READ_FAILED, False, 1, False),
        (READ_FAILED, True, 0, False),
        (READ_FAILED, True, 2, False),
        (ToolResult("", TIMED_OUT, 1), True, 1, False),
        (ToolResult("0x42", 2, 0.01), True, 1, False),
    ],
)
def test_held_read_does_not_excuse_other_usb_failures(monkeypatch, second, logged, count, known):
    log = Mock()
    log.since.return_value = ["obmf 1-2:1.0: malformed message"] if logged else []
    monkeypatch.setattr(usb, "KernelLog", lambda: log)
    monkeypatch.setattr(usb, "skip_without_i2c_adapter", Mock())
    monkeypatch.setattr(usb, "channel_number", Mock(return_value=2))
    monkeypatch.setattr(usb, "read_through_the_driver", Mock(side_effect=[READ_FAILED, second]))
    monkeypatch.setattr(usb, "host_requests", Mock(return_value=[Mock(channel=2)] * count))
    checks = Checks()
    usb.test_host_checks_a_bulk_in_length_against_size(LOCATION, Mock(), nullcontext(), checks)
    with pytest.raises(KnownIssue if known else pytest.fail.Exception):
        checks.assert_all()


@pytest.mark.parametrize(
    "gpio_ok, tty_ok, transfer_status, known",
    [
        (True, True, 1, True),
        (False, True, 1, False),
        (True, False, 1, False),
        (True, True, TIMED_OUT, False),
        (True, True, None, False),
    ],
)
def test_only_i2c_can_remain_held_after_a_stall(
    monkeypatch, gpio_ok, tty_ok, transfer_status, known
):
    clients = Mock()
    clients.read_gpio_line.return_value = ClientResult(gpio_ok, b"", 0, 0)
    clients.tty_loopback.return_value = ClientResult(tty_ok, b"", 0, 0)
    clients.read_memory.return_value = ClientResult(False, b"", 0, 0, exit_status=transfer_status)
    monkeypatch.setattr(recovery, "Sysfs", Mock())
    monkeypatch.setattr(recovery, "channel_number", Mock(return_value=2))
    monkeypatch.setattr(recovery, "read_through_the_driver", Mock(return_value=READ_FAILED))
    unanswered = SimpleNamespace(read_length=1, status=None)
    monkeypatch.setattr(recovery, "i2c_transactions", Mock(return_value=[unanswered]))
    checks = Checks()
    recovery.test_host_recovers_without_a_rebind(LOCATION, clients, nullcontext(), Mock(), checks)
    with pytest.raises(KnownIssue if known else pytest.fail.Exception):
        checks.assert_all()


@pytest.mark.parametrize("supported", [True, False])
def test_block_read_failure_needs_a_missing_capability(monkeypatch, supported):
    monkeypatch.setattr(smbus, "supports_block_read", lambda adapter: supported)
    monkeypatch.setattr(smbus, "i2cget", Mock(return_value=ToolResult("", 1, 0.01)))
    checks = Checks()
    smbus.test_smbus_block_read_through_i2cget(1, Mock(), checks)
    with pytest.raises(pytest.fail.Exception if supported else KnownIssue):
        checks.assert_all()


@pytest.mark.parametrize(
    "diagnostic, known",
    [
        ("unable to perform all requested operations", True),
        ("Invalid argument", True),
        ("invalid speed", False),
        ("Permission denied", False),
        ("No such device", False),
    ],
)
def test_only_a_refused_rate_with_unchanged_settings_is_known(monkeypatch, diagnostic, known):
    tty = "/dev/ttyOBMF0"
    message = (
        f"stty -F {tty} 921600 cs8 -cstopb -parenb -crtscts -ixon -ixoff "
        f"exited 1: stty: {tty}: {diagnostic}"
    )
    monkeypatch.setattr(settings, "stty_set", Mock(side_effect=pytest.fail.Exception(message)))
    monkeypatch.setattr(settings, "stty_settings", lambda tty: SimpleNamespace(baud=115200))
    with pytest.raises(KnownIssue if known else pytest.fail.Exception):
        settings.set_rate(tty, 921600)


@pytest.mark.parametrize(
    "parity, flow, accepted, readback, writes, outcome",
    [
        ("none", "none", True, "base", [], None),
        ("odd", "none", False, "base", [], KnownIssue),
        ("none", "xon_xoff", True, "requested", [], KnownIssue),
        ("none", "rts_cts", False, "base", [], KnownIssue),
        ("odd", "none", False, "other", [], pytest.fail.Exception),
        ("odd", "none", False, "base", [b"bad"], pytest.fail.Exception),
        ("odd", "none", True, "requested", [], pytest.fail.Exception),
    ],
)
def test_fixed_serial_settings_require_matching_wire_and_tty_evidence(
    monkeypatch, parity, flow, accepted, readback, writes, outcome
):
    base = tty_settings_of(serial_configuration(115200))
    data = serial_configuration(115200, line_control=line_control(parity, flow))
    shown = {
        "base": base,
        "requested": tty_settings_of(data),
        "other": tty_settings_of(serial_configuration(9600)),
    }[readback]
    for setup in ("ensure_channel_enabled", "discovery_layout", "find_tty", "prepare_tty"):
        monkeypatch.setattr(serial, setup, Mock())
    monkeypatch.setattr(serial, "settings_to_walk", lambda uart: [SerialSetting("test", data)])
    monkeypatch.setattr(serial, "try_setting", Mock(return_value=accepted))
    monkeypatch.setattr(serial, "stty_settings", Mock(side_effect=[base, shown]))
    captured = [SimpleNamespace(data=value) for value in writes]
    monkeypatch.setattr(serial, "configuration_data_writes", Mock(return_value=captured))
    checks = Checks()
    serial.test_line_settings_through_stty(LOCATION, Mock(), nullcontext(), checks)
    with pytest.raises(outcome) if outcome else nullcontext():
        checks.assert_all()
