# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, Serial channel: line settings set with stty.

Test spec: TS-DRV-SER-001, 003.  TS-DRV-SER-002 (baud rate accuracy) needs a logic analyser and is
in ``manual/driver/serial``.

The settings to try come from the device config, as in the wire run
(``utils/obmf/serial_settings.py``); ``stty_arguments`` turns each into the flags a user would
type.  The cases are marked as known issues: the driver does not write serial settings (KI-6).

Assumption to confirm with the driver (TS-DRV-SER-003): it follows the Linux rule that termios
afterwards holds the settings actually in effect, so ``stty -a`` shows what the line uses.
"""

from __future__ import annotations

import termios
from dataclasses import replace

import pytest
from driver.serial.settings import try_setting
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.driver import configuration_data_writes, discovery_layout, ensure_channel_enabled
from utils.obmf.channel0 import ChannelType
from utils.obmf.serial_settings import base_setting, settings_that_are_not_listed, settings_to_walk
from utils.uart.tty import (
    TtySettings,
    find_tty,
    prepare_tty,
    stty_arguments,
    stty_settings,
    tty_settings_of,
)
from utils.usb.usb import UsbCapture, UsbLocation


def fixed_line_readback(before: TtySettings, requested: TtySettings) -> TtySettings:
    """KI-6 fixes hardware flags, but Linux still handles IXON and IXOFF in software."""
    if before.flow_control == "rts_cts":
        return before
    software_flow = "xon_xoff" if requested.flow_control == "xon_xoff" else "none"
    return replace(before, flow_control=software_flow)


# TS-DRV-SER-001  Line settings through stty  [Mandatory when present]
# Covers: SER-001
# Needs: linux-driver, tty-tools, usb-capture
# A setting with no termios flag (DSR/DTR) is left to the wire case.
@pytest.mark.known_issue(
    "KI-6", reason="serial settings are not writable; the Host writes no configuration"
)
def test_line_settings_through_stty(
    bound_location: UsbLocation, uart: UartSettings, usb_capture: UsbCapture, check: Checks
) -> None:
    # Setup
    # A bind changes tty numbers, so look up the port after capturing the register layout.
    ensure_channel_enabled(bound_location, ChannelType.SERIAL, "serial")
    layout = discovery_layout(bound_location, usb_capture, ChannelType.SERIAL)
    tty = find_tty(bound_location)
    prepare_tty(tty)

    # Steps
    # 1. Change one field at a time to every listed parity, every listed flow control that has a
    #    termios flag, and 2 stop bits when listed.
    # 2. Set 9600, 19200, 57600 and 230400 baud where the listed rates cover them, and the
    #    lowest and the highest listed rate.  Run stty -a after every change.
    for setting in settings_to_walk(uart):
        arguments = stty_arguments(setting.data)
        if arguments is None:
            continue
        before = stty_settings(tty)
        with usb_capture as capture:
            accepted = try_setting(tty, arguments)
        shown = stty_settings(tty)
        writes = configuration_data_writes(capture, ChannelType.SERIAL, layout)
        written = writes[-1].data if writes else None  # None: the driver wrote nothing

        # Checks
        expected = tty_settings_of(setting.data)
        fixed = not writes and shown in (before, fixed_line_readback(before, expected))
        refused = not accepted and fixed and shown != expected
        check.true("SER-001", accepted, f"stty accepted {setting.label}", known_issue=refused)
        check.equal("SER-001", shown, expected, f"stty -a for {setting.label}", known_issue=refused)
        # Reapplying the active settings need not produce a USB write.
        if before == expected and not writes:
            continue
        check.equal(
            "SER-001",
            written,
            setting.data,
            f"configuration bytes for {setting.label}",
            known_issue=fixed,
        )


# TS-DRV-SER-003  Unsupported settings through stty  [Mandatory when present]
# Covers: SER-003
# Needs: linux-driver, tty-tools
# A field that lists every defined value has nothing to refuse and is skipped.
@pytest.mark.known_issue(
    "KI-6", reason="serial settings are not writable; the Host writes no configuration"
)
def test_unsupported_settings_through_stty(tty: str, uart: UartSettings, check: Checks) -> None:
    # Setup
    #   The driver has registered the tty (fixture `tty`).

    # Steps
    # 1. Run stty -a.  Set each defined value that is not listed in turn (parity, 2 stop bits,
    #    flow control), and the rates one below the lowest and one above the highest listed
    #    rate.  Run stty -a after each.
    unrepresentable = []
    for setting in settings_that_are_not_listed(uart):
        arguments = stty_arguments(setting.data)
        if arguments is None:
            continue
        if not hasattr(termios, f"B{arguments[0]}"):
            unrepresentable.append(arguments[0])
            continue
        try_setting(tty, arguments)  # refusal of an unlisted setting is allowed
        shown = stty_settings(tty)
        check.true(
            "SER-003",
            shown != tty_settings_of(setting.data),
            f"stty -a does not show the unlisted setting ({setting.label}) as in effect",
        )

    # 2. Set a listed configuration. Run stty -a.
    listed = base_setting(uart)
    before = stty_settings(tty)
    accepted = try_setting(tty, stty_arguments(listed.data))
    shown = stty_settings(tty)
    expected = tty_settings_of(listed.data)
    refused = not accepted and shown == before and shown != expected
    check.true("SER-003", accepted, "stty accepted the listed setting", known_issue=refused)
    check.equal("SER-003", shown, expected, "stty -a after a listed one", known_issue=refused)
    if unrepresentable and not check.failures():
        pytest.skip(f"stty cannot request these rates through termios: {unrepresentable}")
