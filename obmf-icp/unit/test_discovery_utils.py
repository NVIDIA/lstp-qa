# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The utilities that change the Device (``utils/obmf/discovery.py``) and the reserved-bit checker
(``utils/obmf/reserved.py``), run against the simulator.

The DISC tests use these utilities, and a test passes whatever its utilities do when they do
nothing. These tests show that each utility does what its name says, and that the reserved-bit
checker finds a bit that is set.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from simulator.bench import SimulatorBench
from simulator.device import Device
from utils.obmf.channel0 import (
    ERRATA1_HEADER,
    MANUF_CONFIG_LOCKED,
    OBMF_VER,
    RESERVED_BYTE,
    RUNTIME_CONFIG_SUPPORTED,
    largest_requests,
    read_channel_list,
)
from utils.obmf.discovery import (
    DEVICE_NAME_SIZE,
    apply_channel0_configuration,
    lock_manufacturing_configuration,
    pad_device_name,
    power_cycle,
    read_config_control,
    read_config_status,
    read_device_name,
    send_request_amid_traffic,
    text_of,
    write_device_name,
)
from utils.obmf.errors import ObmfError
from utils.obmf.messages import Status, short_read
from utils.obmf.reserved import reserved_register_bits_set
from utils.usb.usb import WireInterface

NEW_NAME = b"UNIT-TEST-NAME"


@pytest.fixture
def simulator() -> SimulatorBench:
    return SimulatorBench()


@pytest.fixture
def link(simulator: SimulatorBench) -> Iterator[WireInterface]:
    with simulator.open() as wire_interface:
        yield wire_interface


def rename(link: WireInterface, name: bytes) -> None:
    write_device_name(link, pad_device_name(name))
    apply_channel0_configuration(link)


def test_a_written_name_takes_effect_only_at_the_apply(link: WireInterface) -> None:
    original = read_device_name(link)

    write_device_name(link, pad_device_name(NEW_NAME))
    before_apply = read_device_name(link)
    apply_channel0_configuration(link)
    after_apply = read_device_name(link)

    assert before_apply == original
    assert text_of(after_apply) == NEW_NAME.decode()


def test_a_name_of_the_wrong_length_is_refused_before_it_is_sent(link: WireInterface) -> None:
    with pytest.raises(ValueError, match=str(DEVICE_NAME_SIZE)):
        write_device_name(link, b"short")


def test_the_apply_sets_runtime_config_disable_as_it_is_told(link: WireInterface) -> None:
    # RUNTIME_CONFIG_DISABLE reads 0, so only the status shows whether it is set
    apply_channel0_configuration(link, runtime_config_disable=True)
    disabled_after_apply = not read_config_status(link) & RUNTIME_CONFIG_SUPPORTED

    apply_channel0_configuration(link)
    disabled_after_plain_apply = not read_config_status(link) & RUNTIME_CONFIG_SUPPORTED

    assert disabled_after_apply
    assert not disabled_after_plain_apply  # a write with the bit at 0 turns the disable off
    assert read_config_control(link) == 0  # the apply bit self-cleared, the disable reads 0


def test_a_power_cycle_drops_an_applied_name(
    simulator: SimulatorBench, link: WireInterface
) -> None:
    original = read_device_name(link)
    rename(link, NEW_NAME)

    power_cycle(link, simulator.power_switch())

    assert read_device_name(link) == original


def test_a_power_cycle_leaves_the_device_answering(
    simulator: SimulatorBench, link: WireInterface
) -> None:
    power_cycle(link, simulator.power_switch())

    answer = send_request_amid_traffic(link, short_read(OBMF_VER, 2), [])

    assert (answer.status, answer.data) == (Status.SUCCESS, b"\x00\x01")


@pytest.mark.parametrize("runtime_config_disable", [False, True])
def test_the_lock_commits_every_channel_and_survives_a_power_cycle(
    simulator: SimulatorBench, link: WireInterface, runtime_config_disable: bool
) -> None:
    lock_manufacturing_configuration(link, runtime_config_disable=runtime_config_disable)
    assert read_config_status(link) & MANUF_CONFIG_LOCKED
    runtime_supported = bool(read_config_status(link) & RUNTIME_CONFIG_SUPPORTED)
    assert runtime_supported is not runtime_config_disable

    power_cycle(link, simulator.power_switch())

    assert read_config_status(link) & MANUF_CONFIG_LOCKED


