# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which UART settings a test writes: the ones the device config lists, and the ones it does not.

The device config says what the Serial channel accepts (``baud_rates``, ``data_bits``,
``stop_bits``, ``parity``, ``flow_control``; see ``UartSettings``).  A test does not hard-code a
setting: it walks these lists, so the same test runs against a part that lists one value per
field and against one that lists everything.

Data bits other than 8, and stop bits other than 1 and 2, are never written: Table 78 gives no
encoding for them (answer 2026-11-25 for Q37).
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass

from utils.device_config import FLOW_CONTROL, PARITY, UartSettings
from utils.stimulus import LineSettings

from .configuration import serial_configuration
from .errors import ObmfError

DEFAULT_BAUD = 115200
WALKED_BAUDS = (9600, 19200, 57600, 115200, 230400, 921600)  # SER-001
MEASURED_BAUDS = (  # SER-002
    9600, 14400, 38400, 115200, 250000, 460800, 921600, 1000000, 2000000, 3000000,
)  # fmt: skip


@dataclass(frozen=True)
class SerialSetting:
    """One configuration to write, with the words that name it in a failure message."""

    label: str  # for example "parity even" or "57600 baud"
    data: bytes  # the 7 bytes of CONFIGURATION_DATA (Table 78)


def line_control(parity: str = "none", flow_control: str = "none") -> int:
    """UART_LINE_CONTROL: flow control in bits 7:4, parity in bits 3:0."""
    return PARITY[parity] | (FLOW_CONTROL[flow_control] << 4)


def base_baud(uart: UartSettings) -> int:
    """115200 when the UART accepts it, otherwise its lowest rate."""
    return DEFAULT_BAUD if uart.accepts_baud(DEFAULT_BAUD) else uart.lowest_baud


def _listed_default(values: Sequence, preferred, field: str):
    """``preferred`` when the UART lists it, otherwise the first value it lists.

    A part may list only ``parity: [even]``; a base configuration with "none" would then be
    refused for a reason other than the field a case is probing.
    """
    if not values:
        raise ObmfError(f"device config: the UART lists no {field}, so it accepts no configuration")
    return preferred if preferred in values else values[0]


def _setting(label: str, uart: UartSettings, **changes) -> SerialSetting:
    """The base configuration (``base_setting``) with the fields in ``changes`` replaced."""
    baud = changes.get("baud", base_baud(uart))
    stop_bits = changes.get("stop_bits", _listed_default(uart.stop_bits, 1, "stop bits"))
    parity = changes.get("parity", _listed_default(uart.parity, "none", "parity"))
    flow_control = changes.get(
        "flow_control", _listed_default(uart.flow_control, "none", "flow control")
    )
    control = line_control(parity, flow_control)
    return SerialSetting(
        label, serial_configuration(baud, stop_bits=stop_bits, line_control=control)
    )


def base_setting(uart: UartSettings) -> SerialSetting:
    """The configuration every serial case starts from: 115200 baud, 8 data bits, 1 stop bit, no
    parity and no flow control.  Each field takes that default only when the UART lists it,
    otherwise the first value it lists (the lowest rate for the baud rate), so that the base
    configuration is one the part accepts."""
    return _setting("the base configuration", uart)


def baud_rates_covered(uart: UartSettings, candidates: tuple[int, ...]) -> list[int]:
    """The candidates the UART accepts, then its lowest and its highest rate, each once."""
    wanted = [rate for rate in candidates if uart.accepts_baud(rate)]
    wanted += [uart.lowest_baud, uart.highest_baud]
    return sorted(set(wanted))


def settings_to_walk(uart: UartSettings) -> list[SerialSetting]:
    """SER-001: change one field at a time, starting from the base configuration.

    Every listed parity and flow control, 2 stop bits when listed, and each of ``WALKED_BAUDS``
    that the listed rates cover plus the lowest and the highest rate.
    """
    walk = [base_setting(uart)]
    walk += [_setting(f"parity {name}", uart, parity=name) for name in uart.parity]
    walk += [
        _setting(f"flow control {name}", uart, flow_control=name) for name in uart.flow_control
    ]
    if 2 in uart.stop_bits:
        walk.append(_setting("2 stop bits", uart, stop_bits=2))
    walk += [
        _setting(f"{rate} baud", uart, baud=rate) for rate in baud_rates_covered(uart, WALKED_BAUDS)
    ]
    return walk


def settings_that_are_not_listed(uart: UartSettings) -> list[SerialSetting]:
    """SER-003: one configuration for each defined value the device config does not list.

    Parity 0 to 4 and flow control 0 to 3 that are missing, 2 stop bits when missing, and the
    rates one below the lowest and one above the highest listed rate.  Empty when every defined
    value is listed and the rate range has no neighbour to refuse.
    """
    unlisted = [
        _setting(f"parity {name}", uart, parity=name) for name in PARITY if name not in uart.parity
    ]
    unlisted += [
        _setting(f"flow control {name}", uart, flow_control=name)
        for name in FLOW_CONTROL
        if name not in uart.flow_control
    ]
    if 2 not in uart.stop_bits:
        unlisted.append(_setting("2 stop bits", uart, stop_bits=2))
    below, above = uart.lowest_baud - 1, uart.highest_baud + 1
    unlisted += [
        _setting(f"{rate} baud", uart, baud=rate)
        for rate in (below, above)
        if rate > 0 and not uart.accepts_baud(rate)
    ]
    return unlisted


def line_settings_of(data: bytes) -> LineSettings:
    """What a logic analyser should measure on the TX line once ``data`` is applied."""
    speed_hz, data_bits, stop_bits, line = struct.unpack("<IBBB", data)
    parity = next(name for name, code in PARITY.items() if code == line & 0x0F)
    return LineSettings(speed_hz, data_bits, stop_bits, parity)


def flow_control_of(data: bytes) -> str:
    """The name of the flow control that ``data`` selects (UART_LINE_CONTROL bits 7:4)."""
    line = data[6]
    return next(name for name, code in FLOW_CONTROL.items() if code == line >> 4)


def another_setting(uart: UartSettings) -> SerialSetting:
    """A listed configuration that differs from the base one in every field the lists allow.

    SER-013 writes it, to see that the line changes only at apply.  A field that lists a single
    value stays as it is.
    """
    base = base_baud(uart)
    other_rates = [r for r in baud_rates_covered(uart, WALKED_BAUDS) if r != base]
    return _setting(
        "another listed configuration",
        uart,
        baud=other_rates[0] if other_rates else base,
        stop_bits=2 if 2 in uart.stop_bits else 1,
        parity=next((name for name in uart.parity if name != "none"), "none"),
        flow_control=next((name for name in uart.flow_control if name != "none"), "none"),
    )
