# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A capture counts only what the Device sends after it opens.

Over USB/IP a notification can still be waiting on Interrupt IN when the next test opens its
capture; counting it made TS-WIRE-GPIO-046 see three notifications for two edges.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from utils.usb.capture import LinkCapture
from utils.usb.usb import UsbError, UsbTimeout

ENDPOINT = 0x82


class FakeTransport:
    """Interrupt IN holding the messages in ``waiting``; more arrive through ``arrive``.

    The ``Transport`` contract says a read that finds nothing returns ``None``, which is what the
    libusb transport does.  ``raise_timeout`` makes it raise ``UsbTimeout`` instead, as another
    transport may; the capture has to cope with both.
    """

    def __init__(self, waiting: list[bytes], raise_timeout: bool = False) -> None:
        self.waiting = waiting
        self.raise_timeout = raise_timeout

    def arrive(self, message: bytes) -> None:
        self.waiting.append(message)

    def interrupt_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        assert endpoint == ENDPOINT
        if not self.waiting:
            time.sleep(0.005)  # a read that finds nothing waits, as the real one does
            if self.raise_timeout:
                raise UsbTimeout("nothing to read")
            return None
        return self.waiting.pop(0)


class FakeLink:
    """The parts of ``WireInterface`` that ``LinkCapture`` uses."""

    def __init__(
        self,
        transport: FakeTransport,
        drain_error: Exception | None = None,
        descriptor_error: Exception | None = None,
    ) -> None:
        self.transport = transport
        self.drain_error = drain_error  # what the drain at the end of the capture raises
        self.descriptor_error = descriptor_error  # what reading the descriptors raises
        self.taps: list = []
        endpoint = SimpleNamespace(b_endpoint_address=ENDPOINT, w_max_packet_size=64)
        self._block = SimpleNamespace(endpoints=lambda *kind: [endpoint])

    def add_tap(self, tap) -> None:
        self.taps.append(tap)

    def remove_tap(self, tap) -> None:
        self.taps.remove(tap)

    def obmf_interface(self):
        if self.descriptor_error is not None:
            raise self.descriptor_error
        return self._block

    def functional(self):
        return SimpleNamespace(w_max_rd_interrupt_size=0)

    def bulk_in_messages(self, window_s: float, *, allow_unfinished: bool = False) -> list:
        if self.drain_error is not None:
            raise self.drain_error
        return []


@pytest.mark.parametrize(
    "raise_timeout", [False, True], ids=["reads return None", "reads time out"]
)
def test_a_notification_that_arrived_before_the_capture_is_not_counted(raise_timeout: bool) -> None:
    transport = FakeTransport(waiting=[b"stale from the test before"], raise_timeout=raise_timeout)
    capture = LinkCapture(FakeLink(transport))

    with capture:
        transport.arrive(b"sent while the capture is open")
        deadline = time.monotonic() + 2
        while not capture.interrupt_in() and time.monotonic() < deadline:
            time.sleep(0.005)

    assert [packet.data for packet in capture.interrupt_in()] == [b"sent while the capture is open"]


def test_the_tap_is_removed_when_the_closing_drain_fails() -> None:
    link = FakeLink(FakeTransport(waiting=[]), drain_error=UsbError("the link is gone"))

    with pytest.raises(UsbError, match="the link is gone"):
        with LinkCapture(link):
            pass

    assert link.taps == []


def test_the_error_of_the_test_body_is_not_replaced_by_one_of_the_drain() -> None:
    link = FakeLink(FakeTransport(waiting=[]), drain_error=UsbError("the link is gone"))

    with pytest.raises(AssertionError, match="the check failed"):
        with LinkCapture(link):
            raise AssertionError("the check failed")

    assert link.taps == []


def test_the_tap_is_removed_when_opening_the_capture_fails() -> None:
    link = FakeLink(FakeTransport(waiting=[]), descriptor_error=UsbError("no descriptors"))

    with pytest.raises(UsbError, match="no descriptors"):
        with LinkCapture(link):
            pass

    assert link.taps == []
