# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""GPIO test equipment made of wires: the Device checks and stimulates itself.

When the device config lists ``loopback`` wires (see ``GpioWiring``), a bench needs no lab
equipment for most GPIO cases:

    pad monitor   reads output A through the input that A is wired to (Get Values)
    pin driver    drives input C by setting the output that is wired to C (Set Values)

Both talk to the Device over the same link as the test, so they have limits that real lab
equipment does not have, and a test that needs more asks for the lab equipment instead:

    * the pad monitor sees Low and High only.  An output that is not driving (Hi-Z, Disabled,
      the idle half of open drain) makes the wired input follow its own bias.  A test that has
      to tell that from a driven pad reads the pad pulled up and pulled down.  It cannot record
      transitions, because it can only read between requests, and a reset takes the reader's
      own configuration away, so a glitch during a reset is invisible to it.
    * the pin driver cannot make a pulse of a given width: a Set Values takes milliseconds.
    * it cannot drive the pin while the test has requests outstanding: every call is a request
      and a response on the same link.

A message that the Device starts (an Interrupt Notify) can arrive while the monitor or the driver
waits for its response.  ``send_request`` passes over it; the capture on the link records it.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from contextlib import ExitStack

from utils.device_config import GpioWiring
from utils.stimulus import PadLevel, PadRecord
from utils.usb.usb import WireInterface

from .errors import ObmfError, ObmfUnavailable
from .gpio import DATA_SHIFT, GET_VALUES, INDEX_MASK, SET_VALUES, GpioChannel
from .gpio_commands import entries_of
from .gpio_config import (
    BIAS_PULL_UP,
    DEFAULT_HI_Z,
    DIRECTION_INPUT,
    DIRECTION_OUTPUT,
    DRIVE_PUSH_PULL,
    GPIO_BIAS_PULL_CONFIG,
    GPIO_DEFAULT_OUTPUT,
    GPIO_DIRECTION,
    GPIO_OUTPUT_DRIVE_CONFIG,
    GPIO_OUTPUT_PERSIST_STATE,
    GpioConfiguration,
)
from .messages import RESPONSE_WAIT_S, Message, Status, frame, send_request


def exchange(
    link: WireInterface, gpio: GpioChannel, command: int, entries: Sequence[tuple[int, int]]
) -> Message:
    """Send one GPIO request and return its response; fail the test if none arrives."""
    words = [(index & INDEX_MASK) | data << DATA_SHIFT for index, data in entries]
    payload = bytes([command]) + b"".join(struct.pack("<H", word) for word in words)
    return send_request(link, frame(gpio.number, payload), RESPONSE_WAIT_S)


class LoopbackPinDriver:
    """``PinDriver`` that drives an input through the output that is wired to it."""

    def __init__(self, link: WireInterface, gpio: GpioChannel, wiring: GpioWiring) -> None:
        self._link = link
        self._gpio = gpio
        self._wiring = wiring
        self._released: set[int] = set()  # outputs turned into inputs, so that they float
        self._original_levels: dict[int, int | None] = {}  # None: restore by applying defaults

    # ---- PinDriver
    def set_level(self, pin: int, level: int) -> None:
        """Drive input ``pin`` to ``level`` by setting the output that is wired to it."""
        output = self._output_for(pin)
        self._remember(pin, output)
        self._set({output: level})

    def toggle(self, pins: Sequence[int]) -> None:
        """Invert every listed input at once: one Set Values with an entry for each wire.

        The levels to invert are read from the inputs just before, not remembered: an apply
        (a new default output, a release) can change the wire without this driver knowing.
        """
        outputs = [self._output_for(pin) for pin in pins]
        levels_now = self._read_levels(pins)
        # Nothing has been driven if a later wire in the group cannot be used.
        originals = {}
        for pin, output, level in zip(pins, outputs, levels_now, strict=True):
            if output not in self._original_levels:
                originals[output] = self._initial_level(pin, output, level)
        self._original_levels.update(originals)
        inverted = {output: 1 - level for output, level in zip(outputs, levels_now, strict=True)}
        self._set(inverted)

    def pulse(self, pin: int) -> None:
        """Drive the input low, high, then low again: one rising and one falling edge."""
        for level in (0, 1, 0):
            self.set_level(pin, level)

    def release(self, pin: int) -> None:
        """Stop driving the input: its output becomes an input, so the pad floats to its bias.

        The channel's configuration is applied, which gives every output its default level.
        """
        output = self._output_for(pin)
        self._remember(pin, output)
        self._released.add(output)  # the apply may succeed even if its reply is lost
        self._turn(output, DIRECTION_INPUT)

    def close(self) -> None:
        """Undo direction changes before restoring levels: each apply resets other outputs."""
        with ExitStack() as cleanup:
            for output, level in self._original_levels.items():
                if level is not None:
                    cleanup.callback(self._write_levels, {output: level})
            if self._released:
                for output in sorted(self._released):
                    cleanup.callback(self._turn, output, DIRECTION_OUTPUT)
            elif None in self._original_levels.values():
                GpioConfiguration(self._link, self._gpio).apply()
        self._released.clear()
        self._original_levels.clear()

    def _remember(self, pin: int, output: int) -> None:
        """Save the wire's starting level before the first change, not the last edge."""
        if output not in self._original_levels:
            self._original_levels[output] = self._initial_level(pin, output)

    def _initial_level(self, pin: int, output: int, level: int | None = None) -> int | None:
        configuration = GpioConfiguration(self._link, self._gpio)
        entry = configuration.entry(configuration.position(output))
        if entry[GPIO_DIRECTION.offset] != DIRECTION_OUTPUT:
            raise ObmfError(f"loopback GPIO {output} is not configured as an output")

        # An input cannot distinguish a floating pad from a driven level (Errata 1 issue 2).
        # The fixture starts with defaults applied. Reapply those instead of driving a bias.
        if (
            entry[GPIO_DEFAULT_OUTPUT.offset] == DEFAULT_HI_Z
            or entry[GPIO_OUTPUT_DRIVE_CONFIG.offset] != DRIVE_PUSH_PULL
        ):
            if entry[GPIO_OUTPUT_PERSIST_STATE.offset]:
                raise ObmfUnavailable(f"cannot safely restore persistent loopback GPIO {output}")
            return None
        return self._read_levels([pin])[0] if level is None else level

    # ---- the wire
    def _output_for(self, pin: int) -> int:
        output = self._wiring.driven_by(pin)
        if output is None:
            raise ObmfUnavailable(f"the device config has no loopback wire that drives GPIO {pin}")
        return output

    def _read_levels(self, pins: Sequence[int]) -> list[int]:
        """Check the pin order and data before using a readback to drive outputs."""
        response = exchange(self._link, self._gpio, GET_VALUES, [(pin, 0) for pin in pins])
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"loopback Get Values for GPIO {list(pins)}: Status {response.status:#04x}"
            )
        if (
            response.size != len(response.payload)
            or response.size != 1 + 2 * len(pins)
            or response.command != GET_VALUES
        ):
            raise ObmfError(f"invalid loopback Get Values reply: {response.raw.hex()}")
        entries = entries_of(response)
        if [pin for pin, _ in entries] != list(pins) or any(v not in (0, 1) for _, v in entries):
            raise ObmfError(f"invalid loopback Get Values entries for GPIO {list(pins)}: {entries}")
        return [level for _, level in entries]

    def _set(self, levels: dict[int, int]) -> None:
        for output in levels:
            if output in self._released:
                self._turn(output, DIRECTION_OUTPUT)
                self._released.discard(output)
        self._write_levels(levels)

    def _write_levels(self, levels: dict[int, int]) -> None:
        response = exchange(self._link, self._gpio, SET_VALUES, list(levels.items()))
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"loopback Set Values for {sorted(levels)}: Status {response.status:#04x}; "
                "the wire's output must be a configured output"
            )

    def _turn(self, output: int, direction: int) -> None:
        configuration = GpioConfiguration(self._link, self._gpio)
        configuration.set(output, GPIO_DIRECTION, direction)
        configuration.apply()  # this gives every output its default level


