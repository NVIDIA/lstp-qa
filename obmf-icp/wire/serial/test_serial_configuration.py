# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, Serial channel: what the configuration accepts, refuses and reads back.

Test spec: TS-WIRE-SER-001, 004, 012.

What the UART accepts comes from the device config (``baud_rates``, ``data_bits``,
``stop_bits``, ``parity``, ``flow_control``), so each test walks those lists
(``utils/obmf/serial_settings.py``).  Data bits other than 8 and stop bits other than 1 and 2 are
never written: Table 78 gives no encoding for them (Q37).
"""

from __future__ import annotations

from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.channel0 import read_config_size
from utils.obmf.configuration import (
    read_channel_state,
    read_configuration,
    request_error_clear,
    serial_configuration,
    write_and_apply_configuration,
)
from utils.obmf.serial import SerialChannel
from utils.obmf.serial_settings import base_setting, settings_that_are_not_listed, settings_to_walk
from utils.usb.usb import WireInterface

SERIAL_CONFIG_SIZE = 7  # Table 78
RESERVED_PARITY = (5, 15)  # UART_LINE_CONTROL bits 3:0
RESERVED_FLOW_CONTROL = (4, 15)  # UART_LINE_CONTROL bits 7:4
UNDEFINED_FIELD = 255  # no encoding of data bits or stop bits can make 255 valid


# TS-WIRE-SER-001  Serial configuration read-back  [Mandatory when present]
# Covers: SER-001, SER-029
# Needs: usb-host
def test_serial_configuration_read_back(
    link: WireInterface, serial: SerialChannel, uart: UartSettings, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).

    # Steps
    # 1. Change one field at a time to every listed parity, every listed flow control and
    #    2 stop bits when listed.  Write and apply after each.
    # 2. Do the same for 9600, 19200, 57600 and 230400 baud where the listed rates cover them,
    #    and for the lowest and the highest listed rate.
    # 3. After each apply read CHANNEL_STATUS and the 7 configuration bytes.
    for setting in settings_to_walk(uart):
        write_and_apply_configuration(link, serial, setting.data)
        state = read_channel_state(link, serial)
        configuration = read_configuration(link, serial)

        check.equal(
            "SER-001",
            (state.configuration_valid, state.error),
            (True, False),
            f"(CONFIGURATION_VALID, CHANNEL_ERROR_INDICATOR) after applying {setting.label}",
        )
        check.equal(
            "SER-001",
            configuration,
            setting.data,
            f"the 7 configuration bytes read after applying {setting.label}",
        )

    # 4. Read CONFIG_SIZE.
    config_size = read_config_size(link, serial)

    # Checks
    check.equal("SER-029", config_size, SERIAL_CONFIG_SIZE, "CONFIG_SIZE of the Serial channel")


# TS-WIRE-SER-004  Unsupported settings refuse apply  [Mandatory when present]
# Covers: SER-003, SER-014
# Needs: usb-host
# A field that lists every defined value has nothing to refuse and is skipped.
def test_unsupported_settings_refuse_apply(
    link: WireInterface, serial: SerialChannel, uart: UartSettings, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).

    # Steps
    # 1. Write each defined value that is not listed in turn (parity, flow control, 2 stop
    #    bits), all other fields at a listed value.  Apply.  Read CHANNEL_STATUS.
    # 2. Write the rate one below the lowest listed rate, then the rate one above the highest.
    #    Apply after each.  Read CHANNEL_STATUS.
    refused_unlisted = []
    for setting in settings_that_are_not_listed(uart):
        write_and_apply_configuration(link, serial, setting.data)
        refused_unlisted.append((setting.label, read_channel_state(link, serial)))
        request_error_clear(link, serial)

    # 3. Write UART_SPEED_HZ = 0, apply, read CHANNEL_STATUS.  Repeat with 0xFFFFFFFF.
    refused_speed = []
    for speed_hz in (0, 0xFFFFFFFF):
        write_and_apply_configuration(link, serial, serial_configuration(speed_hz))
        refused_speed.append((speed_hz, read_channel_state(link, serial)))
        request_error_clear(link, serial)

    # 4. Write a listed configuration and apply.
    write_and_apply_configuration(link, serial, base_setting(uart).data)
    state_after_listed = read_channel_state(link, serial)

    # Checks
    for label, state in refused_unlisted:
        check.equal("SER-003", state.configuration_valid, False, f"CONFIGURATION_VALID for {label}")
    check.equal(
        "SER-003",
        state_after_listed.configuration_valid,
        True,
        "CONFIGURATION_VALID after the listed configuration",
    )
    for speed_hz, state in refused_speed:
        check.equal(
            "SER-014",
            (state.configuration_valid, state.error),
            (False, True),
            f"(CONFIGURATION_VALID, CHANNEL_ERROR_INDICATOR) after UART_SPEED_HZ = {speed_hz:#x}",
        )


# TS-WIRE-SER-012  Reserved parity and flow-control values  [Recommended]
# Covers: SER-015, SER-016
# Needs: usb-host
def test_reserved_parity_and_flow_control_values(
    link: WireInterface, serial: SerialChannel, uart: UartSettings, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    base_baud = int.from_bytes(base_setting(uart).data[:4], "little")

    # Steps
    # 1. In separate attempts write UART_PARITY = 5 and 15, then UART_FLOW_CONTROL = 4 and 15.
    #    Apply after each.  Read CHANNEL_STATUS.
    line_controls = [parity for parity in RESERVED_PARITY]
    line_controls += [flow << 4 for flow in RESERVED_FLOW_CONTROL]
    reserved_line_control = {}
    for line_control in line_controls:
        data = serial_configuration(base_baud, line_control=line_control)
        write_and_apply_configuration(link, serial, data)
        reserved_line_control[line_control] = read_channel_state(link, serial)
        request_error_clear(link, serial)

    # 2. In separate attempts write UART_DATA_BITS = 255 and UART_STOP_BITS = 255, the other
    #    field at a supported value.  Apply after each.
    undefined_field = {}
    for name, data in (
        ("UART_DATA_BITS", serial_configuration(base_baud, data_bits=UNDEFINED_FIELD)),
        ("UART_STOP_BITS", serial_configuration(base_baud, stop_bits=UNDEFINED_FIELD)),
    ):
        write_and_apply_configuration(link, serial, data)
        undefined_field[name] = read_channel_state(link, serial)
        request_error_clear(link, serial)

    # Checks
    for line_control, state in reserved_line_control.items():
        check.equal(
            "SER-015",
            state.configuration_valid,
            False,
            f"CONFIGURATION_VALID after UART_LINE_CONTROL = {line_control:#04x}",
        )
    for name, state in undefined_field.items():
        check.equal(
            "SER-016",
            state.configuration_valid,
            False,
            f"CONFIGURATION_VALID after {name} = {UNDEFINED_FIELD}",
        )
