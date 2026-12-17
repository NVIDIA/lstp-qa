# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The USB error types: the part of ``utils.usb`` that the simulator shares with the tests.

The simulator raises these where a real Device would fail a transfer, so that the tests see the
same exceptions on both.  It imports them from here and not from ``utils.usb.usb``, which would
pull the whole host side of the USB layer into the Device model.  ``utils.usb.usb`` still
exports them, so the tests keep one import.
"""

from __future__ import annotations


class UsbError(Exception):
    """Any USB-level failure: no device, claim failed, transfer error."""


class UsbTimeout(UsbError):
    """A transfer did not complete in time."""


class UsbStall(UsbError):
    """The endpoint or request answered STALL."""