class LoopbackPadMonitor:
    """``PadMonitor`` that reads an output through the input it is wired to.

    A wired input reads Low or High.  When nothing drives the pad, it reads its own bias, so a
    test that needs to tell an undriven pad from a driven one reads it twice, once pulled up and
    once pulled down (``prepare_to_sense``, then ``pad_state``).  A test that reads once relies
    on the shipped bias not being a pull-up: otherwise High could be an undriven pad, and the
    read skips the test.  ``record`` is not possible (see the module docstring).
    """

    def __init__(self, link: WireInterface, gpio: GpioChannel, wiring: GpioWiring) -> None:
        self._link = link
        self._gpio = gpio
        self._wiring = wiring
        # pin -> the bias that ``prepare_to_sense`` asked for on its reader
        self._bias_wanted: dict[int, int] = {}

    def _reader_of(self, pin: int) -> int:
        reader = self._wiring.reads_back(pin)
        if reader is None and pin in self._gpio.input_pins:
            reader = pin  # an input is its own pad
        if reader is None:
            raise ObmfUnavailable(
                f"the device config has no loopback wire that reads back GPIO {pin}"
            )
        return reader

    def prepare_to_sense(
        self, configuration: GpioConfiguration, pins: Sequence[int], bias: int
    ) -> None:
        """Pull the wired input of each pin up or down; the caller applies the configuration."""
        for pin in pins:
            configuration.set(self._reader_of(pin), GPIO_BIAS_PULL_CONFIG, bias)
            self._bias_wanted[pin] = bias

    def level(self, pin: int) -> PadLevel:
        """The level of the pad of ``pin``: an output via its wire, an input directly.

        A read of a pin that ``prepare_to_sense`` biased is a sensing read: the reader must have
        that bias applied, or the test fails (the configuration was not applied, or it was
        restored).  Any other read skips when the reader is pulled up, because a High could then
        be an undriven pad.
        """
        reader = self._reader_of(pin)
        applied_bias = self._applied_bias(reader)
        wanted_bias = self._bias_wanted.get(pin)
        if wanted_bias is not None and applied_bias != wanted_bias:
            raise ObmfError(
                f"GPIO {reader} has bias {applied_bias} applied, but prepare_to_sense asked for "
                f"{wanted_bias} to read GPIO {pin}: apply the configuration first"
            )
        if wanted_bias is None and applied_bias == BIAS_PULL_UP:
            raise ObmfUnavailable(
                f"GPIO {reader} is pulled up, so a High read of GPIO {pin} may be an undriven "
                "pad: read it with prepare_to_sense instead"
            )
        response = exchange(self._link, self._gpio, GET_VALUES, [(reader, 0)])
        if response.status != Status.SUCCESS:
            raise ObmfError(f"loopback Get Values for GPIO {reader}: Status {response.status:#04x}")
        return PadLevel(entries_of(response)[0][1])

    def _applied_bias(self, reader: int) -> int:
        """GPIO_BIAS_PULL_CONFIG of the reader as the Device holds it (the applied value)."""
        return GpioConfiguration(self._link, self._gpio).get(reader, GPIO_BIAS_PULL_CONFIG)

    def record(self, pin: int) -> PadRecord:
        raise NotImplementedError("a loopback monitor cannot record a pad: use the logic analyser")
