# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The wired pin driver and pad monitor of the driver suite (``utils/gpio/driver_loopback.py``),
run against a stand-in host that has no gpiochip.

The stand-in (``FakeHost``) models the board of ``devices/simulator/simulator_usb_hub.yaml``: a
``gpioset`` that holds an output makes the input wired to it read that level, and an
input nothing drives reads Low.  This shows that the equipment passes the right lines and levels
to the tools, stops a hold before it starts another, and gives the lines back; it does not show
how a real gpiochip behaves between two ``gpioset`` runs (see the module docstring of the
equipment).

    GPIO 0 -> 1   output A, read back on input 1
    GPIO 2 -> 3   output B, read back on input 3
    GPIO 4 -> 5   drives input C
    GPIO 6 -> 9   drives input D
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from utils.device_config import GpioWiring
from utils.gpio.driver_loopback import DriverPadMonitor, DriverPinDriver, HostGpio
from utils.gpio.lines import DriverPins, PinLine
from utils.gpio.tools import GetResult
from utils.obmf.gpio_config import DIRECTION_INPUT, DIRECTION_OUTPUT, GPIO_DIRECTION, Field
from utils.stimulus import PadLevel

A, B, C, D, E = 0, 2, 5, 9, 13
WIRING = GpioWiring(
    test_pins={"A": A, "B": B, "C": C, "D": D, "E": E}, loopback=((0, 1), (2, 3), (4, 5), (6, 9))
)


def line(index: int) -> PinLine:
    return PinLine(index, f"GPIO{index}")


def make_pins(*, pulled_up: frozenset[int] = frozenset(), named: bool = True) -> DriverPins:
    by_index = {i: line(i) if named else PinLine(i, "") for i in range(14)}
    return DriverPins(
        a=by_index[A],
        b=by_index[B],
        c=by_index[C],
        d=by_index[D],
        e=by_index[E],
        outputs=(by_index[A], by_index[B], by_index[4], by_index[6]),
        by_index=by_index,
        inputs=frozenset({1, 3, 5, 9, 13}),
        pulled_up=pulled_up,
    )


class FakeHost:
    """A host whose only lines are the 14 GPIOs of the simulated hub, wired as ``WIRING``."""

    def __init__(self) -> None:
        self.events: list[tuple] = []
        self.held: dict[str, int] = {}  # line name -> level, for the gpioset that run now
        self.refused: set[str] = set()  # lines whose gpioset exits at once
        self.read_exit_status = 0

    def host(self) -> HostGpio:
        return HostGpio(
            chip=lambda: "gpiochip7", hold=self.hold, read=self.read, reconfigure=self.reconfigure
        )

    @contextmanager
    def hold(self, chip: str, assignments: Mapping[str, int]) -> Iterator[SimpleNamespace]:
        ((name, level),) = assignments.items()
        self.events.append(("start", name, level))
        self.held[name] = level
        try:
            refused = name in self.refused
            yield SimpleNamespace(
                exit_status=1 if refused else None,
                error_output=lambda: ["gpioset: line busy"] if refused else [],
            )
        finally:
            self.events.append(("stop", name))
            self.held.pop(name, None)

    def read(self, chip: str, names: Sequence[str]) -> GetResult:
        ((name,),) = [(n,) for n in names]
        index = int(name.removeprefix("GPIO"))
        driver = WIRING.driven_by(index)
        level = self.held.get(f"GPIO{driver}", 0) if driver is not None else 0
        self.events.append(("read", name))
        return GetResult(values=[level], exit_status=self.read_exit_status)

    def reconfigure(self, pin: PinLine, field: Field, value: int) -> None:
        self.events.append(("reconfigure", pin.index, field, value))

    def started(self) -> list[tuple[str, int]]:
        return [(event[1], event[2]) for event in self.events if event[0] == "start"]


@pytest.fixture
def board() -> FakeHost:
    return FakeHost()


@pytest.fixture
def pin_driver(board: FakeHost) -> Iterator[DriverPinDriver]:
    driver = DriverPinDriver(board.host(), make_pins(), WIRING)
    yield driver
    driver.close()


@pytest.fixture
def pad_monitor(board: FakeHost) -> DriverPadMonitor:
    return DriverPadMonitor(board.host(), make_pins(), WIRING)


# ---- pin driver


