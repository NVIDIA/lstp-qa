# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""TS-WIRE-RAS-010: the OBMF_VER reply must not hide an interrupted response."""

from __future__ import annotations

import struct

import pytest
from simulator import usbip
from utils.checks import Checks
from utils.obmf.messages import is_device_request
from utils.usb.usb import WireInterface
from wire.reliability import test_usb_faults


@pytest.mark.parametrize("arrival", ["at reset", "before reply", "after reply"])
def test_case_b_detects_the_unread_packet(
    link: WireInterface, monkeypatch: pytest.MonkeyPatch, arrival: str
) -> None:
    function = link.transport.function
    reset = link.transport.reset
    bulk_out = link.transport.bulk_out
    tail = None

    def reset_with_unread_packet() -> None:
        nonlocal tail
        # Only case B has an unread packet. Save the real bytes across the reset.
        tail = function.bulk_in(link.max_packet_size)
        reset()
        if tail is not None and arrival == "at reset":
            assert function.send_raw(tail)

    def send_version_read(endpoint: int, data: bytes) -> None:
        if tail is not None and arrival == "before reply":
            assert function.send_raw(tail)
        bulk_out(endpoint, data)
        if tail is not None and arrival == "after reply":
            assert function.send_raw(tail)

    monkeypatch.setattr(link.transport, "reset", reset_with_unread_packet)
    monkeypatch.setattr(link.transport, "bulk_out", send_version_read)
    monkeypatch.setattr(test_usb_faults, "SILENCE_WINDOW_S", 0.01)
    checks = Checks()
    test_usb_faults.test_usb_reset_during_an_active_transfer(link, checks)

    assert tail is not None and is_device_request(tail)
    assert [message.data for message in link.passed_over] == (
        [tail] if arrival == "before reply" else []
    )
    [failure] = checks.failures()
    assert "RAS-015" in failure and "interrupted message" in failure
    assert "'A': 0, 'B': 1" in failure


def test_usbip_reselecting_the_configuration_discards_the_interrupted_transfer(
    link: WireInterface, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The USB/IP host controller handles the port reset locally and forwards SET_CONFIGURATION.
    setup = struct.pack("<BBHHH", usbip.DEVICE_OUT, usbip.SET_CONFIGURATION, 1, 0, 0)

    def reconfigure() -> None:
        usbip.control_transfer(link.transport.function, setup, b"")

    monkeypatch.setattr(link.transport, "reset", reconfigure)
    monkeypatch.setattr(test_usb_faults, "SILENCE_WINDOW_S", 0.01)
    checks = Checks()
    test_usb_faults.test_usb_reset_during_an_active_transfer(link, checks)
    checks.assert_all()
