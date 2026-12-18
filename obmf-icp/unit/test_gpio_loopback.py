# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""GPIO loopback: the board wires in the device config, the simulator that models them, and the
pin driver and pad monitor that are made of them (``utils/obmf/gpio_loopback.py``).

The simulated hub has four wires (``devices/simulator/simulator_usb_hub.yaml``):

    GPIO 0 -> 1   output A, read back on input 1
    GPIO 2 -> 3   output B, read back on input 3
    GPIO 4 -> 5   drives input C
    GPIO 6 -> 9   drives input D
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
import yaml
from simulator.bench import SimulatorBench
from utils.device_config import gpio_pin_names, gpio_wiring, load_device_config
from utils.obmf.errors import ObmfError, ObmfUnavailable
from utils.obmf.gpio import (
    SET_VALUES,
    GpioChannel,
    InterruptMode,
    find_gpio_channel,
    set_interrupts,
)
from utils.obmf.gpio_commands import (
    GpioStatus,
    entries_of,
    notified_pins,
    notify_requests,
    send_get_values,
    send_set_interrupt_config,
    send_set_values,
)
from utils.obmf.gpio_config import (
    BIAS_PULL_DOWN,
    BIAS_PULL_UP,
    DEFAULT_HI_Z,
    DIRECTION_OUTPUT,
    GPIO_BIAS_PULL_CONFIG,
    GPIO_DEFAULT_OUTPUT,
    GPIO_DIRECTION,
    GPIO_OUTPUT_PERSIST_STATE,
    GpioConfiguration,
)
from utils.obmf.gpio_loopback import LoopbackPadMonitor, LoopbackPinDriver
from utils.obmf.gpio_pins import pin_roles
from utils.obmf.messages import Status, frame, parse_message
from utils.stimulus import PadLevel, PinDriver, pad_state
from utils.usb.capture import LinkCapture
from utils.usb.usb import UsbTimeout, WireInterface
from wire.gpio import conftest as fixtures

DEVICE_FILE = Path(__file__).parent.parent / "devices" / "simulator" / "simulator_usb_hub.yaml"
A, B, C, D, E = 0, 2, 5, 9, 13
READ_BACK_OF_A, READ_BACK_OF_B, DRIVER_OF_C, DRIVER_OF_D = 1, 3, 4, 6


@pytest.fixture
def bench() -> SimulatorBench:
    return SimulatorBench(DEVICE_FILE)  # the default hub: notifications are read from Bulk IN


@pytest.fixture
def link(bench: SimulatorBench) -> Iterator[WireInterface]:
    with bench.open() as wire_interface:
        yield wire_interface


@pytest.fixture
def gpio(link: WireInterface) -> GpioChannel:
    return find_gpio_channel(link)


@pytest.fixture
def wiring():
    return load_device_config(DEVICE_FILE).gpio_wiring


@pytest.fixture
def pin_driver(link: WireInterface, gpio: GpioChannel, wiring) -> LoopbackPinDriver:
    return LoopbackPinDriver(link, gpio, wiring)


@pytest.fixture
def pad_monitor(link: WireInterface, gpio: GpioChannel, wiring) -> LoopbackPadMonitor:
    return LoopbackPadMonitor(link, gpio, wiring)


def level_of(link: WireInterface, gpio: GpioChannel, pin: int) -> int:
    return entries_of(send_get_values(link, gpio, [pin]))[0][1]


@pytest.fixture
def capture(link: WireInterface) -> Iterator[LinkCapture]:
    """Records what the link reads, including a notification that ``send_request`` passed over."""
    with LinkCapture(link) as recording:
        yield recording


def notifications(capture: LinkCapture, link: WireInterface, gpio: GpioChannel) -> list[int]:
    """GPIO_INDEX of every pin the Device has notified so far, in the order it was notified."""
    link.bulk_in_messages(0.05)
    return notified_pins(notify_requests(capture, link, gpio))


# ---------------------------------------------------------------- the device config


def test_the_device_config_names_the_pins_and_the_wires(wiring) -> None:
    assert wiring.test_pins == {"A": A, "B": B, "C": C, "D": D, "E": E}
    assert wiring.reads_back(A) == READ_BACK_OF_A
    assert wiring.driven_by(C) == DRIVER_OF_C
    assert wiring.reads_back(12) is None
    assert wiring.driven_by(E) is None


