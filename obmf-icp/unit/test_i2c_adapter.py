# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``utils/i2c/adapter.py``: binding the at24 EEPROM driver and changing the I2C configuration.

A temporary directory stands in for ``/sys/bus/i2c/devices``, and ``wire_link`` is replaced by a
recording stand-in, so neither a Device nor root is needed.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from utils.i2c import adapter
from utils.i2c.adapter import bind_at24, i2c_configuration_changed
from utils.usb.usb import UsbLocation

LOCATION = UsbLocation(bus=1, ports=(2,), sysfs_name="1-2:1.2")
ADAPTER = 3
EEPROM_ADDRESS = 0x50


@pytest.fixture
def devices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / f"i2c-{ADAPTER}").mkdir()
    monkeypatch.setattr(adapter, "_load_at24", lambda: None)
    monkeypatch.setattr(adapter, "AT24_WAIT_S", 0.05)
    return tmp_path


def test_a_bind_that_times_out_deletes_the_client_and_fails_the_test(
    devices: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[tuple[str, str]] = []

    def record(path: Path, text: str) -> None:
        written.append((path.name, text))

    monkeypatch.setattr(adapter, "write_privileged", record)

    with pytest.raises(pytest.fail.Exception, match="did not bind"):
        bind_at24(ADAPTER, EEPROM_ADDRESS, devices)

    assert written == [("new_device", "24c02 0x50"), ("delete_device", "0x50")]


def test_a_failing_delete_does_not_hide_the_failed_bind(
    devices: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write(path: Path, text: str) -> None:
        if path.name == "delete_device":
            raise PermissionError("sudo refuses")

    monkeypatch.setattr(adapter, "write_privileged", write)

    with pytest.raises(pytest.fail.Exception, match="did not bind"):
        bind_at24(ADAPTER, EEPROM_ADDRESS, devices)


def test_a_missing_modprobe_is_not_an_error_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_modprobe(*arguments: object, **keywords: object) -> None:
        raise FileNotFoundError("modprobe")

    monkeypatch.setattr(adapter.subprocess, "run", no_modprobe)

    # Raises nothing: the wait for the nvmem file in bind_at24 reports a missing driver.
    adapter._load_at24(tmp_path / "no-module")


def test_a_modprobe_that_hangs_is_not_waited_for_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hangs(command: list[str], **keywords: object) -> None:
        assert keywords["timeout"] == adapter.MODPROBE_TIMEOUT_S
        raise subprocess.TimeoutExpired(command, keywords["timeout"])

    monkeypatch.setattr(adapter.subprocess, "run", hangs)

    adapter._load_at24(tmp_path / "no-module")


def test_modprobe_is_not_run_when_the_module_is_already_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(adapter.subprocess, "run", run)

    adapter._load_at24(tmp_path)  # a directory that exists, as /sys/module/at24 does
    run.assert_not_called()


# ------------------------------------------------------------ the configuration of the channel


REFUSED_TIMEOUT_MS = 999  # a value the fake Device does not accept


class FakeDevice:
    """Records what is written to the I2C configuration, and refuses ``REFUSED_TIMEOUT_MS``."""

    def __init__(self) -> None:
        self.configured: list[dict] = []

    def configure(self, **fields: int) -> None:
        if fields.get("scl_timeout_ms") == REFUSED_TIMEOUT_MS:
            raise RuntimeError("the Device refused the value")
        self.configured.append(fields)


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch) -> FakeDevice:
    fake = FakeDevice()
    shipped = SimpleNamespace(scl_timeout_ms=25, sda_timeout_ms=26, arbitration_retries=3)

    @contextmanager
    def wire_link(location: UsbLocation) -> Iterator[object]:
        yield object()

    monkeypatch.setattr(adapter, "wire_link", wire_link)
    monkeypatch.setattr(adapter, "find_i2c_controller_channel", lambda link: "i2c")
    monkeypatch.setattr(adapter, "read_i2c_configuration", lambda link, channel: shipped)
    monkeypatch.setattr(adapter, "configure_i2c", lambda link, channel, **f: fake.configure(**f))
    return fake


SHIPPED_WRITE = {"scl_timeout_ms": 25, "sda_timeout_ms": 26, "arbitration_retries": 3}


def test_the_shipped_configuration_is_written_back_after_the_block(device: FakeDevice) -> None:
    with i2c_configuration_changed(LOCATION, scl_timeout_ms=1):
        pass

    assert device.configured == [{"scl_timeout_ms": 1}, SHIPPED_WRITE]


def test_the_shipped_configuration_is_written_back_when_the_block_fails(device: FakeDevice) -> None:
    with pytest.raises(AssertionError, match="the check failed"):
        with i2c_configuration_changed(LOCATION, scl_timeout_ms=1):
            raise AssertionError("the check failed")

    assert device.configured[-1] == SHIPPED_WRITE


def test_a_change_the_device_rejects_is_still_followed_by_the_restore(device: FakeDevice) -> None:
    with pytest.raises(RuntimeError, match="refused"):
        with i2c_configuration_changed(LOCATION, scl_timeout_ms=REFUSED_TIMEOUT_MS):
            pytest.fail("the block must not run when the change failed")

    assert device.configured == [SHIPPED_WRITE]


def test_nothing_is_restored_when_the_shipped_values_were_never_read(
    device: FakeDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cannot_read(link: object, channel: object) -> None:
        raise RuntimeError("no answer")

    monkeypatch.setattr(adapter, "read_i2c_configuration", cannot_read)

    with pytest.raises(RuntimeError, match="no answer"):
        with i2c_configuration_changed(LOCATION, scl_timeout_ms=1):
            pass

    assert device.configured == []
