# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L1.5 -- channel-multiplexing layer over the single-threaded HostUsbTransport.
#
# LSTP serializes requests *per channel id* (one outstanding at a time) but
# allows distinct channels to each have one request in flight. The base
# transport is single-threaded (send then blocking read), which cannot express
# that: it can only prove serialized behavior. This layer adds a background
# reader that drains the shared bulk-IN endpoint and demultiplexes frames by
# channel id, so multiple host threads can each hold one in-flight request on a
# *different* channel (and safely contend on the *same* channel), which is what
# the concurrency / under-load cases (MLTI-003/005, STRS-005/006, MGMT-005)
# actually require.
#
# Design:
#   * exactly one reader thread ever touches bulk-IN (no concurrent reads);
#   * a shared TX lock serializes bulk-OUT writes (one endpoint);
#   * a per-channel lock enforces the one-outstanding-per-channel contract;
#   * responses (bit 7 = 1) route to per-channel response queues, unsolicited
#     requests (bit 7 = 0, e.g. GPIO IRQ events) to per-channel event queues.
#
# ``ChannelMux`` is duck-type-compatible with ``HostUsbTransport.request`` and
# exposes ``bulk_tx_size`` / ``bulk_rx_size``, so the existing ``ops`` layer
# (ch0, gpio) runs through it unchanged. It wraps -- and does not own -- the
# transport: start()/stop() only govern the reader thread, so the session
# transport is left drained and reusable by serial tests afterwards.

from __future__ import annotations

import queue
import threading

import lstp_proto as proto
import transport as tr


