# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A host-side capture: everything the claimed interface moves, with timestamps.

It sees what the Host sees.  It does not see NAKs, bus-level timing or traffic of other devices;
an analyser or usbmon is needed for those.  What it does give is every Bulk packet that the test
sends or reads, and every Interrupt IN transfer, which is what the interrupt tests count.

Interrupt IN is polled on a background thread while the capture is open, because nobody else
reads that endpoint.  Bulk IN is not polled (the test reads it); when the capture closes it is
drained once for the idle window, so a message that arrived with nobody reading is still counted.
"""

from __future__ import annotations

import threading
import time

from .descriptors import Direction, EndpointDescriptor, TransferType
from .usb import (
    IDLE_WINDOW_S,
    BulkMessage,
    Packet,
    UsbError,
    UsbTimeout,
    WireInterface,
    iter_messages,
)

POLL_TIMEOUT_S = 0.05  # how long one Interrupt IN read waits; also how fast the thread stops
UNREAD_INTERRUPT_IN_LIMIT = 32  # transfers dropped when a capture opens, at most


class LinkCapture:
    """``UsbCapture`` for a claimed ``WireInterface``.  Use it as a context manager."""

    shows_zero_length_packets = True  # the capture sits on the claimed interface

    def __init__(self, link: WireInterface) -> None:
        self._link = link
        self._packets: dict[str, list[Packet]] = {}
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None
        self._lock = threading.Lock()
        self._interrupt_in: list[EndpointDescriptor] = []

    # ---- context manager
    def __enter__(self) -> LinkCapture:
        self._packets = {"bulk_in": [], "bulk_out": [], "interrupt_in": [], "control": []}
        self._link.add_tap(self._record)
        try:
            block = self._link.obmf_interface()
            self._interrupt_in = block.endpoints(TransferType.INTERRUPT, Direction.IN)
            if self._interrupt_in:
                self._discard_unread_interrupt_in()
                self._stop.clear()
                self._poller = threading.Thread(target=self._poll_interrupt_in, daemon=True)
                self._poller.start()
        except BaseException:
            self._link.remove_tap(self._record)  # __exit__ does not run when __enter__ raises
            raise
        return self

    def __exit__(self, exc_type: object, *_: object) -> None:
        try:
            if self._poller is not None:
                self._stop.set()
                self._poller.join()
                self._poller = None
            # Anything unread is recorded by the tap.  A message the Device left unfinished is
            # recorded too.
            self._link.bulk_in_messages(IDLE_WINDOW_S, allow_unfinished=True)
        except UsbError:
            if exc_type is None:
                raise
            # The test body failed first; a link that is gone too must not hide that error.
        finally:
            self._link.remove_tap(self._record)  # a stale tap would record every later transfer

    # ---- recording
    def _record(self, kind: str, packet: Packet) -> None:
        with self._lock:
            self._packets[kind].append(packet)

    def _discard_unread_interrupt_in(self) -> None:
        """Read what is already waiting on Interrupt IN, and drop it.

        A notification that the Device sent while an earlier capture was closing is not
        read by that capture, and would be counted as this test's.  Over USB/IP the delivery
        is late enough for that to happen; in the simulator process it is not.
        """
        endpoint = self._interrupt_in[0]
        length = self._link.functional().w_max_rd_interrupt_size or endpoint.w_max_packet_size
        for _ in range(UNREAD_INTERRUPT_IN_LIMIT):
            try:
                data = self._link.transport.interrupt_in(
                    endpoint.b_endpoint_address, length, POLL_TIMEOUT_S
                )
            except UsbTimeout:
                return
            except UsbError:
                return  # the link is gone; the test sees that on its own transfers
            if data is None:
                return

    def _poll_interrupt_in(self) -> None:
        """Read Interrupt IN until the test stops the capture and the endpoint has NAKed.

        The last part matters: a Device can have several transfers waiting when the test ends,
        and the capture has to read them, not drop them.
        """
        endpoint = self._interrupt_in[0]
        length = self._link.functional().w_max_rd_interrupt_size or endpoint.w_max_packet_size
        while True:
            try:
                data = self._link.transport.interrupt_in(
                    endpoint.b_endpoint_address, length, POLL_TIMEOUT_S
                )
            except UsbTimeout:
                data = None
            except UsbError:
                return  # the link is gone; the test sees that on its own transfers
            if data is not None:
                self._record("interrupt_in", Packet(data, time.monotonic()))
            elif self._stop.is_set():
                return

    # ---- results
    def _copy(self, kind: str) -> list[Packet]:
        with self._lock:
            return list(self._packets[kind])

    def bulk_in(self) -> list[Packet]:
        return self._copy("bulk_in")

    def bulk_out(self) -> list[Packet]:
        return self._copy("bulk_out")

    def interrupt_in(self) -> list[Packet]:
        return self._copy("interrupt_in")

    def control_requests(self) -> list[bytes]:
        """Setup packets of the control requests this suite sent, in order."""
        return [packet.data for packet in self._copy("control")]

    def bulk_out_messages(self, max_packet_size: int) -> list[BulkMessage]:
        return iter_messages(self.bulk_out(), max_packet_size)
