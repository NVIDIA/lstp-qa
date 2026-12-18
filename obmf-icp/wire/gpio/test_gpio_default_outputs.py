# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, GPIO channel: default outputs, Hi-Z, persistence, and what a reset does to them.

Test spec: TS-WIRE-GPIO-011, 012, 015, 026, 027, 028, 038, 039, 045.

The cases that say "committed" store the output pin's configuration in the Device's non-volatile
memory.  **A commit cannot be undone**, so those tests carry `manufacturing_lock_allowed`
(the simulator, or a bench run with `--allow-manufacturing-lock`) and `unlocked_device`.
A "device reset" is any event that causes USB re-enumeration (the specification does not define
the term; this is the suite's reading): the tests use a USB port reset and a power cycle.

The cases that need equipment are in ``manual/gpio/test_gpio_default_outputs.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import enable_channel
from utils.obmf.configuration import reset_channel_and_time
from utils.obmf.discovery import power_cycle
from utils.obmf.gpio import GpioChannel
from utils.obmf.gpio_commands import (
    STATUS_OUTPUT_PERSIST_ACTIVE,
    clear_gpio_status,
    read_gpio_status,
    send_get_values,
    send_set_values,
)
from utils.obmf.gpio_config import (
    BIAS_PULL_DOWN,
    BIAS_PULL_UP,
    DEFAULT_HI_Z,
    DEFAULT_HIGH,
    DEFAULT_LOW,
    DRIVE_OPEN_DRAIN,
    DRIVE_OPEN_SOURCE,
    DRIVE_PUSH_PULL,
    GPIO_DEFAULT_OUTPUT,
    GPIO_OUTPUT_DRIVE_CONFIG,
    GPIO_OUTPUT_PERSIST_STATE,
    GpioConfiguration,
)
from utils.obmf.gpio_pins import PinRoles
from utils.obmf.messages import Status
from utils.obmf.registers import reset_device
from utils.stimulus import PadLevel, PadMonitor, PowerSwitch, pad_state
from utils.usb.usb import WireInterface


def commit_output(
    configuration: GpioConfiguration, pin: int, default_output: int, persist: int
) -> None:
    """Give an output pin its default output and persist state, apply, and commit (Setup)."""
    configuration.set(pin, GPIO_DEFAULT_OUTPUT, default_output)
    configuration.set(pin, GPIO_OUTPUT_PERSIST_STATE, persist)
    configuration.apply()
    configuration.commit()


# TS-WIRE-GPIO-011  Default output is driven when the configuration is applied  [Mandatory when present]  # noqa: E501
# Covers: GPIO-007
# Needs: usb-host, pad-monitor
def test_default_output_is_driven_when_the_configuration_is_applied(
    pins: PinRoles, configuration: GpioConfiguration, pad_monitor: PadMonitor, check: Checks
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Both outputs are push-pull.  The shipped configuration is restored after the test.

    # Steps
    # 1. Write GPIO_DEFAULT_OUTPUT = 0x01 for A and 0x00 for B. Set APPLY_CONFIGURATION.
    configuration.set(pins.a, GPIO_DEFAULT_OUTPUT, DEFAULT_HIGH)
    configuration.set(pins.b, GPIO_DEFAULT_OUTPUT, DEFAULT_LOW)
    configuration.apply()

    # 2. Read CHANNEL_STATUS and both pad levels.
    valid = configuration.configuration_valid()
    pad_of_a = pad_monitor.level(pins.a)
    pad_of_b = pad_monitor.level(pins.b)

    # Checks
    check.true("GPIO-007", valid, "CONFIGURATION_VALID after the apply")
    check.equal("GPIO-007", pad_of_a, PadLevel.HIGH, "pad of A")
    check.equal("GPIO-007", pad_of_b, PadLevel.LOW, "pad of B")


# TS-WIRE-GPIO-012  Default output after a device reset  [Mandatory when present]
# Covers: GPIO-041
# Needs: usb-host, pad-monitor, power-cycle
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_default_output_after_a_device_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    power_switch: PowerSwitch,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A has GPIO_DEFAULT_OUTPUT High and GPIO_OUTPUT_PERSIST_STATE 0, committed.
    commit_output(configuration, pins.a, DEFAULT_HIGH, persist=0)
    resets = {
        "port reset": lambda: reset_device(link),
        "power cycle": lambda: power_cycle(link, power_switch),
    }

    for name, reset in resets.items():
        # Steps
        # 1. Send Set Values A = Low. Read the pad of A.
        send_set_values(link, gpio, [(pins.a, 0)])
        assert pad_monitor.level(pins.a) == PadLevel.LOW, "Set Values A = Low left the pad High"

        # 2. Reset the Device. Wait for re-enumeration and read the pad of A.
        reset()
        pad_after_reset = pad_monitor.level(pins.a)

        # 3. Repeat the three steps with a power cycle instead of the port reset.

        # Checks
        check.equal("GPIO-041", pad_after_reset, PadLevel.HIGH, f"pad of A after the {name}")


# TS-WIRE-GPIO-015  Persistent-output status bit  [Mandatory when present]
# Covers: GPIO-017
# Needs: usb-host
def test_persistent_output_status_bit(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Output pin A has GPIO_OUTPUT_PERSIST_STATE 1, output pin B has 0.
    configuration.set(pins.a, GPIO_OUTPUT_PERSIST_STATE, 1)
    configuration.set(pins.b, GPIO_OUTPUT_PERSIST_STATE, 0)
    configuration.apply()

    # Steps
    # 1. Read GPIO_STATUS. Send Set Values B = 1 and read GPIO_STATUS.
    at_start = read_gpio_status(link, gpio)
    send_set_values(link, gpio, [(pins.b, 1)])
    after_non_persistent = read_gpio_status(link, gpio)

    # 2. Send Set Values A = 0 and read GPIO_STATUS.
    send_set_values(link, gpio, [(pins.a, 0)])
    after_persistent = read_gpio_status(link, gpio)

    # 3. Write GPIO_CONTROL = 0x01 (CLEAR_STATUS) and read GPIO_STATUS.
    clear_gpio_status(link, gpio)
    after_clear = read_gpio_status(link, gpio)

    # Checks
    # Bit 2 is OUTPUT_PERSIST_ACTIVE.  Table 67 gives no rule for CLEAR_STATUS on it; the case
    # expects it to stay 1.
    bit = STATUS_OUTPUT_PERSIST_ACTIVE
    check.equal("GPIO-017", at_start & bit, 0, "bit 2 at the start")
    check.equal("GPIO-017", after_non_persistent & bit, 0, "bit 2 after Set Values on B")
    check.equal("GPIO-017", bool(after_persistent & bit), True, "bit 2 after Set Values on A")
    check.equal("GPIO-017", bool(after_clear & bit), True, "bit 2 after CLEAR_STATUS")


# TS-WIRE-GPIO-026  Hi-Z default output after apply  [Mandatory when present]
# Covers: GPIO-040
# Needs: usb-host, pad-monitor
# Gate: the Device accepts GPIO_DEFAULT_OUTPUT 0x02 (Option: Hi-Z default supported).
# The errata add the value without a capability bit.  Set Values never requests Hi-Z.
# Through a wire the pad is read twice, with the input pulled up and pulled
# down: a pad that nothing drives follows the pull (see ``pad_state``).
@pytest.mark.requires("hi_z_default")
def test_hi_z_default_output_after_apply(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   Three output pins have the drive types push-pull, open drain and open source.  A Device
    #   with fewer outputs uses the ones it has.
    drive_types = (DRIVE_PUSH_PULL, DRIVE_OPEN_DRAIN, DRIVE_OPEN_SOURCE)
    outputs = pins.outputs[: len(drive_types)]
    # An open-drain output releases its pad to drive High, so that pad is undriven by design.
    pad_after_high = {
        DRIVE_PUSH_PULL: PadLevel.HIGH,
        DRIVE_OPEN_DRAIN: PadLevel.UNDRIVEN,
        DRIVE_OPEN_SOURCE: PadLevel.HIGH,
    }
    expected_after_set_values = [pad_after_high[drive_type] for drive_type in drive_types]
    readings_after_apply = []  # one list of pad levels for each bias
    readings_after_set_values = []
    valid = True

    for bias in (BIAS_PULL_UP, BIAS_PULL_DOWN):
        # Steps
        # 1. For each of the three pins write GPIO_DEFAULT_OUTPUT = 0x02. Set APPLY_CONFIGURATION.
        pad_monitor.prepare_to_sense(configuration, outputs, bias)
        for pin, drive_type in zip(outputs, drive_types):
            configuration.set(pin, GPIO_OUTPUT_DRIVE_CONFIG, drive_type)
            configuration.set(pin, GPIO_DEFAULT_OUTPUT, DEFAULT_HI_Z)
        configuration.apply()

        # 2. Read CHANNEL_STATUS and the pad of each pin.
        valid = valid and configuration.configuration_valid()
        readings_after_apply.append([pad_monitor.level(pin) for pin in outputs])

        # 3. Send Set Values High for each pin and read its pad again.
        levels = []
        for pin in outputs:
            send_set_values(link, gpio, [(pin, 1)])
            levels.append(pad_monitor.level(pin))
        readings_after_set_values.append(levels)

        # 4. Repeat the three steps with the wired input of each pin pulled the other way.
        #    (A logic analyser needs one round: its two readings are the same.)

    pads_after_apply = [pad_state(pair) for pair in zip(*readings_after_apply)]
    pads_after_set_values = [pad_state(pair) for pair in zip(*readings_after_set_values)]

    # Checks
    check.true("GPIO-040", valid, "CONFIGURATION_VALID after the apply")
    check.equal("GPIO-040", pads_after_apply, [PadLevel.UNDRIVEN] * len(outputs), "pads, apply")
    check.equal(
        "GPIO-040",
        pads_after_set_values,
        expected_after_set_values[: len(outputs)],
        "pads after Set Values High (push-pull, open drain, open source)",
    )


# TS-WIRE-GPIO-027  Hi-Z default with a persistent output after reset  [Mandatory when present]
# Covers: GPIO-042
# Needs: usb-host, pad-monitor
# Gate: the Device accepts GPIO_DEFAULT_OUTPUT 0x02 (Option: Hi-Z default supported).
# Answer 2026-11-18 for Q24: a persisted value beats a Hi-Z default after reset.
@pytest.mark.requires("hi_z_default", "manufacturing_lock_allowed", "unlocked_device")
def test_hi_z_default_with_a_persistent_output_after_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A has GPIO_DEFAULT_OUTPUT 0x02 and GPIO_OUTPUT_PERSIST_STATE 1, committed.
    commit_output(configuration, pins.a, DEFAULT_HI_Z, persist=1)

    # Steps
    # 1. Send Set Values A = High. Read the pad of A.
    send_set_values(link, gpio, [(pins.a, 1)])
    assert pad_monitor.level(pins.a) == PadLevel.HIGH, "Set Values A = High left the pad Low"

    # 2. Reset the Device with a USB port reset. Wait for re-enumeration.
    reset_device(link)
    enable_channel(link, gpio)

    # 3. Read the pad of A. Send Get Values for C.
    pad_after_reset = pad_monitor.level(pins.a)
    get_c = send_get_values(link, gpio, [pins.c])

    # Checks
    check.equal("GPIO-042", pad_after_reset, PadLevel.HIGH, "pad of A after the reset")
    check.equal("GPIO-042", get_c.status, Status.SUCCESS, "Get Values for C afterwards")


# TS-WIRE-GPIO-028  Hi-Z default after a device reset  [Mandatory when present]
# Covers: GPIO-054
# Needs: usb-host, pad-monitor, power-cycle
# Gate: the Device accepts GPIO_DEFAULT_OUTPUT 0x02 (Option: Hi-Z default supported).
# A Z pad cannot be seen through gpioget or gpioinfo, so this row has no driver case.  A reset
# gives the wired input back its shipped bias, so a wire cannot say Z from Low: the case checks
# that the pad is no longer High, which is what a pad left at the level Set Values gave it
# would show.  A logic analyser would show Z itself.
@pytest.mark.requires("hi_z_default", "manufacturing_lock_allowed", "unlocked_device")
def test_hi_z_default_after_a_device_reset(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    power_switch: PowerSwitch,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A has GPIO_DEFAULT_OUTPUT 0x02 and GPIO_OUTPUT_PERSIST_STATE 0, committed.
    commit_output(configuration, pins.a, DEFAULT_HI_Z, persist=0)
    resets = {
        "port reset": lambda: reset_device(link),
        "power cycle": lambda: power_cycle(link, power_switch),
    }

    for name, reset in resets.items():
        # Steps
        # 1. Send Set Values A = High. Read the pad of A.
        send_set_values(link, gpio, [(pins.a, 1)])
        assert pad_monitor.level(pins.a) == PadLevel.HIGH, "Set Values A = High left the pad Low"

        # 2. Reset the Device. Wait for re-enumeration and read the pad of A.
        reset()
        pad_after_reset = pad_monitor.level(pins.a)

        # 3. Repeat the three steps with a power cycle instead of the port reset.

        # Checks
        check.true(
            "GPIO-054", pad_after_reset != PadLevel.HIGH, f"pad of A is not High after the {name}"
        )


# TS-WIRE-GPIO-038  Channel reset restores the default output  [Recommended]
# Covers: GPIO-052
# Needs: usb-host, pad-monitor
# Errata 1 issue 8: a channel reset reapplies the channel configuration from its persistent
# values.  Wire only: Linux tools cannot reset one channel.
@pytest.mark.requires("manufacturing_lock_allowed", "unlocked_device")
def test_channel_reset_restores_the_default_output(
    link: WireInterface,
    gpio: GpioChannel,
    pins: PinRoles,
    configuration: GpioConfiguration,
    pad_monitor: PadMonitor,
    check: Checks,
) -> None:
    # Setup
    #   A GPIO channel is enabled with a valid configuration (fixtures `gpio` and `pins`).
    #   A has GPIO_DEFAULT_OUTPUT High and GPIO_OUTPUT_PERSIST_STATE 0, committed.
    commit_output(configuration, pins.a, DEFAULT_HIGH, persist=0)

    # Steps
    # 1. Send Set Values A = Low. Read the pad of A.
    send_set_values(link, gpio, [(pins.a, 0)])
    assert pad_monitor.level(pins.a) == PadLevel.LOW, "Set Values A = Low left the pad High"

    # 2. Write CHANNEL_CONTROL = 0x03 and wait for CHANNEL_RESET_DONE.
    reset_channel_and_time(link, gpio)

    # 3. Read the pad of A.
    pad_after_reset = pad_monitor.level(pins.a)

    # Checks
    check.equal("GPIO-052", pad_after_reset, PadLevel.HIGH, "pad of A after CHANNEL_RESET_DONE")
