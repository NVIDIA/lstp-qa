# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Channel configuration on a Device that acknowledges an apply before completing it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from simulator import channel
from simulator.bench import SimulatorBench
from utils.device_config import SIMULATORS_DIR
from utils.obmf import channel0
from utils.obmf.channel0 import (
    STATUS_CONFIGURATION_VALID,
    STATUS_ERROR,
    ERRATA1_HEADER,
    read_register,
    wait_for_configuration_valid,
    write_register,
)
from utils.obmf.configuration import CONTROL_RESET, request_persist_on_apply
from utils.obmf.registers import apply_configuration, read_channel_status
from utils.obmf.serial import SerialChannel, find_serial_channel, rejected_configuration
from utils.usb.usb import WireInterface


@pytest.fixture
def link() -> Iterator[WireInterface]:
    with SimulatorBench(SIMULATORS_DIR / "simulator_slow_apply.yaml").open() as wire_interface:
        yield wire_interface


def test_validation_uses_the_configuration_at_apply_time(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface
) -> None:
    now = 0.0
    monkeypatch.setattr(channel, "monotonic", lambda: now)
    serial = find_serial_channel(link)
    speed = serial.base + ERRATA1_HEADER.configuration_data
    original = read_register(link, speed, 4)
    write_register(link, speed, bytes(4))  # 0 baud is invalid
    apply_configuration(link, serial)
    write_register(link, speed, original)  # buffered for the next apply

    now = 0.029
    assert read_channel_status(link, serial).configuration_valid
    now = 0.030
    assert not read_channel_status(link, serial).configuration_valid

    apply_configuration(link, serial)
    assert not read_channel_status(link, serial).configuration_valid
    now = 0.060
    assert read_channel_status(link, serial).configuration_valid


@pytest.mark.parametrize("reset", ["channel", "device"])
def test_reset_cancels_pending_validation(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface, reset: str
) -> None:
    now = 0.0
    monkeypatch.setattr(channel, "monotonic", lambda: now)
    serial = find_serial_channel(link)
    write_register(link, serial.base + ERRATA1_HEADER.configuration_data, bytes(4))
    apply_configuration(link, serial)
    if reset == "channel":
        write_register(link, serial.base + ERRATA1_HEADER.control, bytes([CONTROL_RESET]))
    else:
        link.reset_port()

    now = 1.0
    assert read_channel_status(link, serial).configuration_valid


@pytest.mark.parametrize("reset_at, persisted", [(0.029, False), (0.030, True)])
def test_persistence_at_reset_without_an_intervening_status_read(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface, reset_at: float, persisted: bool
) -> None:
    now = 0.0
    monkeypatch.setattr(channel, "monotonic", lambda: now)
    serial = find_serial_channel(link)
    speed = serial.base + ERRATA1_HEADER.configuration_data
    original = read_register(link, speed, 4)
    new_speed = (19200).to_bytes(4, "little")
    request_persist_on_apply(link)
    write_register(link, speed, new_speed)
    apply_configuration(link, serial)

    now = reset_at
    link.reset_port()
    assert read_register(link, speed, 4) == (new_speed if persisted else original)


def test_the_rejection_shows_inside_the_block_of_a_slow_device(link: WireInterface) -> None:
    serial = find_serial_channel(link)

    with rejected_configuration(link, serial):
        status = read_channel_status(link, serial)

    assert not status.configuration_valid


def test_the_channel_is_as_it_was_after_the_block_of_a_slow_device(link: WireInterface) -> None:
    serial = find_serial_channel(link)

    with rejected_configuration(link, serial):
        pass
    status = read_register(link, serial.base + ERRATA1_HEADER.status, 1)[0]

    assert status & STATUS_CONFIGURATION_VALID
    assert not status & STATUS_ERROR


def test_a_wait_for_a_value_that_never_shows_ends_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch, link: WireInterface
) -> None:
    monkeypatch.setattr(channel0, "DEFAULT_CONFIGURATION_WAIT_S", 0.05)
    serial = find_serial_channel(link)  # its configuration is valid, and stays so

    shown = wait_for_configuration_valid(link, serial, valid=False)

    assert shown is False


def test_a_wait_returns_at_once_for_a_value_that_shows(link: WireInterface) -> None:
    serial: SerialChannel = find_serial_channel(link)

    assert wait_for_configuration_valid(link, serial, valid=True) is True
