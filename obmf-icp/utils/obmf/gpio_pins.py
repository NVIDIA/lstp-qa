# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which pin plays which part in the GPIO test cases.

The test specification names five pins and a test says "A" or "C", never a number:

    A, B   outputs (a few cases use a third one: ``PinRoles.outputs``)
    C, D   inputs that can raise interrupts
    E      an input that cannot (only some Devices have one)

The device config can name them (``test_pins``, see ``GpioWiring``).  When it does not, the roles
are found from the Device's own GPIO configuration, so no test carries a hard-coded GPIO_INDEX.
Either way the Device is asked first: a pin named as an output that is not one fails the test
with a message that says which line of the device config is wrong.
"""

from __future__ import annotations

from dataclasses import dataclass

from utils.device_config import DeviceConfig
from utils.usb.usb import WireInterface

from .configuration import unused_gpio_index
from .errors import ObmfError, ObmfUnavailable
from .gpio import GpioChannel, configured_output_pins, configured_pins

UNCONFIGURED_INDEX = 0x0123  # the index the test cases send when they mean "no entry has it"


@dataclass(frozen=True)
class PinRoles:
    """GPIO_INDEX of the pins the test cases call A to E."""

    a: int  # output
    b: int  # output
    c: int  # input that can raise an interrupt
    d: int  # input that can raise an interrupt
    e: int | None  # input without interrupt capability; None when the Device has none
    unconfigured: int  # a GPIO_INDEX that no entry uses (0x0123 in the test cases)
    outputs: tuple[int, ...]  # output pins the tests may use; A and B come first


def pin_roles(link: WireInterface, gpio: GpioChannel, device: DeviceConfig) -> PinRoles:
    """Assign the roles from the device config, else from the configuration.

    Without ``test_pins`` in the device config, A and B are the first two outputs, C and D the
    first two inputs that accept Set Interrupt Config (``gpio.interrupt_pins``), and E the first
    input that does not.  Skips the test when the Device has fewer than two of either.
    """
    pins, _inputs = configured_pins(link, gpio)
    outputs = configured_output_pins(link, gpio)  # not "every pin that is not an input"
    wiring = device.gpio_wiring
    named = wiring.test_pins if wiring else {}
    if named:
        a, b, c, d, e = (named.get(role) for role in "ABCDE")
        _check_named_pins(gpio, outputs, a, b, c, d, e)
    else:
        if len(outputs) < 2 or len(gpio.interrupt_pins) < 2:
            raise ObmfUnavailable(
                "the Device has fewer than two outputs or two inputs with interrupts"
            )
        a, b = outputs[:2]
        c, d = gpio.interrupt_pins[:2]
        without_interrupts = [pin for pin in gpio.input_pins if pin not in gpio.interrupt_pins]
        e = without_interrupts[0] if without_interrupts else None
    drivers_of_inputs: list[int | None] = []
    if wiring:
        drivers_of_inputs = [wiring.driven_by(pin) for pin in (c, d)]
        _check_drivers_are_outputs(outputs, drivers_of_inputs, c, d)
    others = [pin for pin in outputs if pin not in (a, b)]
    usable = tuple(dict.fromkeys([a, b, *(pin for pin in drivers_of_inputs if pin), *others]))
    unconfigured = (
        UNCONFIGURED_INDEX if UNCONFIGURED_INDEX not in pins else unused_gpio_index(link, gpio)
    )
    return PinRoles(a, b, c, d, e, unconfigured, usable)


def _check_named_pins(gpio: GpioChannel, outputs: list[int], a, b, c, d, e) -> None:
    """Fail when the device config names a pin the Device does not have in that role."""
    for role, pin in (("A", a), ("B", b)):
        if pin not in outputs:
            raise ObmfError(
                f"device config: test_pins {role} is GPIO {pin}, which is not an output"
            )
    for role, pin in (("C", c), ("D", d)):
        if pin not in gpio.interrupt_pins:
            raise ObmfError(
                f"device config: test_pins {role} is GPIO {pin}, which is not an input that "
                "accepts Set Interrupt Config"
            )
    if e is not None and (e not in gpio.input_pins or e in gpio.interrupt_pins):
        raise ObmfError(
            f"device config: test_pins E is GPIO {e}, which is not an input without interrupts"
        )


def _check_drivers_are_outputs(
    outputs: list[int], drivers: list[int | None], c: int, d: int
) -> None:
    """Fail when the loopback wiring names, as the driver of C or D, a pin that is no output.

    The driver becomes one of ``PinRoles.outputs``, which the tests drive; an input or a
    Disabled pin there would be driven by a request the Device refuses.
    """
    for input_pin, driver in zip((c, d), drivers, strict=True):
        if driver is not None and driver not in outputs:
            raise ObmfError(
                f"device config: the loopback wire that drives GPIO {input_pin} starts at "
                f"GPIO {driver}, which the Device does not configure as an output"
            )
