# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""EEPROM preparation for mixed-channel and rate tests, without a Linux adapter."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from driver import eeprom
from driver.eeprom import EepromClients
from utils.device_config import SIMULATORS_DIR, load_device_config
from utils.device_i2c import I2cDevice
from utils.linux import clients
from utils.linux.clients import ClientResult, Clients
from utils.obmf.i2c_memory import pattern_of
from utils.usb.usb import UsbLocation


@pytest.fixture
def loops() -> EepromClients:
    device = load_device_config(SIMULATORS_DIR / "simulator_usb_hub.yaml")
    return EepromClients(UsbLocation(1, (2,), "1-2:1.0"), device)


@pytest.mark.parametrize("kind", [None, "fru", "register"])
def test_no_pointer_or_data_writes_to_an_unapproved_target(kind, monkeypatch) -> None:
    memory = I2cDevice(0x50, type=kind) if kind else None
    channel = SimpleNamespace(i2c=SimpleNamespace(device=lambda address: memory))
    config = SimpleNamespace(channels=[channel])
    location = UsbLocation(1, (2,), "1-2:1.0")
    adapter = Mock()
    monkeypatch.setattr(clients, "find_i2c_adapter", adapter)
    with pytest.raises(pytest.fail.Exception, match="scratch EEPROM"):
        EepromClients(location, config)
    plain = Clients(location, config)
    with pytest.raises(pytest.fail.Exception, match="scratch EEPROM"):
        plain.memory_pattern_written(b"test")
    with pytest.raises(pytest.fail.Exception, match="scratch EEPROM"):
        plain.write_memory(0, b"test")
    with pytest.raises(pytest.fail.Exception, match="scratch EEPROM"):
        plain.read_memory(0, 1)
    adapter.assert_not_called()


def test_pattern_must_fit_before_the_first_write(loops, monkeypatch) -> None:
    adapter = Mock()
    monkeypatch.setattr(clients, "find_i2c_adapter", adapter)
    with pytest.raises(pytest.fail.Exception, match="do not fit"):
        loops.memory_pattern_written(bytes(loops.memory.size + 1))
    monkeypatch.setattr(
        clients, "scratch_eeprom", lambda device: replace(loops.memory, page_size=4)
    )
    with pytest.raises(pytest.fail.Exception, match="cross EEPROM pages"):
        loops.memory_pattern_written(bytes(16))
    adapter.assert_not_called()


def test_nvmem_is_released_before_i2ctransfer_polls_and_reads(
    loops: EepromClients, monkeypatch: pytest.MonkeyPatch
) -> None:
    io = Mock()
    pattern = bytes(range(16))
    io.write.return_value = len(pattern)
    adapter = Mock()
    monkeypatch.setattr(clients, "find_i2c_adapter", lambda *_: adapter)
    monkeypatch.setattr(eeprom, "find_i2c_adapter", lambda *_: adapter)
    monkeypatch.setattr(clients, "bind_at24", io.bind)
    monkeypatch.setattr(clients, "nvmem_write", io.write)
    monkeypatch.setattr(clients, "unbind_at24", io.unbind)
    monkeypatch.setattr(eeprom, "wait_for_write_cycle", io.poll)
    monkeypatch.setattr(clients, "i2ctransfer", io.transfer)

    loops.write_nvmem_pattern(pattern)
    assert io.mock_calls == [
        call.bind(adapter, 0x50),
        call.write(io.bind.return_value, 0, pattern),
        call.unbind(adapter, 0x50),
        call.poll(adapter, 0x50),
    ]
    read = Mock(return_value=ClientResult(True, pattern, 0, 0))
    monkeypatch.setattr(Clients, "read_memory", read)
    assert loops._loop("i2c", 1, "", 0)().succeeded
    read.assert_called_once_with(0, len(pattern))


def test_nvmem_failure_stops_before_the_loops(
    loops: EepromClients, monkeypatch: pytest.MonkeyPatch
) -> None:
    failure = ClientResult(False, b"", 0, 0, "at24 refused the write")
    monkeypatch.setattr(loops, "write_memory", Mock(return_value=failure))
    with pytest.raises(pytest.fail.Exception, match="at24 refused"):
        loops.write_nvmem_pattern(b"abc")


@pytest.mark.parametrize("length", [1, 252, 513])
def test_rate_reads_use_the_channel_limit_even_across_eeprom_wrap(
    loops: EepromClients, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    seed = Mock()
    monkeypatch.setattr(loops, "memory_pattern_written", seed)
    loops.prepare_rate_reads(length)
    seed.assert_called_once_with(pattern_of(min(length, 256)))
    read = Mock(return_value=ClientResult(True, pattern_of(length), 0, 0))
    monkeypatch.setattr(Clients, "read_memory", read)
    # One iteration on the I2C worker, then its deadline expires.
    clock = Mock()
    clock.monotonic.side_effect = lambda: 2 if read.called else 0
    monkeypatch.setattr(clients, "time", clock)
    measured = loops._run_for(1, ("i2c",))
    read.assert_called_once_with(0, length)
    assert measured.problems == []
    assert measured.rates["i2c"].bytes_per_second == length


def test_same_length_wrong_data_is_a_failed_operation(
    loops: EepromClients, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loops, "memory_pattern_written", Mock())
    loops.prepare_rate_reads(16)
    wrong_data = ClientResult(True, bytes(16), 0, 0)
    monkeypatch.setattr(Clients, "read_memory", Mock(return_value=wrong_data))
    assert not loops.read_memory(0, 16).succeeded
