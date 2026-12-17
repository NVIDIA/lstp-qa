# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: request rate and the optional pin settings of Table 77.

Test spec: TS-WIRE-GPIO-032, 040, 041, 042, 043, 048.

Drive type, bias, drive strength, slew rate and the Disabled direction are optional: a Device may
refuse a value it does not implement, but it has to refuse it the same way every time.  So a
test applies, looks at CONFIGURATION_VALID, and then checks the answer against what it means.

The cases that need equipment are in ``manual/gpio/test_gpio_pin_options.py``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from utils.checks import Checks
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_commands import pin_level, send_get_values, send_set_values
from utils.obmf.gpio_config import (
    BIAS_PULL_DOWN,
    BIAS_PULL_UP,
    DIRECTION_DISABLED,
    GPIO_BIAS_PULL_CONFIG,
    GPIO_BIAS_PULL_STRENGTH,
    GPIO_DIRECTION,
    GPIO_OUTPUT_DRIVE_STRENGTH,
    GPIO_SLEW_RATE,
    Field,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.obmf.messages import Status
from utils.stimulus import PinDriver
from utils.usb.usb import WireInterface

REQUESTS_PER_BATCH = 300


@dataclass(frozen=True)
class ApplyResult:
    """What one apply left behind: CONFIGURATION_VALID, the error indicator and the field."""

    valid: bool
    error_indicated: bool
    read_back: int


def apply_twice(
    configuration: GpioConfiguration, pin: int, field: Field, value: int
) -> list[ApplyResult]:
    """Write ``field`` of ``pin``, apply, write it again, apply again; look after each apply.

    A Device may refuse an optional value, but it must give the same answer both times.
    """
    results = []
    for _ in range(2):
        configuration.set(pin, field, value)
        configuration.apply()
        results.append(
            ApplyResult(
                valid=configuration.configuration_valid(),
                error_indicated=configuration.error_indicated(),
                read_back=configuration.get(pin, field),
            )
        )
    return results


def check_applied_or_refused_the_same_way(
    check: Checks, req: str, results: list[ApplyResult], written: int, what: str
) -> None:
    """Both applies agree; if valid the field reads back as written; if not, the error is set."""
    first, second = results
    check.equal(req, second.valid, first.valid, f"{what}: CONFIGURATION_VALID of both applies")
    for result in results:
        if result.valid:
            check.equal(req, result.read_back, written, f"{what}: field read back")
        else:
            check.true(req, result.error_indicated, f"{what}: CHANNEL_ERROR_INDICATOR is 1")


# TS-WIRE-GPIO-032  GPIO request rate  [Recommended]
# Covers: GPIO-018
# Needs: usb-host, pin-driver
# The specification gives no rate (Core Table 1 item 18); the budget is a program decision, so
# the rates are recorded and nothing is compared yet.
def test_gpio_request_rate(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, record_property, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Send 300 Set Values requests that alternate output pin A between 0 and 1, back to back.
    #    Time the batch.
    started = time.monotonic()
    set_statuses = [
        send_set_values(link, gpio, [(pins.a, count % 2)]).status
        for count in range(REQUESTS_PER_BATCH)
    ]
    set_values_rate = REQUESTS_PER_BATCH / (time.monotonic() - started)

    # 2. Send 300 Get Values requests for C and D, back to back. Time the batch.
    started = time.monotonic()
    get_statuses = [
        send_get_values(link, gpio, [pins.c, pins.d]).status for _ in range(REQUESTS_PER_BATCH)
    ]
    get_values_rate = REQUESTS_PER_BATCH / (time.monotonic() - started)

    # Checks
    check.equal("GPIO-018", set_statuses, [Status.SUCCESS] * REQUESTS_PER_BATCH, "Set Values")
    check.equal("GPIO-018", get_statuses, [Status.SUCCESS] * REQUESTS_PER_BATCH, "Get Values")
    record_property("set_values_requests_per_second", round(set_values_rate))
    record_property("get_values_requests_per_second", round(get_values_rate))


# TS-WIRE-GPIO-041  Input bias pull  [Optional]
# Covers: GPIO-009
# Needs: usb-host, pin-driver
def test_input_bias_pull(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pin_driver: PinDriver,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Input pin C has no external driver on the bench: the pin driver releases it.
    not_specified = 0x0000
    cases = [  # bias, level when undriven, level the pin driver forces for the second read
        (BIAS_PULL_UP, 1, 0),
        (BIAS_PULL_DOWN, 0, 1),
    ]

    for bias, undriven_level, forced_level in cases:
        # Steps
        # 1. Write GPIO_BIAS_PULL_CONFIG for C with strength 0x0000 and apply. Send Get Values
        #    for C. Drive C to the opposite level and send Get Values again.
        pin_driver.release(pins.c)
        configuration.set(pins.c, GPIO_BIAS_PULL_STRENGTH, not_specified)
        configuration.set(pins.c, GPIO_BIAS_PULL_CONFIG, bias)
        configuration.apply()
        valid = configuration.configuration_valid()
        where = f"bias {bias:#04x}"

        if valid:
            level_undriven = pin_level(send_get_values(link, gpio, [pins.c]))
            pin_driver.set_level(pins.c, forced_level)
            level_forced = pin_level(send_get_values(link, gpio, [pins.c]))

            # Checks
            check.equal("GPIO-009", level_undriven, undriven_level, f"level undriven, {where}")
            check.equal("GPIO-009", level_forced, forced_level, f"level driven, {where}")
        else:
            # 2. Apply the same bias a second time: a bias that is not implemented fails both
            #    applies.  (The loop runs the other bias next, as its own iteration.)
            configuration.apply()

            # Checks
            check.true(
                "GPIO-009", not configuration.configuration_valid(), f"second apply, {where}"
            )


# TS-WIRE-GPIO-042  Drive strength and slew rate  [Optional]
# Covers: GPIO-010
# Needs: usb-host
# Value 0x0000 means "Not specified" and is always accepted.  There is no driver case: the
# Linux GPIO tools cannot set a drive strength or a slew rate.
def test_drive_strength_and_slew_rate(
    pins: PinRoles, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The shipped configuration is restored after the test (fixture `configuration`).
    attempts = [
        (GPIO_OUTPUT_DRIVE_STRENGTH, 8),  # mA
        (GPIO_SLEW_RATE, 50),  # 0.1 ns units
    ]

    for field, value in attempts:
        # Steps
        # 1. Write the field for one output pin. Apply twice, writing the value again before the
        #    second apply. Read the entry.
        # 2. Do the same with the other field in a separate attempt.
        results = apply_twice(configuration, pins.a, field, value)
        configuration.restore()

        # Checks
        check_applied_or_refused_the_same_way(check, "GPIO-010", results, value, field.name)


# TS-WIRE-GPIO-043  Bias strength applied or rejected the same way twice  [Optional]
# Covers: GPIO-043
# Needs: usb-host
# A refusal is allowed; an inconsistent answer is not.
def test_bias_strength_applied_or_rejected_the_same_way_twice(
    pins: PinRoles, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Input pin C has bias 0x01 (pull-up).
    strength = 625
    configuration.set(pins.c, GPIO_BIAS_PULL_CONFIG, BIAS_PULL_UP)
    configuration.apply()

    # Steps
    # 1. Write GPIO_BIAS_PULL_STRENGTH = 625 for C. Apply. Write it again. Apply again.
    # 2. Read the entry and CHANNEL_STATUS after each apply.
    results = apply_twice(configuration, pins.c, GPIO_BIAS_PULL_STRENGTH, strength)

    # Checks
    check_applied_or_refused_the_same_way(
        check, "GPIO-043", results, strength, GPIO_BIAS_PULL_STRENGTH.name
    )


# TS-WIRE-GPIO-048  Disabled direction value  [Optional]
# Covers: GPIO-036
# Needs: usb-host
# Errata 1 issue 2 adds the value without a capability bit.  The shipped configuration is
# restored after the test (fixture `configuration`).
def test_disabled_direction_value(
    pins: PinRoles, configuration: GpioConfiguration, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Write GPIO_DIRECTION = 0x02 for A. Apply. Write it again. Apply again.
    # 2. Read the entry and CHANNEL_STATUS after each apply.
    results = apply_twice(configuration, pins.a, GPIO_DIRECTION, DIRECTION_DISABLED)

    # Checks
    check_applied_or_refused_the_same_way(
        check, "GPIO-036", results, DIRECTION_DISABLED, GPIO_DIRECTION.name
    )
