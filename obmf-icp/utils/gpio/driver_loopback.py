# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, GPIO: test equipment made of the board's own wires, used through gpiolib.

The wire suite already does this over the wire (``utils/obmf/gpio_loopback.py``).  The driver
suite cannot: the wire link needs the driver unbound.  So the same wires are used the way a user
would use them, through the kernel driver and the libgpiod tools:

    pin driver    drives input C by holding the output that is wired to C (``gpioset``)
    pad monitor   reads output A through the input it is wired to (``gpioget``)

The wires are the ``loopback`` pairs of the device config (``GpioWiring``).  On the simulator they
are modelled by the simulated Device; on a real board they are jumper wires between the pads.
A bench with those wires needs no logic analyser and no lab pin driver for the GPIO cases.

What the equipment cannot do, a test that needs it asks the lab equipment for:

    * a pulse of a given width (``pulse_high``): a ``gpioset`` start takes hundreds of
      milliseconds.  The debounce test skips.
    * record transitions (``PadMonitor.record``) or bias a pad (``prepare_to_sense``).
    * set two wires at the same instant: ``toggle`` sets them one after the other.

Two properties of ``gpioset`` shape the pin driver.  A level is held by a ``gpioset`` process, so
changing it stops the process and starts another; the output keeps its level in between only if
the driver leaves it alone when the line is freed.  This is not verified on a gpiochip yet: if a
glitch shows up in the edge counts, the fix is one interactive libgpiod 2.x ``gpioset``.  And the
process holds the line, so ``close`` must run when the test ends (the fixture does).

``release`` has no gpiolib form: the driver has no runtime direction change for a line that is
not requested, and a line that is not held keeps its level.  So it does what the wire pin driver
does: it makes the wired output an input in the Device's configuration, over the wire.  That
rebinds the driver, which ends every hold; the other holds are started again afterwards.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass

import pytest
from utils.device_config import GpioWiring
from utils.gpio.lines import DriverPins, PinLine, configure_gpio_entry, find_gpiochip
from utils.gpio.tools import GetResult, SetRun, gpioget, gpioset_running
from utils.obmf.gpio_config import (
    DIRECTION_INPUT,
    DIRECTION_OUTPUT,
    GPIO_DIRECTION,
    Field,
    GpioConfiguration,
)
from utils.stimulus import PadLevel, PadRecord
from utils.usb.usb import UsbLocation


@dataclass(frozen=True)
class HostGpio:
    """What the equipment asks of the host: the chip, the two tools and a reconfiguration.

    ``host_gpio`` gives the real ones.  A unit test gives stand-ins, so the equipment can be run
    on a machine with no gpiochip.
    """

    chip: Callable[[], str]
    hold: Callable[[str, Mapping[str, int]], AbstractContextManager[SetRun]]
    read: Callable[[str, Sequence[str]], GetResult]
    reconfigure: Callable[[PinLine, Field, int], None]


def host_gpio(location: UsbLocation) -> HostGpio:
    """The host's gpiolib for the interface at ``location``."""
    return HostGpio(
        chip=lambda: find_gpiochip(location),
        hold=gpioset_running,
        read=gpioget,
        reconfigure=lambda pin, field, value: configure_gpio_entry(location, pin, field, value),
    )


def line_of(pins: DriverPins, index: int) -> PinLine:
    """The pin with GPIO_INDEX ``index``, which must have a GPIO_NAME for a tool to name it."""
    pin = pins.by_index.get(index)
    if pin is None or not pin.name:
        pytest.fail(
            f"GPIO {index} has no GPIO_NAME in the Device's configuration, so the wired "
            "equipment cannot name it to a libgpiod tool: give it one in the device file "
            "(pin_names)"
        )
    return pin


def read_pad(host: HostGpio, pins: DriverPins, index: int) -> PadLevel:
    """The level ``gpioget`` reads on the input with GPIO_INDEX ``index``."""
    line = line_of(pins, index)
    result = host.read(host.chip(), [line.name])
    if result.exit_status != 0 or len(result.values) != 1:
        pytest.fail(
            f"gpioget {line.name} exited {result.exit_status} and printed {result.values}: the "
            "wired equipment reads the pad with it, so the line must be a free input"
        )
    return PadLevel(result.values[0])


@dataclass
class _Hold:
    """A ``gpioset`` that holds one wired output at a level."""

    level: int
    stack: ExitStack
    run: SetRun


