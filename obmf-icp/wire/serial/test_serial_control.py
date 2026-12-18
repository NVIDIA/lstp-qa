# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, Serial channel: SERIAL_CONTROL and SERIAL_STATUS, line override, vendor document.

Test spec: TS-WIRE-SER-010, 011, 015, 018.

SERIAL_CONTROL (CHANNEL_SPECIFIC_CONTROL at 0x19, Errata 1 issue 8):
bit 0 RX_STATE, bit 1 TX_STATE, bit 2 RX_OVERRIDE_ENABLE, bit 3 TX_OVERRIDE_ENABLE, bits 7:4
reserved.  SERIAL_STATUS (CHANNEL_SPECIFIC_STATUS at 0x18) reads 0x00.
Line override needs a peer that can sample the lines, and skips on the simulator.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import ERRATA1_HEADER, read_register, write_register
from utils.obmf.serial import SerialChannel
from utils.obmf.serial_line import UartLine
from utils.usb.usb import WireInterface
from utils.vendor import VendorDesign

RX_STATE, TX_STATE, RX_OVERRIDE, TX_OVERRIDE = 0x01, 0x02, 0x04, 0x08
CONTROL_VALUES = (0x00, 0x05, 0x0A, 0x0F, 0x03)  # TS-WIRE-SER-010 step 1
RESERVED_CONTROL_BITS = 0xF0


def write_control(link: WireInterface, serial: SerialChannel, value: int) -> None:
    """Write SERIAL_CONTROL."""
    write_register(link, serial.base + ERRATA1_HEADER.specific_control, bytes([value]))


def read_control(link: WireInterface, serial: SerialChannel) -> int:
    """Read SERIAL_CONTROL."""
    return read_register(link, serial.base + ERRATA1_HEADER.specific_control, 1)[0]


def read_status(link: WireInterface, serial: SerialChannel) -> int:
    """Read SERIAL_STATUS."""
    return read_register(link, serial.base + ERRATA1_HEADER.specific_status, 1)[0]


# TS-WIRE-SER-010  Serial control and status registers  [Mandatory when present]
# Covers: SER-026, SER-027
# Needs: usb-host
@pytest.mark.usefixtures("line_control_restored")
def test_serial_control_and_status_registers(
    link: WireInterface, serial: SerialChannel, uart_line: UartLine, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   SERIAL_CONTROL is written back to 0x00 afterwards (fixture `line_control_restored`).

    # Steps
    # 1. Write SERIAL_CONTROL = 0x00, 0x05, 0x0A, 0x0F and 0x03 in turn.  Read it after each
    #    write.
    read_back = {}
    for value in CONTROL_VALUES:
        write_control(link, serial, value)
        read_back[value] = read_control(link, serial)

    # 2. Write 0x0F.  Read SERIAL_STATUS and SERIAL_CONTROL.  Send a transmit request.  Read both
    #    again.
    write_control(link, serial, 0x0F)
    status_before, control_before = read_status(link, serial), read_control(link, serial)
    uart_line.transmit(b"A")
    status_after, control_after = read_status(link, serial), read_control(link, serial)

    # Checks
    for value, bits_read in read_back.items():
        check.equal(
            "SER-026", bits_read & 0x0F, value, f"SERIAL_CONTROL bits 3:0 after {value:#04x}"
        )
    check.equal("SER-027", status_before, 0x00, "SERIAL_STATUS before the transmit request")
    check.equal("SER-027", status_after, 0x00, "SERIAL_STATUS after the transmit request")
    check.equal(
        "SER-027", control_before & RESERVED_CONTROL_BITS, 0, "SERIAL_CONTROL bits 7:4 before"
    )
    check.equal(
        "SER-027", control_after & RESERVED_CONTROL_BITS, 0, "SERIAL_CONTROL bits 7:4 after"
    )


# TS-WIRE-SER-011  Override disabled restores operation  [Mandatory when present]
# Covers: SER-025
# Needs: usb-host, uart-peer
# Gate: the Device offers line override (`line_override`).
@pytest.mark.requires("line_override")
@pytest.mark.usefixtures("line_control_restored")
def test_override_disabled_restores_operation(
    link: WireInterface, serial: SerialChannel, uart_line: UartLine, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   The Device offers line override (`line_override`).
    sent, injected = b"abcde", b"wxyz"

    # Steps
    # 1. Write SERIAL_CONTROL = 0x0F (both overrides enabled, both states 1).  Then write 0x03
    #    (overrides disabled).
    write_control(link, serial, RX_STATE | TX_STATE | RX_OVERRIDE | TX_OVERRIDE)
    write_control(link, serial, RX_STATE | TX_STATE)

    # 2. Send a Serial request of 5 characters.  Inject 4 characters on RX.
    uart_line.transmit(sent)
    uart_line.inject(injected)
    received = uart_line.collect()

    # Checks
    check.equal("SER-025", uart_line.capture(), sent, "characters on the TX line")
    check.equal("SER-025", received.characters, injected, "characters in the Device's requests")


# TS-WIRE-SER-015  Line override drives the lines  [Optional]
# Covers: SER-011
# Needs: usb-host, uart-peer
# Gate: the Device offers line override (`line_override`).
@pytest.mark.requires("line_override")
@pytest.mark.usefixtures("line_control_restored")
def test_line_override_drives_the_lines(
    link: WireInterface, serial: SerialChannel, uart_line: UartLine, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   The Device offers line override (`line_override`).  The peer samples RX and TX.
    agent = uart_line.agent
    # (value written, line sampled, level expected)
    steps = [
        (0x00, "rx", "high (idle)"),
        (0x00, "tx", "high (idle)"),
        (RX_OVERRIDE, "rx", "low"),
        (RX_OVERRIDE | RX_STATE, "rx", "high"),
        (TX_OVERRIDE, "tx", "low"),
        (TX_OVERRIDE | TX_STATE, "tx", "high"),
    ]

    # Steps
    # 1. With the lines idle, write SERIAL_CONTROL = 0x00.  Sample each line.
    # 2. Write 0x04 (RX_OVERRIDE_ENABLE, RX_STATE 0), then 0x05 (RX_STATE 1).  Sample RX.
    # 3. Write 0x08 (TX_OVERRIDE_ENABLE, TX_STATE 0), then 0x0A (TX_STATE 1).  Sample TX.
    sampled = []
    for value, line, expected in steps:
        write_control(link, serial, value)
        sampled.append((value, line, expected, agent.line_is_high(line)))

    # Checks
    for value, line, expected, is_high in sampled:
        check.equal(
            "SER-011",
            is_high,
            expected.startswith("high"),
            f"{line.upper()} is {expected} with SERIAL_CONTROL = {value:#04x}",
        )


# TS-WIRE-SER-018  Line timeout condition is documented  [Optional]
# Covers: SER-010
# Needs: usb-host, vendor-doc
# Inspection of the vendor design document.
def test_line_timeout_condition_is_documented(vendor_design: VendorDesign, check: Checks) -> None:
    # Setup
    #   The vendor design document and the record of all Serial responses from the Serial tests.

    # Steps
    # 1. Read the vendor document for the condition that gives status 0x40.
    condition = vendor_design.serial_line_timeout_condition()

    # 2. List every Serial response with Status 0x40 from all Serial tests.
    #    (None of the tests above records them yet; the person doing the inspection reads the
    #    Serial responses in the trace.)

    # Checks
    check.true(
        "SER-010",
        condition is not None,
        "the vendor document names the condition under which the UART answers a transmit with "
        "status 0x40",
    )