def test_driving_an_input_holds_the_output_wired_to_it(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    pin_driver.set_level(C, 1)

    assert board.started() == [("GPIO4", 1)]
    assert board.held == {"GPIO4": 1}


def test_the_input_reads_what_the_pin_driver_set(
    board: FakeHost, pin_driver: DriverPinDriver, pad_monitor: DriverPadMonitor
) -> None:
    pin_driver.set_level(C, 1)
    pin_driver.set_level(D, 0)

    assert pad_monitor.level(C) == PadLevel.HIGH
    assert pad_monitor.level(D) == PadLevel.LOW


def test_a_level_that_is_already_held_does_not_restart_the_tool(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    pin_driver.set_level(C, 1)
    pin_driver.set_level(C, 1)

    assert board.started() == [("GPIO4", 1)]


def test_a_new_level_stops_the_old_hold_before_the_new_one_starts(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    """Two gpioset on one line cannot both hold it."""
    pin_driver.set_level(C, 1)
    pin_driver.set_level(C, 0)

    assert board.events == [("start", "GPIO4", 1), ("stop", "GPIO4"), ("start", "GPIO4", 0)]


def test_a_pulse_is_low_high_low(board: FakeHost, pin_driver: DriverPinDriver) -> None:
    pin_driver.pulse(D)

    assert board.started() == [("GPIO6", 0), ("GPIO6", 1), ("GPIO6", 0)]


def test_toggle_inverts_the_level_the_input_reads(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    pin_driver.toggle([C])  # nothing is held and the input reads Low: so it goes High
    pin_driver.toggle([C])

    assert board.started() == [("GPIO4", 1), ("GPIO4", 0)]


def test_closing_the_pin_driver_gives_the_lines_back(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    pin_driver.set_level(C, 1)
    pin_driver.set_level(D, 1)

    pin_driver.close()

    assert board.held == {}


def test_an_input_with_no_wire_to_it_skips_the_test(pin_driver: DriverPinDriver) -> None:
    with pytest.raises(pytest.skip.Exception, match="no loopback wire that drives GPIO 13"):
        pin_driver.set_level(E, 1)


def test_a_refused_line_fails_the_test_with_the_exit_status(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    board.refused.add("GPIO4")

    with pytest.raises(
        pytest.fail.Exception, match=r"gpioset GPIO4=1 exited 1 at once \(gpioset: line busy\)"
    ):
        pin_driver.set_level(C, 1)

    assert board.held == {}  # the failed hold was released


def test_a_wired_output_without_a_name_fails_the_test() -> None:
    board = FakeHost()
    driver = DriverPinDriver(board.host(), make_pins(named=False), WIRING)

    with pytest.raises(pytest.fail.Exception, match="no GPIO_NAME"):
        driver.set_level(C, 1)


def test_release_makes_the_wired_output_an_input_and_keeps_the_other_holds(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    pin_driver.set_level(C, 1)
    pin_driver.set_level(D, 1)
    board.events.clear()

    pin_driver.release(C)

    assert board.events == [
        ("stop", "GPIO4"),
        ("stop", "GPIO6"),
        ("reconfigure", 4, GPIO_DIRECTION, DIRECTION_INPUT),  # the driver rebinds here
        ("start", "GPIO6", 1),  # D is driven again; C is not
    ]


def test_driving_a_released_input_makes_its_output_an_output_again(
    board: FakeHost, pin_driver: DriverPinDriver
) -> None:
    pin_driver.set_level(C, 1)
    pin_driver.release(C)
    board.events.clear()

    pin_driver.set_level(C, 0)

    assert board.events == [
        ("reconfigure", 4, GPIO_DIRECTION, DIRECTION_OUTPUT),
        ("start", "GPIO4", 0),
    ]


def test_releasing_twice_reconfigures_once(board: FakeHost, pin_driver: DriverPinDriver) -> None:
    pin_driver.release(C)
    pin_driver.release(C)

    assert [event for event in board.events if event[0] == "reconfigure"] == [
        ("reconfigure", 4, GPIO_DIRECTION, DIRECTION_INPUT)
    ]


# ---- pad monitor


def test_an_output_is_read_through_the_input_it_is_wired_to(
    board: FakeHost, pad_monitor: DriverPadMonitor
) -> None:
    board.held["GPIO0"] = 1  # a gpioset holds A High

    assert pad_monitor.level(A) == PadLevel.HIGH
    assert ("read", "GPIO1") in board.events


def test_an_input_is_its_own_pad(board: FakeHost, pad_monitor: DriverPadMonitor) -> None:
    pad_monitor.level(C)

    assert board.events == [("read", "GPIO5")]


def test_an_output_with_no_wire_to_an_input_skips_the_test(pad_monitor: DriverPadMonitor) -> None:
    with pytest.raises(pytest.skip.Exception, match="no loopback wire that reads back GPIO 7"):
        pad_monitor.level(7)


def test_a_pulled_up_reader_skips_the_test(board: FakeHost) -> None:
    """A High read could be an undriven pad: the wired monitor cannot tell."""
    monitor = DriverPadMonitor(board.host(), make_pins(pulled_up=frozenset({1})), WIRING)

    with pytest.raises(pytest.skip.Exception, match="GPIO 1 is pulled up"):
        monitor.level(A)


def test_a_gpioget_that_fails_fails_the_test(
    board: FakeHost, pad_monitor: DriverPadMonitor
) -> None:
    board.read_exit_status = 1

    with pytest.raises(pytest.fail.Exception, match="gpioget GPIO1 exited 1"):
        pad_monitor.level(A)


def test_the_wired_monitor_cannot_record(pad_monitor: DriverPadMonitor) -> None:
    with pytest.raises(NotImplementedError):
        pad_monitor.record(A)


def test_the_wired_pin_driver_has_no_timed_pulse(pin_driver: DriverPinDriver) -> None:
    """The debounce test looks for ``pulse_high`` and skips without it."""
    assert not hasattr(pin_driver, "pulse_high")