class DriverPinDriver:
    """``PinDriver`` that drives an input by holding the output wired to it with ``gpioset``."""

    def __init__(self, host: HostGpio, pins: DriverPins, wiring: GpioWiring) -> None:
        self._host = host
        self._pins = pins
        self._wiring = wiring
        self._holds: dict[int, _Hold] = {}  # output -> its gpioset
        self._released: set[int] = set()  # outputs turned into inputs, so that they float
        self._lock = threading.RLock()  # a test raises edges on D in a thread while it sets C

    # ---- PinDriver
    def set_level(self, pin: int, level: int) -> None:
        """Drive input ``pin`` to ``level`` by holding the output wired to it at ``level``."""
        output = self._output_for(pin)
        with self._lock:
            hold = self._holds.get(output)
            if hold and hold.level == level and hold.run.exit_status is None:
                return
            if output in self._released:
                self._reconfigure(output, DIRECTION_OUTPUT)
                self._released.discard(output)
            self._stop(output)
            self._start(output, level)

    def toggle(self, pins: Sequence[int]) -> None:
        """Invert every listed input, one after the other (not at the same instant)."""
        for pin in pins:
            self.set_level(pin, 1 - self._level_of(pin))

    def pulse(self, pin: int) -> None:
        """Drive the input low, high, then low again: one rising and one falling edge."""
        for level in (0, 1, 0):
            self.set_level(pin, level)

    def release(self, pin: int) -> None:
        """Stop driving the input: its output becomes an input, so the pad floats to its bias."""
        output = self._output_for(pin)
        with self._lock:
            if output not in self._released:
                self._reconfigure(output, DIRECTION_INPUT)
                self._released.add(output)

    def close(self) -> None:
        """Stop every ``gpioset``; the lines are free again."""
        with self._lock:
            for output in list(self._holds):
                self._stop(output)

    # ---- the wires
    def _output_for(self, pin: int) -> int:
        output = self._wiring.driven_by(pin)
        if output is None:
            pytest.skip(f"the device config has no loopback wire that drives GPIO {pin}")
        return output

    def _level_of(self, pin: int) -> int:
        """The level the wire to ``pin`` carries now: what is held, else what the input reads."""
        hold = self._holds.get(self._output_for(pin))
        return hold.level if hold else read_pad(self._host, self._pins, pin).value

    def _start(self, output: int, level: int) -> None:
        line = line_of(self._pins, output)
        stack = ExitStack()
        try:
            run = stack.enter_context(self._host.hold(self._host.chip(), {line.name: level}))
            if run.exit_status is not None:
                reason = "; ".join(run.error_output()) or "no message"
                pytest.fail(
                    f"gpioset {line.name}={level} exited {run.exit_status} at once ({reason}): "
                    f"the pin driver holds GPIO {output} to drive the input wired to it, so the "
                    "line must be a free output"
                )
        except BaseException:
            stack.close()
            raise
        self._holds[output] = _Hold(level, stack, run)

    def _stop(self, output: int) -> None:
        hold = self._holds.pop(output, None)
        if hold:
            hold.stack.close()

    def _reconfigure(self, output: int, direction: int) -> None:
        """Change the direction of ``output`` in the Device; the driver rebinds, ending holds."""
        remembered = {other: hold.level for other, hold in self._holds.items() if other != output}
        for held in list(self._holds):
            self._stop(held)
        self._host.reconfigure(line_of(self._pins, output), GPIO_DIRECTION, direction)
        for other, level in remembered.items():
            self._start(other, level)


class DriverPadMonitor:
    """``PadMonitor`` that reads an output through the input it is wired to, with ``gpioget``.

    An input that nothing drives reads its bias.  Pulled down it reads Low, so it can only be
    mistaken for a driven pad when High; pulled up it can only be mistaken when Low.  The monitor
    cannot tell the two apart, so it skips when the reading input is pulled up, as the wire
    monitor does.
    """

    def __init__(self, host: HostGpio, pins: DriverPins, wiring: GpioWiring) -> None:
        self._host = host
        self._pins = pins
        self._wiring = wiring

    def level(self, pin: int) -> PadLevel:
        """The level of the pad of ``pin``: an output via its wire, an input directly."""
        reader = self._wiring.reads_back(pin)
        if reader is None and pin in self._pins.inputs:
            reader = pin  # an input is its own pad
        if reader is None:
            pytest.skip(f"the device config has no loopback wire that reads back GPIO {pin}")
        if reader in self._pins.pulled_up:
            pytest.skip(
                f"GPIO {reader} is pulled up, so a High read of GPIO {pin} may be an undriven pad"
            )
        return read_pad(self._host, self._pins, reader)

    def prepare_to_sense(
        self, configuration: GpioConfiguration, pins: Sequence[int], bias: int
    ) -> None:
        raise NotImplementedError("the wired pad monitor cannot bias a pad: use the analyser")

    def record(self, pin: int) -> AbstractContextManager[PadRecord]:
        raise NotImplementedError("a wired pad monitor cannot record a pad: use the analyser")
