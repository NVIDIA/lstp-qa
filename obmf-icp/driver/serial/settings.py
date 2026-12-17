# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Distinguish a fixed line setting from a failure to run stty."""

from __future__ import annotations

import pytest
from utils.checks import KnownIssue
from utils.obmf.configuration import serial_configuration
from utils.uart.tty import stty_arguments, stty_set, stty_settings


def try_setting(tty: str, arguments: list[str]) -> bool:
    """Recognize a refused setting; callers must still verify what took effect."""
    try:
        stty_set(tty, *arguments)
    except pytest.fail.Exception as error:
        # Linux can reject the termios update with EINVAL before GNU stty checks readback.
        # A bad flag or speed has a different diagnostic, without the device prefix.
        prefix = f"stty -F {tty} {' '.join(arguments)} exited 1: stty: {tty}: "
        if str(error) not in (
            prefix + "Invalid argument",
            prefix + "unable to perform all requested operations",
        ):
            raise
        return False
    return True


def set_rate(tty: str, rate: int) -> None:
    """KI-6 leaves the line unchanged when the user asks for a different baud rate."""
    before = stty_settings(tty)
    if try_setting(tty, stty_arguments(serial_configuration(rate))):
        return
    after = stty_settings(tty)
    if after == before and after.baud != rate:
        raise KnownIssue(f"{tty} refused {rate} baud and stayed at {after.baud}")
    pytest.fail(f"{tty} refused {rate} baud: before {before}, after {after}")