def test_a_locked_device_ignores_a_name_when_runtime_config_is_disabled(
    link: WireInterface,
) -> None:
    lock_manufacturing_configuration(link, runtime_config_disable=True)
    committed = read_device_name(link)

    rename(link, NEW_NAME)

    assert read_device_name(link) == committed


def test_a_locked_device_takes_a_name_when_runtime_config_is_not_disabled(
    simulator: SimulatorBench, link: WireInterface
) -> None:
    lock_manufacturing_configuration(link, runtime_config_disable=False)
    committed = read_device_name(link)

    rename(link, NEW_NAME)
    assert text_of(read_device_name(link)) == NEW_NAME.decode()
    power_cycle(link, simulator.power_switch())

    assert read_device_name(link) == committed


def test_a_device_without_manufacturing_mode_cannot_be_locked(
    simulator: SimulatorBench, link: WireInterface
) -> None:
    simulator.device().manufacturing_mode = False

    with pytest.raises(ObmfError, match="MANUF_CONFIG_LOCKED"):
        lock_manufacturing_configuration(link, runtime_config_disable=False)


def test_the_answer_on_channel_0_is_found_among_the_busy_channels_responses(
    link: WireInterface,
) -> None:
    busy = largest_requests(link)
    assert busy, "the simulated hub has a GPIO channel with inputs"

    answer = send_request_amid_traffic(link, short_read(OBMF_VER, 2), busy)

    assert (answer.channel, answer.status, answer.data) == (0, Status.SUCCESS, b"\x00\x01")
    assert read_channel_list(link), "nothing is left on Bulk IN to confuse the next request"


def test_no_reserved_bit_is_set_in_the_simulated_hub(link: WireInterface) -> None:
    assert reserved_register_bits_set(link) == []


@pytest.mark.parametrize(
    ("method", "value", "named"),
    [("_config_status", 1 << 9, "CONFIG_STATUS"), ("_config_control", 1 << 5, "CONFIG_CONTROL")],
)  # CONFIG_STATUS 15:7 and CONFIG_CONTROL 15:5 are reserved in Errata 1
def test_a_reserved_bit_that_reads_one_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    simulator: SimulatorBench,
    link: WireInterface,
    method: str,
    value: int,
    named: str,
) -> None:
    original = getattr(Device, method)
    monkeypatch.setattr(Device, method, lambda self: original(self) | value)

    problems = reserved_register_bits_set(link)

    assert len(problems) == 1
    assert named in problems[0]


def test_a_reserved_byte_that_reads_one_is_reported(
    monkeypatch: pytest.MonkeyPatch, simulator: SimulatorBench, link: WireInterface
) -> None:
    original = Device.render_space

    def with_reserved_byte(self: Device) -> bytearray:
        space = original(self)
        space[RESERVED_BYTE] = 1  # between the name and CONFIG_STATUS
        return space

    monkeypatch.setattr(Device, "render_space", with_reserved_byte)

    problems = reserved_register_bits_set(link)

    assert len(problems) == 1
    assert "reserved byte 0x27" in problems[0]


def test_a_reserved_header_byte_that_reads_one_is_reported(
    monkeypatch: pytest.MonkeyPatch, simulator: SimulatorBench, link: WireInterface
) -> None:
    first_channel = read_channel_list(link)[0]
    original = Device.render_space

    def with_reserved_header_byte(self: Device) -> bytearray:
        space = original(self)
        space[first_channel.base + ERRATA1_HEADER.reserved] = 1  # the 2 bytes before CONFIG_SIZE
        return space

    monkeypatch.setattr(Device, "render_space", with_reserved_header_byte)

    problems = reserved_register_bits_set(link)

    assert len(problems) == 1
    assert "header reserved bytes" in problems[0]


def test_the_reserved_byte_ahead_of_channel_status_is_checked_too(
    monkeypatch: pytest.MonkeyPatch, simulator: SimulatorBench, link: WireInterface
) -> None:
    first_channel = read_channel_list(link)[0]
    original = Device.render_space

    def with_reserved_header_byte(self: Device) -> bytearray:
        space = original(self)
        space[first_channel.base + ERRATA1_HEADER.reserved_before_status] = 1  # Errata 1: 0x13
        return space

    monkeypatch.setattr(Device, "render_space", with_reserved_header_byte)

    problems = reserved_register_bits_set(link)

    assert len(problems) == 1
    assert "0x13" in problems[0]