@pytest.mark.parametrize(
    "keys, problem",
    [
        ({"test_pins": {"A": 0, "B": 1, "C": 2}}, "must name A, B, C and D"),
        ({"test_pins": {"A": 0, "B": 0, "C": 2, "D": 3}}, "names one pin twice"),
        ({"test_pins": {"A": 0, "B": 1, "C": 2, "D": 3, "F": 4}}, "not one of A to E"),
        ({"loopback": [{"output": 0, "input": 1}, {"output": 0, "input": 2}]}, "on two wires"),
        ({"loopback": [{"output": 0, "input": 1}, {"output": 1, "input": 2}]}, "another"),
    ],
)
def test_a_device_config_with_an_impossible_wiring_is_refused(keys: dict, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        gpio_wiring({"name": "HUB_GPIO", **keys})


def test_a_gpio_entry_without_wiring_keys_has_no_wiring() -> None:
    assert gpio_wiring(yaml.safe_load("name: HUB_GPIO")) is None


def test_the_device_config_lists_the_pin_names_of_the_board() -> None:
    names = load_device_config(DEVICE_FILE).gpio_pin_names
    assert names[A] == "GPIO0"
    assert sorted(names) == list(range(14))


@pytest.mark.parametrize(
    "names, problem", [({0: "x" * 33}, "over 32 bytes"), ({0: "SDA", 1: "SDA"}, "the same name")]
)
def test_a_device_config_with_impossible_pin_names_is_refused(names: dict, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        gpio_pin_names({"name": "HUB_GPIO", "pin_names": names})


def test_the_simulator_gives_each_pin_the_name_the_device_config_lists(tmp_path: Path) -> None:
    config = yaml.safe_load(DEVICE_FILE.read_text())
    config["channels"][0]["pin_names"] = {0: "BMC_RST_L", 1: "VBAT_PGOOD"}
    path = tmp_path / "named.yaml"
    path.write_text(yaml.safe_dump(config))
    with SimulatorBench(path).open() as link:
        entries = GpioConfiguration(link, find_gpio_channel(link)).entries()
    names = [entry[2:34].rstrip(b"\0").decode() for entry in entries[:3]]
    assert names == ["BMC_RST_L", "VBAT_PGOOD", "GPIO2"]


# ------------------------------------------------------------------ the simulated wires


def test_an_output_drives_the_input_it_is_wired_to(link: WireInterface, gpio: GpioChannel) -> None:
    for level in (1, 0, 1):
        send_set_values(link, gpio, [(A, level)])
        assert level_of(link, gpio, READ_BACK_OF_A) == level


def test_an_output_without_a_wire_changes_no_input(link: WireInterface, gpio: GpioChannel) -> None:
    wired_inputs = [READ_BACK_OF_A, READ_BACK_OF_B, C, D]
    before = [level_of(link, gpio, pin) for pin in wired_inputs]
    send_set_values(link, gpio, [(12, 1)])
    assert [level_of(link, gpio, pin) for pin in wired_inputs] == before


def test_an_output_that_does_not_drive_leaves_the_input_at_its_bias(
    link: WireInterface, gpio: GpioChannel
) -> None:
    configuration = GpioConfiguration(link, gpio)
    configuration.set(READ_BACK_OF_A, GPIO_BIAS_PULL_CONFIG, BIAS_PULL_UP)
    configuration.set(A, GPIO_DEFAULT_OUTPUT, DEFAULT_HI_Z)
    configuration.apply()
    assert configuration.configuration_valid()
    assert level_of(link, gpio, READ_BACK_OF_A) == 1  # Hi-Z: the pull-up decides
    send_set_values(link, gpio, [(A, 0)])
    assert level_of(link, gpio, READ_BACK_OF_A) == 0  # a driven Low wins over the pull-up


def test_an_edge_on_a_wire_raises_the_interrupt_of_its_input(
    link: WireInterface, gpio: GpioChannel, capture: LinkCapture
) -> None:
    set_interrupts(link, gpio, [READ_BACK_OF_A], InterruptMode.RISING_EDGE)
    send_set_values(link, gpio, [(A, 1)])
    assert notifications(capture, link, gpio) == [READ_BACK_OF_A]


def test_inputs_that_fire_together_share_one_notification(
    link: WireInterface, gpio: GpioChannel
) -> None:
    set_interrupts(link, gpio, [READ_BACK_OF_A, READ_BACK_OF_B], InterruptMode.RISING_EDGE)
    send_set_values(link, gpio, [(A, 1), (B, 1)])
    messages = [parse_message(bulk.data) for bulk in link.bulk_in_messages(0.05) if bulk.data]
    requests = [m for m in messages if m.rq_resp == 0]
    assert [notified_pins([m]) for m in requests] == [[READ_BACK_OF_A, READ_BACK_OF_B]]


def test_a_notification_follows_the_response_to_the_request_that_caused_it(
    link: WireInterface, gpio: GpioChannel
) -> None:
    set_interrupts(link, gpio, [READ_BACK_OF_A], InterruptMode.RISING_EDGE)
    link.send_message(frame(gpio.number, bytes([SET_VALUES]) + (A | 1 << 12).to_bytes(2, "little")))
    first = parse_message(link.read_message(1.0).data)
    second = parse_message(link.read_message(1.0).data)
    assert (first.rq_resp, second.rq_resp) == (1, 0)


def test_an_input_that_cannot_raise_interrupts_refuses_them(
    link: WireInterface, gpio: GpioChannel
) -> None:
    response = send_set_interrupt_config(link, gpio, E, InterruptMode.RISING_EDGE)
    assert response.status == GpioStatus.NO_INTERRUPT_ON_PIN


def test_the_logic_analyser_records_what_a_pad_did(
    bench: SimulatorBench, link: WireInterface, gpio: GpioChannel
) -> None:
    analyser = bench.pad_monitor()
    with analyser.record(A) as record:
        send_set_values(link, gpio, [(A, 1)])
        send_set_values(link, gpio, [(A, 0)])
    assert record.levels == [PadLevel.LOW, PadLevel.HIGH, PadLevel.LOW]


# ------------------------------------------------------------- the equipment of wires


def test_the_pin_driver_drives_an_input_through_its_wire(
    link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver
) -> None:
    for level in (1, 0, 1):
        pin_driver.set_level(C, level)
        assert level_of(link, gpio, C) == level


def test_the_pin_driver_toggles_several_inputs_in_one_request(
    link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver, capture: LinkCapture
) -> None:
    pin_driver.set_level(C, 0)
    pin_driver.set_level(D, 0)
    set_interrupts(link, gpio, [C, D], InterruptMode.RISING_EDGE)
    pin_driver.toggle([C, D])
    assert (level_of(link, gpio, C), level_of(link, gpio, D)) == (1, 1)
    assert notifications(capture, link, gpio) == [C, D]


def test_the_pin_driver_makes_one_rising_and_one_falling_edge(
    link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver, capture: LinkCapture
) -> None:
    set_interrupts(link, gpio, [C], InterruptMode.BOTH_EDGES)
    pin_driver.pulse(C)
    assert level_of(link, gpio, C) == 0
    assert notifications(capture, link, gpio) == [
        C
    ]  # the first is not answered, so the second waits


def test_a_released_input_floats_to_its_bias_and_is_driven_again_afterwards(
    link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver
) -> None:
    configuration = GpioConfiguration(link, gpio)
    configuration.set(C, GPIO_BIAS_PULL_CONFIG, BIAS_PULL_UP)
    configuration.apply()
    pin_driver.set_level(C, 0)
    pin_driver.release(C)
    assert level_of(link, gpio, C) == 1
    pin_driver.set_level(C, 0)
    assert level_of(link, gpio, C) == 0


def test_the_pin_driver_skips_an_input_that_has_no_wire(
    gpio: GpioChannel, link: WireInterface, pin_driver: LoopbackPinDriver
) -> None:
    with pytest.raises(ObmfUnavailable, match="no loopback wire that drives GPIO 13"):
        pin_driver.set_level(E, 1)


def test_wire_fixture_restores_directions_then_live_levels_on_failure(
    bench: SimulatorBench, link: WireInterface, gpio: GpioChannel
) -> None:
    send_set_values(link, gpio, [(DRIVER_OF_C, 1), (DRIVER_OF_D, 1)])
    fixture = fixtures.pin_driver.__wrapped__(bench, load_device_config(DEVICE_FILE), link, gpio)
    driver = next(fixture)
    driver.toggle([C, D])
    driver.release(C)
    set_interrupts(link, gpio, [C, D], InterruptMode.RISING_EDGE)

    with pytest.raises(RuntimeError, match="test stopped"):
        fixture.throw(RuntimeError("test stopped"))

    assert GpioConfiguration(link, gpio).get(DRIVER_OF_C, GPIO_DIRECTION) == DIRECTION_OUTPUT
    assert [level_of(link, gpio, pin) for pin in (C, D)] == [1, 1]
    assert not link.passed_over  # no edge generated by cleanup
    assert link.bulk_in_messages(0.01) == []


def test_teardown_does_not_drive_the_level_of_a_floating_pad(
    bench: SimulatorBench, link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver
) -> None:
    configuration = GpioConfiguration(link, gpio)
    configuration.set(DRIVER_OF_C, GPIO_DEFAULT_OUTPUT, DEFAULT_HI_Z)
    configuration.set(C, GPIO_BIAS_PULL_CONFIG, BIAS_PULL_UP)
    configuration.apply()
    pin_driver.set_level(C, 0)
    pin_driver.close()
    assert bench.pad_monitor().level(DRIVER_OF_C) == PadLevel.UNDRIVEN
    assert level_of(link, gpio, C) == 1


def test_ambiguous_persistent_wire_prevents_the_whole_toggle(
    bench: SimulatorBench, link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver
) -> None:
    configuration = GpioConfiguration(link, gpio)
    configuration.set(DRIVER_OF_D, GPIO_DEFAULT_OUTPUT, DEFAULT_HI_Z)
    configuration.set(DRIVER_OF_D, GPIO_OUTPUT_PERSIST_STATE, 1)
    configuration.apply()
    with pytest.raises(ObmfUnavailable, match="cannot safely restore"):
        pin_driver.toggle([C, D])
    send_set_values(link, gpio, [(DRIVER_OF_C, 1)])
    pin_driver.close()
    assert level_of(link, gpio, C) == 1  # no stimulus to undo on the first wire
    assert bench.pad_monitor().level(DRIVER_OF_D) == PadLevel.UNDRIVEN


def test_lab_fixture_releases_only_touched_inputs_even_on_partial_failure(
    link: WireInterface, gpio: GpioChannel
) -> None:
    lab = Mock(spec=PinDriver)
    bench = Mock()
    bench.pin_driver.return_value = lab
    fixture = fixtures.pin_driver.__wrapped__(bench, SimpleNamespace(gpio_wiring=None), link, gpio)
    driver = next(fixture)
    driver.set_level(C, 1)
    driver.release(C)
    driver.pulse(D)
    lab.toggle.side_effect = OSError("toggle failed")
    with pytest.raises(OSError, match="toggle failed"):
        driver.toggle([READ_BACK_OF_A, READ_BACK_OF_B])

    lab.release.side_effect = [OSError("release failed"), None, None]
    with pytest.raises(OSError, match="release failed"):
        fixture.close()
    assert lab.release.call_args_list == [
        call(C),
        call(D),
        call(READ_BACK_OF_B),
        call(READ_BACK_OF_A),
    ]


def test_the_pad_monitor_reads_an_output_through_its_wire(
    link: WireInterface, gpio: GpioChannel, pad_monitor: LoopbackPadMonitor
) -> None:
    send_set_values(link, gpio, [(A, 1)])
    assert pad_monitor.level(A) == PadLevel.HIGH
    send_set_values(link, gpio, [(A, 0)])
    assert pad_monitor.level(A) == PadLevel.LOW


def test_the_pad_monitor_reads_an_input_directly(
    link: WireInterface, gpio: GpioChannel, pad_monitor: LoopbackPadMonitor, pin_driver
) -> None:
    pin_driver.set_level(C, 1)
    assert pad_monitor.level(C) == PadLevel.HIGH


def test_the_pad_monitor_skips_an_output_that_has_no_wire(pad_monitor: LoopbackPadMonitor) -> None:
    output_without_wire = 8
    with pytest.raises(ObmfUnavailable, match="no loopback wire that reads back GPIO 8"):
        pad_monitor.level(output_without_wire)


def read_pad_pulled(
    link: WireInterface,
    gpio: GpioChannel,
    pad_monitor: LoopbackPadMonitor,
    bias: int,
    default_output: int,
) -> PadLevel:
    """Give A the default output, pull its wired input, apply, and read the pad of A."""
    configuration = GpioConfiguration(link, gpio)
    configuration.set(A, GPIO_DEFAULT_OUTPUT, default_output)
    pad_monitor.prepare_to_sense(configuration, [A], bias)
    configuration.apply()
    return pad_monitor.level(A)


@pytest.mark.parametrize(
    ("default_output", "expected"),
    [(0, PadLevel.LOW), (1, PadLevel.HIGH), (DEFAULT_HI_Z, PadLevel.UNDRIVEN)],
)
def test_a_pad_read_pulled_up_and_pulled_down_tells_a_driven_pad_from_an_undriven_one(
    link: WireInterface,
    gpio: GpioChannel,
    pad_monitor: LoopbackPadMonitor,
    default_output: int,
    expected: PadLevel,
) -> None:
    pulled_up = read_pad_pulled(link, gpio, pad_monitor, BIAS_PULL_UP, default_output)
    pulled_down = read_pad_pulled(link, gpio, pad_monitor, BIAS_PULL_DOWN, default_output)
    assert pad_state([pulled_up, pulled_down]) == expected


def test_a_pad_that_reads_high_pulled_down_and_low_pulled_up_is_not_a_pad() -> None:
    with pytest.raises(ValueError, match="cannot read"):
        pad_state([PadLevel.LOW, PadLevel.HIGH])


def test_a_read_skips_when_the_wired_input_is_pulled_up_and_the_test_did_not_choose_that(
    link: WireInterface, gpio: GpioChannel, pad_monitor: LoopbackPadMonitor
) -> None:
    configuration = GpioConfiguration(link, gpio)
    configuration.set(READ_BACK_OF_A, GPIO_BIAS_PULL_CONFIG, BIAS_PULL_UP)
    configuration.apply()
    with pytest.raises(ObmfUnavailable, match="pulled up"):
        pad_monitor.level(A)


def test_the_pad_monitor_cannot_record(pad_monitor: LoopbackPadMonitor) -> None:
    with pytest.raises(NotImplementedError, match="logic analyser"):
        pad_monitor.record(A)


def test_a_notification_does_not_get_in_the_way_of_the_next_request(
    link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver
) -> None:
    set_interrupts(link, gpio, [C], InterruptMode.RISING_EDGE)
    pin_driver.set_level(C, 0)
    pin_driver.set_level(C, 1)  # the notification arrives before the next response
    assert level_of(link, gpio, C) == 1
    assert send_get_values(link, gpio, [C]).status == Status.SUCCESS


# ------------------------------------------------------------------------- pin roles


def test_the_pin_roles_come_from_the_device_config_when_it_names_them(
    link: WireInterface, gpio: GpioChannel
) -> None:
    roles = pin_roles(link, gpio, load_device_config(DEVICE_FILE))
    assert (roles.a, roles.b, roles.c, roles.d, roles.e) == (A, B, C, D, E)
    assert roles.outputs[:2] == (A, B)
    assert DRIVER_OF_C in roles.outputs and DRIVER_OF_D in roles.outputs
    assert roles.unconfigured == 0x0123


def test_the_pin_roles_are_found_from_the_configuration_otherwise(
    link: WireInterface, gpio: GpioChannel
) -> None:
    roles = pin_roles(link, gpio, SimpleNamespace(gpio_wiring=None))
    assert roles.a in roles.outputs and roles.b in roles.outputs
    assert {roles.c, roles.d} <= set(gpio.interrupt_pins)
    assert roles.e not in gpio.interrupt_pins


def test_a_named_pin_that_is_not_an_output_fails_with_the_line_to_change(
    link: WireInterface, gpio: GpioChannel
) -> None:
    wrong = SimpleNamespace(
        gpio_wiring=SimpleNamespace(
            test_pins={"A": 1, "B": B, "C": C, "D": D}, loopback=(), driven_by=lambda pin: None
        )
    )
    with pytest.raises(ObmfError, match="test_pins A is GPIO 1"):
        pin_roles(link, gpio, wrong)


def test_a_missing_response_to_the_loopback_driver_fails_the_test(
    link: WireInterface, gpio: GpioChannel, pin_driver: LoopbackPinDriver, monkeypatch
) -> None:
    def silent(request: bytes, timeout_s: float = 0.5):
        return None

    monkeypatch.setattr(link, "exchange", silent)
    with pytest.raises((ObmfError, UsbTimeout)):
        pin_driver.set_level(C, 1)