class ChannelMux:
    """Thread-safe channel multiplexer over a :class:`HostUsbTransport`.

    Use as a context manager or via the ``wire_mux`` fixture. While started,
    the wrapped transport's blocking ``recv_raw`` / ``drain`` must not be called
    from elsewhere -- the reader thread owns bulk-IN.
    """

    def __init__(self, transport, *, poll_ms: int = 25):
        self._t = transport
        self._poll_ms = poll_ms
        self._tx_lock = threading.Lock()
        self._map_lock = threading.Lock()
        self._resp_q: dict[int, queue.Queue] = {}
        self._event_q: dict[int, queue.Queue] = {}
        self._ch_locks: dict[int, threading.Lock] = {}
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._reader_exc: BaseException | None = None

    # ------------------------- transport-compatible surface -------------------------

    @property
    def bulk_tx_size(self) -> int:
        return self._t.bulk_tx_size

    @property
    def bulk_rx_size(self) -> int:
        return self._t.bulk_rx_size

    # ------------------------- lifecycle -------------------------

    def start(self) -> ChannelMux:
        # Flush any stale IN frame before the reader takes over the endpoint.
        self._t.drain()
        self._stop.clear()
        self._reader_exc = None
        self._reader = threading.Thread(target=self._read_loop, name="lstp-mux-reader", daemon=True)
        self._reader.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._reader is not None:
            self._reader.join(timeout=2.0)
            self._reader = None
        # Leave the shared transport clean for subsequent serial tests.
        try:
            self._t.drain()
        except tr.TransportError:
            pass

    def __enter__(self) -> ChannelMux:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # ------------------------- internal maps -------------------------

    def _q(self, table: dict[int, queue.Queue], ch_id: int) -> queue.Queue:
        with self._map_lock:
            q = table.get(ch_id)
            if q is None:
                q = queue.Queue()
                table[ch_id] = q
            return q

    def _ch_lock(self, ch_id: int) -> threading.Lock:
        with self._map_lock:
            lk = self._ch_locks.get(ch_id)
            if lk is None:
                lk = threading.Lock()
                self._ch_locks[ch_id] = lk
            return lk

    # ------------------------- reader -------------------------

    def _read_loop(self) -> None:
        try:
            while not self._stop.is_set():
                frame = self._t.try_recv_raw(timeout_ms=self._poll_ms)
                if frame is None:
                    continue
                try:
                    hdr = proto.parse_header(frame)
                except proto.LstpProtocolError:
                    continue  # runt/garbage; drop it, stay alive
                table = self._resp_q if hdr.is_response else self._event_q
                self._q(table, hdr.ch_id).put(frame)
        except tr.TransportError as e:
            self._reader_exc = e

    # ------------------------- request/response -------------------------

    def request(
        self,
        ch_id: int,
        cmd: int,
        payload: bytes = b"",
        *,
        raise_on_error: bool = True,
        timeout_ms: int = proto.USB_RESPONSE_TIMEOUT_MS,
    ) -> tuple[int, bytes]:
        """One request/response exchange, thread-safe and channel-multiplexed.

        Holds the per-channel lock across send+recv (the one-outstanding-per-
        channel contract), so concurrent callers on the same channel serialize
        while callers on distinct channels proceed in parallel. Returns
        ``(status, body)``; mirrors :meth:`HostUsbTransport.request`.
        """
        rq = self._q(self._resp_q, ch_id)
        with self._ch_lock(ch_id):
            # Drop any stale/leftover response for this channel so we can't read
            # a previous exchange's reply (we hold the channel lock, so this is
            # race-free).
            try:
                while True:
                    rq.get_nowait()
            except queue.Empty:
                pass

            with self._tx_lock:
                self._t.send_raw(proto.build_request(ch_id, cmd, payload))

            try:
                frame = rq.get(timeout=timeout_ms / 1000.0)
            except queue.Empty:
                if self._reader_exc is not None:
                    raise tr.TransportError(
                        f"mux reader thread died: {self._reader_exc}"
                    ) from self._reader_exc
                raise tr.TransportError(f"ch_{ch_id}: no response within {timeout_ms} ms (mux)")

        hdr = proto.parse_header(frame)
        status = hdr.code
        body = frame[proto.HEADER_SIZE : proto.HEADER_SIZE + hdr.length]
        if len(body) < hdr.length:
            raise proto.LstpProtocolError(
                f"ch_{ch_id}: truncated response: header length {hdr.length}, "
                f"got {len(body)} payload bytes (mux)"
            )
        if raise_on_error and status != proto.Status.SUCCESS:
            raise proto.LstpStatusError(status, ch_id, proto.get_bit_0_6(cmd))
        return status, body

    # ------------------------- raw send (acks) -------------------------

    def send_raw(self, frame: bytes) -> int:
        """Send a raw frame on bulk-OUT under the shared TX lock.

        Used to reply to unsolicited device->host frames (e.g. UART RX acks)
        while the mux owns the endpoints -- the reader keeps draining bulk-IN,
        so this must not read anything itself.
        """
        with self._tx_lock:
            return self._t.send_raw(frame)

    def drain_events(self, ch_id: int) -> int:
        """Discard any queued unsolicited frames for *ch_id*; return the count."""
        q = self._q(self._event_q, ch_id)
        dropped = 0
        try:
            while True:
                q.get_nowait()
                dropped += 1
        except queue.Empty:
            pass
        return dropped

    # ------------------------- unsolicited events -------------------------

    def read_event(
        self, ch_id: int, *, timeout_ms: int = proto.USB_RESPONSE_TIMEOUT_MS
    ) -> tuple[proto.LstpHeader, bytes] | None:
        """Return one demultiplexed unsolicited frame for *ch_id*, or None.

        Unsolicited requests (device->host, bit 7 = 0) captured by the reader
        are queued per channel; used for GPIO IRQ events under concurrency.
        """
        q = self._q(self._event_q, ch_id)
        try:
            frame = q.get(timeout=timeout_ms / 1000.0)
        except queue.Empty:
            return None
        hdr = proto.parse_header(frame)
        body = frame[proto.HEADER_SIZE : proto.HEADER_SIZE + hdr.length]
        return hdr, body
