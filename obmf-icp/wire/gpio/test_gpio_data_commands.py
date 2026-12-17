# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: Get Values and Set Values, and the requests the Device must refuse.

Test spec: TS-WIRE-GPIO-005, 006, 007, 008, 009, 010, 020, 021, 022, 023, 024, 034.

Pins A and B are outputs, C and D inputs that can raise interrupts.  The pin driver sets C and
D and the pad monitor reads A and B: both are made of the board's loopback wires when the
device config has them (`conftest.py` of this folder).
"""

from __future__ import annotations

import itertools

from utils.checks import Checks
from utils.obmf.gpio import GET_VALUES, SET_INTERRUPT_CONFIG, SET_VALUES, GpioChannel, InterruptMode
from utils.obmf.gpio_commands import (
    GpioStatus,
    entries_of,
    send_command,
    send_get_interrupt_config,
    send_get_values,
    send_set_interrupt_config,
    send_set_values,
    set_values_request_of_size,
)
from utils.obmf.gpio_config import (
    BIAS_PULL_DOWN,
    DIRECTION_DISABLED,
    DIRECTION_INPUT,
    DIRECTION_OUTPUT,
    GPIO_DIRECTION,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.obmf.messages import Status, send_request
from utils.stimulus import PadLevel, PadMonitor, PinDriver
from utils.usb.usb import WireInterface


# TS-WIRE-GPIO-005  Get Values returns the level of each pin in order  [Mandatory when present]
# Covers: GPIO-003, GPIO-027
# Needs: usb-host, pin-driver
def test_get_values_returns_the_level_of_each_pin_in_order(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pin_driver: PinDriver, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pin driver sets C and D (fixture `pin_driver`).
    c, d = pins.c, pins.d
    requests = [[c, d], [d, c], [d, c, d, d], [c]]  # Size = 1 + 2 x k, k = 2, 2, 4, 1

    # Steps
    # 1. Drive C and D to every combination of 0 and 1.
    for level_c, level_d in itertools.product((0, 1), repeat=2):
        pin_driver.set_level(c, level_c)
        pin_driver.set_level(d, level_d)
        driven = {c: level_c, d: level_d}

        # 2. For each combination send Get Values for [C, D], [D, C], [D, C, D, D] and C alone.
        for requested in requests:
            response = send_get_values(link, gpio, requested)

            # 3. Read Status, payload length, payload byte 0 and each entry.
            expected_entries = [(pin, driven[pin]) for pin in requested]

            # Checks
            where = f"C={level_c} D={level_d}, request {requested}"
            check.equal("GPIO-003", response.status, Status.SUCCESS, f"Status, {where}")
            check.equal("GPIO-003", entries_of(response), expected_entries, f"entries, {where}")
            check.equal(
                "GPIO-027", len(response.payload), 1 + 2 * len(requested), f"length, {where}"
            )
            check.equal("GPIO-027", response.payload[0], GET_VALUES, f"byte 0, {where}")


# TS-WIRE-GPIO-006  Set Values drives the pad and answers with the command  [Mandatory when present]
# Covers: GPIO-004, GPIO-028
# Needs: usb-host, pad-monitor
def test_set_values_drives_the_pad_and_answers_with_the_command(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pad monitor reads A and B (fixture `pad_monitor`).

    # Steps
    # 1. For output pin A send Set Values with data 1, then 0, then 1. Do the same for B.
    for pin in (pins.a, pins.b):
        for level in (1, 0, 1):
            response = send_set_values(link, gpio, [(pin, level)])

            # 2. After each request read the pad level and the response.
            pad = pad_monitor.level(pin)

            # Checks
            check.equal("GPIO-004", response.status, Status.SUCCESS, f"Set Values {level}: Status")
            check.equal("GPIO-004", pad, PadLevel(level), f"pad of pin {pin} after {level}")
            check.equal("GPIO-028", response.payload, bytes([SET_VALUES]), "Set Values payload")

    # 3. Send Set Interrupt Config (command 3, mode 0) for C and read the response.
    response = send_set_interrupt_config(link, gpio, pins.c, InterruptMode.DISABLED)

    # Checks
    check.equal("GPIO-028", response.status, Status.SUCCESS, "Set Interrupt Config: Status")
    check.equal(
        "GPIO-028", response.payload, bytes([SET_INTERRUPT_CONFIG]), "Set Interrupt Config payload"
    )


# TS-WIRE-GPIO-007  Set Values applies every entry of one request  [Mandatory when present]
# Covers: GPIO-005
# Needs: usb-host, pad-monitor
# The specification does not say how the Device orders or commits the entries of one request. The
# case checks the end state only.
def test_set_values_applies_every_entry_of_one_request(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pad monitor reads A and B (fixture `pad_monitor`).
    a, b = pins.a, pins.b

    # Steps
    # 1. Send Set Values [(A, 1), (B, 1)] (Size = 5). Read both pads.
    first = send_set_values(link, gpio, [(a, 1), (b, 1)])
    pads_after_first = (pad_monitor.level(a), pad_monitor.level(b))

    # 2. Send Set Values [(B, 0), (A, 1)]. Read both pads.
    second = send_set_values(link, gpio, [(b, 0), (a, 1)])
    pads_after_second = (pad_monitor.level(a), pad_monitor.level(b))

    # Checks
    check.equal("GPIO-005", first.status, Status.SUCCESS, "Status of the first request")
    check.equal("GPIO-005", second.status, Status.SUCCESS, "Status of the second request")
    check.equal("GPIO-005", pads_after_first, (PadLevel.HIGH, PadLevel.HIGH), "pads A, B after 1")
    check.equal("GPIO-005", pads_after_second, (PadLevel.HIGH, PadLevel.LOW), "pads A, B after 2")


# TS-WIRE-GPIO-008  Direction decides which pins can be read and written  [Mandatory when present]
# Covers: GPIO-006, GPIO-035
# Needs: usb-host, pin-driver, pad-monitor
# Linux gpiolib can read back an output, so a driver keeps its own copy of the last value
# written (answer 2026-11-18 for Q7).
def test_direction_decides_which_pins_can_be_read_and_written(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    pin_driver: PinDriver,
    pad_monitor: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pin driver sets C and D, the pad monitor reads A and B.
    pin_driver.set_level(pins.c, 0)
    pad_of_c_before = pad_monitor.level(pins.c)

    # Steps
    # 1. Send Set Values with data 0 and then with data 1 for input pin C. Read the pad of C.
    set_low = send_set_values(link, gpio, [(pins.c, 0)])
    set_high = send_set_values(link, gpio, [(pins.c, 1)])
    pad_of_c_after = pad_monitor.level(pins.c)

    # 2. Send Get Values for output pin A.
    get_output = send_get_values(link, gpio, [pins.a])

    # Checks
    check.equal("GPIO-006", set_low.status, GpioStatus.WRONG_DIRECTION, "Set Values 0 on input C")
    check.equal("GPIO-006", set_high.status, GpioStatus.WRONG_DIRECTION, "Set Values 1 on input C")
    check.equal("GPIO-006", pad_of_c_after, pad_of_c_before, "pad of C")
    check.equal("GPIO-035", get_output.status, GpioStatus.WRONG_DIRECTION, "Get Values on output A")
    check.equal("GPIO-035", len(entries_of(get_output)), 0, "entries in the Get Values response")


# TS-WIRE-GPIO-009  Direction change takes effect on apply  [Mandatory when present]
# Covers: GPIO-037
# Needs: usb-host
# Table 77 makes the field read-write; the specification does not say that a direction change
# applies at runtime.  The configuration is restored after the test (fixture `configuration`).
def test_direction_change_takes_effect_on_apply(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Write GPIO_DIRECTION 0x01 (input) for A and 0x00 (output) for C in one configuration.
    #    Set APPLY_CONFIGURATION.
    configuration.set(pins.a, GPIO_DIRECTION, DIRECTION_INPUT)
    configuration.set(pins.c, GPIO_DIRECTION, DIRECTION_OUTPUT)
    configuration.apply()

    # 2. Send Get Values for A, Set Values for A, Set Values for C and Get Values for C, one
    #    request each.
    get_a = send_get_values(link, gpio, [pins.a])
    set_a = send_set_values(link, gpio, [(pins.a, 1)])
    set_c = send_set_values(link, gpio, [(pins.c, 1)])
    get_c = send_get_values(link, gpio, [pins.c])

    # Checks
    check.equal("GPIO-037", get_a.status, Status.SUCCESS, "Get Values A (now an input)")
    check.equal("GPIO-037", set_a.status, GpioStatus.WRONG_DIRECTION, "Set Values A")
    check.equal("GPIO-037", set_c.status, Status.SUCCESS, "Set Values C (now an output)")
    check.equal("GPIO-037", get_c.status, GpioStatus.WRONG_DIRECTION, "Get Values C")


# TS-WIRE-GPIO-010  Data commands on a Disabled pin return 0x42  [Mandatory when present]
# Covers: GPIO-038
# Needs: usb-host, pad-monitor
# Errata 1 issue 2 returns 0x42 for any operation on a Disabled GPIO.  The case reads
# "operation" as the four data commands.  Through a wire, the input of A is pulled down, so a
# pad that is not driven High reads Low.
def test_data_commands_on_a_disabled_pin_return_0x42(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pad monitor reads A and B (fixture `pad_monitor`).

    # Steps
    # 1. Write GPIO_DIRECTION 0x02 (Disabled) for A and apply.
    pad_monitor.prepare_to_sense(configuration, [pins.a], BIAS_PULL_DOWN)
    configuration.set(pins.a, GPIO_DIRECTION, DIRECTION_DISABLED)
    configuration.apply()

    # 2. Send Get Values, Set Values (data 1), Get Interrupt Config and Set Interrupt Config
    #    (mode 3) for A.
    requests = {
        "Get Values": lambda: send_get_values(link, gpio, [pins.a]),
        "Set Values": lambda: send_set_values(link, gpio, [(pins.a, 1)]),
        "Get Interrupt Config": lambda: send_get_interrupt_config(link, gpio, [pins.a]),
        "Set Interrupt Config": lambda: send_set_interrupt_config(
            link, gpio, pins.a, InterruptMode.RISING_EDGE
        ),
    }
    for name, send in requests.items():
        response = send()

        # 3. After each request send Get Values for D and read the pad of A.
        get_d = send_get_values(link, gpio, [pins.d])
        pad_of_a = pad_monitor.level(pins.a)

        # Checks
        check.equal("GPIO-038", response.status, GpioStatus.WRONG_DIRECTION, f"{name} on A")
        check.equal("GPIO-038", get_d.status, Status.SUCCESS, f"Get Values D after {name}")
        check.true("GPIO-038", pad_of_a != PadLevel.HIGH, f"the pad of A is not High after {name}")


# TS-WIRE-GPIO-020  Set Values with reserved data is rejected  [Mandatory when present]
# Covers: GPIO-029
# Needs: usb-host, pad-monitor
# Set Values never requests Hi-Z; only configuration reaches it (answer 2026-11-18 for Q24).
def test_set_values_with_reserved_data_is_rejected(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   The pad monitor reads A and B (fixture `pad_monitor`).
    reserved_data = (2, 3, 4, 7, 8, 15)

    # Steps
    # 1. Send Set Values A = 0. Read the pad of A.
    send_set_values(link, gpio, [(pins.a, 0)])

    # 2. Send Set Values for A with data 2, 3, 4, 7, 8 and 15, one request each.
    statuses = [send_set_values(link, gpio, [(pins.a, data)]).status for data in reserved_data]

    # 3. Read the pad of A.
    pad_of_a = pad_monitor.level(pins.a)

    # Checks
    check.equal(
        "GPIO-029", statuses, [Status.INVALID] * len(reserved_data), "Status of each request"
    )
    check.equal("GPIO-029", pad_of_a, PadLevel.LOW, "pad of A after the last request")


# TS-WIRE-GPIO-021  Unconfigured index returns 0x40  [Mandatory when present]
# Covers: GPIO-030
# Needs: usb-host
def test_unconfigured_index_returns_0x40(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   No entry has the GPIO_INDEX `pins.unconfigured` (0x0123 in the test case).
    unconfigured = pins.unconfigured

    # Steps
    # 1. Send Get Values, Set Values (data 1), Get Interrupt Config and Set Interrupt Config
    #    (mode 1), each for the unconfigured index.
    responses = {
        "Get Values": send_get_values(link, gpio, [unconfigured]),
        "Set Values": send_set_values(link, gpio, [(unconfigured, 1)]),
        "Get Interrupt Config": send_get_interrupt_config(link, gpio, [unconfigured]),
        "Set Interrupt Config": send_set_interrupt_config(
            link, gpio, unconfigured, InterruptMode.LEVEL_LOW
        ),
    }

    # 2. Read Status and payload length of each response.
    for name, response in responses.items():
        # Checks
        check.equal("GPIO-030", response.status, GpioStatus.INDEX_NOT_CONFIGURED, f"{name}: Status")
        check.equal("GPIO-030", len(entries_of(response)), 0, f"{name}: entries")


# TS-WIRE-GPIO-022  GPIO request size limit  [Mandatory when present]
# Covers: GPIO-031
# Needs: usb-host, pin-driver
# Table 4 defines 0x06 and Table 65 the limit; applying them to a GPIO request is an inference.
def test_gpio_request_size_limit(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    # Steps
    # 1. Read MAX_REQUEST_PAYLOAD_SIZE of the GPIO channel (`gpio.max_request`). Let k be
    #    (MAX - 1) / 2 rounded down.
    k = (gpio.max_request - 1) // 2

    # 2. Send Get Values with k entries for C, then with k + 1 entries.
    at_limit = send_get_values(link, gpio, [pins.c] * k)
    over_limit = send_get_values(link, gpio, [pins.c] * (k + 1))

    # 3. Send Get Values for C.
    after = send_get_values(link, gpio, [pins.c])

    # Checks
    check.equal("GPIO-031", at_limit.status, Status.SUCCESS, f"Get Values with {k} entries")
    check.equal("GPIO-031", len(entries_of(at_limit)), k, f"entries in the {k}-entry response")
    check.equal(
        "GPIO-031", over_limit.status, Status.REQUEST_SIZE_NOT_SUPPORTED, f"{k + 1} entries"
    )
    check.equal("GPIO-031", after.status, Status.SUCCESS, "Get Values for C afterwards")


# TS-WIRE-GPIO-023  Mixed valid and unconfigured entries  [Mandatory when present]
# Covers: GPIO-032
# Needs: usb-host, pad-monitor
# Errata 1 issue 2 adds 0x43 and does not say whether the valid entries are applied.  The
# program reads "some failed" as: the valid entry is applied.
def test_mixed_valid_and_unconfigured_entries(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A and B are Low. No entry has the GPIO_INDEX `pins.unconfigured`.
    unconfigured = pins.unconfigured
    send_set_values(link, gpio, [(pins.a, 0), (pins.b, 0)])

    # Steps
    # 1. Send Set Values [(A, 1), (unconfigured, 1)]. Read both pads.
    first = send_set_values(link, gpio, [(pins.a, 1), (unconfigured, 1)])
    pad_of_a = pad_monitor.level(pins.a)

    # 2. Send Set Values [(unconfigured, 1), (B, 1)]. Read both pads.
    second = send_set_values(link, gpio, [(unconfigured, 1), (pins.b, 1)])
    pad_of_b = pad_monitor.level(pins.b)

    # 3. Send a valid Set Values for A.
    valid = send_set_values(link, gpio, [(pins.a, 0)])

    # Checks
    check.equal("GPIO-032", first.status, GpioStatus.SOME_ENTRIES_FAILED, "valid entry first")
    check.equal("GPIO-032", second.status, GpioStatus.SOME_ENTRIES_FAILED, "valid entry last")
    check.equal("GPIO-032", pad_of_a, PadLevel.HIGH, "pad of A after the first request")
    check.equal("GPIO-032", pad_of_b, PadLevel.HIGH, "pad of B after the second request")
    check.equal("GPIO-032", valid.status, Status.SUCCESS, "the valid Set Values")


# TS-WIRE-GPIO-024  Odd-length GPIO request is refused  [Mandatory when present]
# Covers: GPIO-033
# Needs: usb-host, pad-monitor
# The Device returns 0x01 for a size that violates a multiple rule (the specification gives no
# status for it; the suite takes the generic one).
def test_odd_length_gpio_request_is_refused(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A is Low.
    send_set_values(link, gpio, [(pins.a, 0)])

    # Steps
    # 1. Send Set Values with Size = 2 and with Size = 4, the first entry naming A with data 1.
    short = send_request(link, set_values_request_of_size(gpio, 2, (pins.a, 1)))
    long = send_request(link, set_values_request_of_size(gpio, 4, (pins.a, 1)))

    # 2. Read the pad of A.
    pad_of_a = pad_monitor.level(pins.a)

    # 3. Send a valid Get Values for C.
    get_c = send_get_values(link, gpio, [pins.c])

    # Checks
    check.equal("GPIO-033", short.status, Status.INVALID, "Status with Size = 2")
    check.equal("GPIO-033", long.status, Status.INVALID, "Status with Size = 4")
    check.equal("GPIO-033", pad_of_a, PadLevel.LOW, "pad of A")
    check.equal("GPIO-033", get_c.status, Status.SUCCESS, "Get Values for C afterwards")


# TS-WIRE-GPIO-034  Reserved GPIO commands are refused  [Recommended]
# Covers: GPIO-034
# Needs: usb-host
def test_reserved_gpio_commands_are_refused(
    link: WireInterface, gpio: GpioChannel, pins: PinRoles, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).

    for command in (6, 7, 128, 255):
        # Steps
        # 1. Send a request with a reserved command, followed by one entry.
        reserved = send_command(link, gpio, command, [(pins.c, 0)])

        # 2. After each send a valid Get Values for C.
        get_c = send_get_values(link, gpio, [pins.c])

        # Checks
        check.equal("GPIO-034", reserved.status, Status.INVALID, f"command {command}: Status")
        check.equal("GPIO-034", get_c.status, Status.SUCCESS, f"Get Values after {command}")
