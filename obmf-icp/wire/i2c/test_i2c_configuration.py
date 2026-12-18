# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, I2C Controller channel: configuration data, capability bits and the control register.

Test spec: TS-WIRE-I2CC-001, 002, 003, 004, 005, 006, 027, 032, 043, 047, 048.

The configuration data is 7 bytes (OBMF-ICP 1.0.0 Table 79 with Errata 1 issue 9): speed code,
options (read-only), glitch filter width, SCL and SDA low timeout, arbitration retries.
``configure_i2c`` writes the fields a test names, keeps the others, and applies.

The cases that need equipment are in ``manual/i2c/test_i2c_configuration.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_i2c import I2cSettings
from utils.obmf.channel0 import ChannelType, read_channel_list, read_config_size
from utils.obmf.configuration import read_channel_state
from utils.obmf.discovery import power_cycle
from utils.obmf.i2c import I2cControllerChannel
from utils.obmf.i2c_registers import (
    OPTION_HOST_NOTIFY,
    configure_i2c,
    read_i2c_configuration,
    read_options,
)
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

HEALTH_REFUSED = (3, 15)  # HEALTH_STATUS after a configuration the channel cannot use


# TS-WIRE-I2CC-001  Configuration size is 7 bytes  [Mandatory when present]
# Covers: I2CC-029
# Needs: usb-host
def test_configuration_size_is_7_bytes(
    link: WireInterface, i2c: I2cControllerChannel, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Steps
    # 1. Read CONFIG_SIZE (4 bytes of the channel header) of each I2C Controller channel.
    channels = [c for c in read_channel_list(link) if c.type == ChannelType.I2C_CONTROLLER]
    config_sizes = {c.name: read_config_size(link, c) for c in channels}

    # Checks
    for name, config_size in config_sizes.items():
        check.equal("I2CC-029", config_size, 7, f"CONFIG_SIZE of {name}")


# TS-WIRE-I2CC-003  Unsupported speed code is refused  [Mandatory when present]
# Covers: I2CC-071
# Needs: usb-host
def test_unsupported_speed_code_is_refused(
    link: WireInterface, i2c: I2cControllerChannel, i2c_settings: I2cSettings, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).
    #   The simulator hub lists 100, 400 and 1000 kHz, so code 3 (3.4 MHz) is the unsupported one.
    if not i2c_settings.unsupported_speed_codes:
        pytest.skip("the device config lists every speed code from 0 to 3")

    for code in i2c_settings.unsupported_speed_codes:
        # Steps
        # 1. For each speed code 0 to 3 that the device config does not list:
        #    write it to CONFIGURATION_DATA offset 0x00 and set APPLY_CONFIGURATION.
        #    Read CHANNEL_STATUS.
        configure_i2c(link, i2c, speed_code=code)
        refused = read_channel_state(link, i2c)

        # Checks
        check.true(
            "I2CC-071", not refused.configuration_valid, f"CONFIGURATION_VALID 0, code {code}"
        )
        check.true("I2CC-071", refused.error, f"CHANNEL_ERROR_INDICATOR 1, code {code}")

    # 2. Write the default speed and apply. Read CHANNEL_STATUS.
    configure_i2c(link, i2c, speed_code=i2c_settings.default_speed_code)
    accepted = read_channel_state(link, i2c)

    # Checks
    check.true(
        "I2CC-071", accepted.configuration_valid, "CONFIGURATION_VALID after the default speed"
    )


# TS-WIRE-I2CC-004  Capability bits are truthful  [Mandatory when present]
# Covers: I2CC-016
# Needs: usb-host
def test_capability_bits_are_truthful(
    link: WireInterface, i2c: I2cControllerChannel, i2c_settings: I2cSettings, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Steps
    # 1. Read I2C_CONTROLLER_OPTIONS (CONFIGURATION_DATA offset 0x01).
    options = read_options(link, i2c)

    # 2. For each of bits 0, 1 and 2 that reads 1, run the case of the feature.
    #    Those are the cases of Bus recovery (034), Automatic bus recovery (038) and Manual bus
    #    override (040); each of them is gated by the same device config option, so a bit that
    #    reads 1 and a feature that fails shows up as a failure of that case.

    # Checks
    check.equal("I2CC-016", options, i2c_settings.options_byte, "I2C_CONTROLLER_OPTIONS")


# TS-WIRE-I2CC-027  Timeout and retry fields round trip  [Mandatory when present]
# Covers: I2CC-032
# Needs: usb-host
@pytest.mark.requires("bus_timeouts")
def test_timeout_and_retry_fields_round_trip(
    link: WireInterface, i2c: I2cControllerChannel, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Steps
    # 1. Write 0A 14 03 to CONFIGURATION_DATA offset 0x04
    #    (SCL timeout 10 ms, SDA timeout 20 ms, 3 retries) and set APPLY_CONFIGURATION.
    configure_i2c(link, i2c, scl_timeout_ms=10, sda_timeout_ms=20, arbitration_retries=3)

    # 2. Read CHANNEL_STATUS and offsets 0x04 to 0x06.
    state = read_channel_state(link, i2c)
    configuration = read_i2c_configuration(link, i2c)

    # Checks
    check.true(
        "I2CC-032",
        state.configuration_valid,
        f"CONFIGURATION_VALID (CHANNEL_ERROR_INDICATOR {int(state.error)}, "
        f"HEALTH_STATUS {state.health}): the configuration was refused",
    )
    fields = (
        configuration.scl_timeout_ms,
        configuration.sda_timeout_ms,
        configuration.arbitration_retries,
    )
    check.equal("I2CC-032", fields, (10, 20, 3), "SCL timeout, SDA timeout and retries")


# TS-WIRE-I2CC-032  Glitch filter width round trip  [Mandatory when present]
# Covers: I2CC-031
# Needs: usb-host
@pytest.mark.requires("glitch_filter")
def test_glitch_filter_width_round_trip(
    link: WireInterface, i2c: I2cControllerChannel, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Steps
    # 1. Write 02 01 (0x0102 = 258 ns, little-endian) to CONFIGURATION_DATA offset 0x02
    #    and set APPLY_CONFIGURATION.
    configure_i2c(link, i2c, glitch_filter_ns=0x0102)

    # 2. Read CHANNEL_STATUS and offsets 0x02 and 0x03.
    state = read_channel_state(link, i2c)
    width = read_i2c_configuration(link, i2c).glitch_filter_ns

    # Checks
    check.true(
        "I2CC-031",
        state.configuration_valid,
        f"CONFIGURATION_VALID (CHANNEL_ERROR_INDICATOR {int(state.error)}, "
        f"HEALTH_STATUS {state.health}): the configuration was refused",
    )
    check.equal("I2CC-031", width, 0x0102, "GLITCH_FILTER_WIDTH_NS")


# TS-WIRE-I2CC-043  Host Notify capability bit  [Mandatory when present]
# Covers: I2CC-065
# Needs: usb-host
@pytest.mark.requires("host_notify")
def test_host_notify_capability_bit(
    link: WireInterface, i2c: I2cControllerChannel, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Steps
    # 1. Read I2C_CONTROLLER_OPTIONS (CONFIGURATION_DATA offset 0x01) before any write.
    options = read_options(link, i2c)

    # Checks
    check.true("I2CC-065", bool(options & OPTION_HOST_NOTIFY), "bit 3 of I2C_CONTROLLER_OPTIONS")


# TS-WIRE-I2CC-047  Reserved speed codes are rejected  [Recommended]
# Covers: I2CC-021
# Needs: usb-host
def test_reserved_speed_codes_are_rejected(
    link: WireInterface, i2c: I2cControllerChannel, i2c_settings: I2cSettings, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Errata 1 issue 9 reserves codes 4–255, including the top half of the byte.
    for code in (4, 127, 128, 255):
        # Steps
        # 1. Write 4, 127, 128 and 255 in turn to CONFIGURATION_DATA offset 0x00 and set
        #    APPLY_CONFIGURATION each time. Read CHANNEL_STATUS after each.
        configure_i2c(link, i2c, speed_code=code)
        refused = read_channel_state(link, i2c)

        # Checks
        check.true(
            "I2CC-021", not refused.configuration_valid, f"CONFIGURATION_VALID 0, code {code}"
        )
        check.true("I2CC-021", refused.error, f"CHANNEL_ERROR_INDICATOR 1, code {code}")
        check.one_of("I2CC-021", refused.health, HEALTH_REFUSED, f"HEALTH_STATUS, code {code}")

    # 2. Write 1 and apply. Read CHANNEL_STATUS.
    #    (Speed code 1 is 400 kHz; a Device that lists no 400 kHz gets its default speed.)
    valid_code = 1 if 1 in i2c_settings.speed_codes else i2c_settings.default_speed_code
    configure_i2c(link, i2c, speed_code=valid_code)
    accepted = read_channel_state(link, i2c)

    # Checks
    check.true("I2CC-021", accepted.configuration_valid, f"CONFIGURATION_VALID, code {valid_code}")


# TS-WIRE-I2CC-048  Filter, timeout and retry fields default to 0  [Recommended]
# Covers: I2CC-030
# Needs: usb-host, power-cycle
def test_filter_timeout_and_retry_fields_default_to_0(
    link: WireInterface, i2c: I2cControllerChannel, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   An I2C Controller channel is enabled with a valid configuration (fixture `i2c`).

    # Steps
    # 1. Power-cycle the Device.
    power_cycle(link, power_switch)

    # 2. Read CONFIGURATION_DATA offsets 0x02 to 0x06 before any configuration write.
    configuration = read_i2c_configuration(link, i2c)
    fields = (
        configuration.glitch_filter_ns,
        configuration.scl_timeout_ms,
        configuration.sda_timeout_ms,
        configuration.arbitration_retries,
    )

    # Checks
    check.equal(
        "I2CC-030", fields, (0, 0, 0, 0), "glitch filter, SCL timeout, SDA timeout, retries"
    )
