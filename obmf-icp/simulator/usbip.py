# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A USB/IP server for the simulated USB function: the simulator as a device on a real USB bus.

USB/IP is the Linux feature that carries a USB device over TCP.  On the machine that attaches
the device, the kernel module ``vhci_hcd`` is a virtual host controller: after ``usbip attach``
the kernel enumerates the device like any other, so ``lsusb``, usbmon, libusb and (later) the
OBMF-ICP driver all work on it.  This file is the other end, the part the kernel's ``usbip_host``
driver plays for a physical device.  It has three parts:

* the handshake: ``OP_REQ_DEVLIST`` (``usbip list``) and ``OP_REQ_IMPORT`` (``usbip attach``);
* the URB loop: the kernel sends one ``CMD_SUBMIT`` per USB transfer and gets a ``RET_SUBMIT``;
* ``control_transfer``: the standard USB requests, answered with ``UsbFunction``.

The wire format is in the Linux kernel documentation, ``usbip_protocol.rst``.  All numbers on the
wire are big-endian, unlike USB itself.

Endpoint 0 is the control pipe, endpoint 1 carries Bulk OUT and Bulk IN, endpoint 2 (when the
hub has them) Interrupt OUT and Interrupt IN.  An IN read that finds nothing to send is *held*,
like a NAK, and completed when the Device has a message; the kernel cancels held reads with
``CMD_UNLINK``.

One host can be attached at a time.  Attaching is a new connection, so the Device resets, like
unplugging and plugging the cable: what manufacturing mode saved stays, the rest is gone.
"""

from __future__ import annotations

import selectors
import socket
import socketserver
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import NamedTuple

from utils.usb.errors import UsbError, UsbStall

from . import trace
from .control import Disconnected, InjectedTransferError
from .usb import UsbFunction

DEFAULT_PORT = 3240
DEFAULT_BUSID = "1-1"
BUS_NUMBER, DEVICE_NUMBER = 1, 2  # the kernel numbers the device itself; these go in the devid
POLL_INTERVAL_S = 0.001  # how often held Bulk IN reads look for a message
SEND_TIMEOUT_S = 5.0  # a host that leaves this long without taking an answer is given up on
STOP_TIMEOUT_S = 5.0  # how long ``stop`` waits for the attached host's session to end

# ---- the handshake
VERSION = 0x0111
OP_REQ_IMPORT, OP_REP_IMPORT = 0x8003, 0x0003
OP_REQ_DEVLIST, OP_REP_DEVLIST = 0x8005, 0x0005
OP_HEADER = struct.Struct(">HHI")  # version, code, status
BUSID_SIZE = 32  # the field of the import request; the kernel's tool sends 31 characters at most
DEVICE_RECORD = struct.Struct(">256s32sIIIHHHBBBBBB")  # 312 bytes, see _device_record
INTERFACE_RECORD = struct.Struct(">BBBx")  # class, subclass, protocol
SPEED_CODE = {64: 2, 512: 3}  # by bulk wMaxPacketSize: full speed, high speed

# ---- the URB loop
CMD_SUBMIT, CMD_UNLINK, RET_SUBMIT, RET_UNLINK = 1, 2, 3, 4
DIR_OUT, DIR_IN = 0, 1
BASIC = struct.Struct(">IIIII")  # command, seqnum, devid, direction, endpoint
SUBMIT = struct.Struct(">IiiIi8s")  # flags, length, start frame, iso packets, interval, setup
RETURN = struct.Struct(">iiiIi8x")  # status, actual length, start frame, iso packets, errors
UNLINK = struct.Struct(">I24x")  # seqnum of the URB to cancel
UNLINK_RETURN = struct.Struct(">i24x")  # status
NOT_ISOCHRONOUS = 0xFFFFFFFF  # the iso packet count of a transfer that is not isochronous
# transfer flags, as the kernel numbers its URB_* flags
URB_SHORT_NOT_OK = 0x0001  # an IN read that returns less than it asked for is an error
URB_ZERO_PACKET = 0x0040  # an OUT transfer of whole packets ends with a zero-length packet
ISO_PACKET_DESCRIPTOR_SIZE = 16
# endpoint numbers: Bulk OUT 0x01 and Bulk IN 0x81, Interrupt OUT 0x02 and Interrupt IN 0x82
CONTROL_ENDPOINT, DATA_ENDPOINT, INTERRUPT_ENDPOINT = 0, 1, 2
READ_ENDPOINTS = (DATA_ENDPOINT, INTERRUPT_ENDPOINT)  # the ones whose IN reads can be held

# URB status codes are negative errno values
ENODEV, EPIPE, EPROTO, EOVERFLOW, ECONNRESET, EREMOTEIO = 19, 32, 71, 75, 104, 121

# ---- standard requests, USB 2.0 §9.4
GET_STATUS, CLEAR_FEATURE, SET_FEATURE, SET_ADDRESS = 0, 1, 3, 5
GET_DESCRIPTOR, GET_CONFIGURATION, SET_CONFIGURATION = 6, 8, 9
GET_INTERFACE, SET_INTERFACE = 10, 11
ENDPOINT_HALT, PORT_RESET = 0, 4
DEVICE_IN, INTERFACE_IN, ENDPOINT_IN = 0x80, 0x81, 0x82  # bmRequestType: standard, to ...
DEVICE_OUT, INTERFACE_OUT, ENDPOINT_OUT = 0x00, 0x01, 0x02
PORT_OUT = 0x23  # class request to a hub port: how the kernel asks for a port reset


def check_busid(busid: str) -> str:
    """``busid`` if ``usbip attach`` can ask for it, else a ``ValueError``.

    The import request holds the bus id in 32 bytes and the tool sends at most 31 of them, so a
    longer id could be listed but never imported.
    """
    size = len(busid.encode())
    if not 1 <= size < BUSID_SIZE:
        raise ValueError(f"the bus id {busid!r} must be 1 to {BUSID_SIZE - 1} bytes, not {size}")
    return busid


class ControlRequest(NamedTuple):
    request_type: int
    request: int
    value: int
    index: int
    length: int

    @classmethod
    def from_setup(cls, setup: bytes) -> ControlRequest:
        return cls(*struct.unpack("<BBHHH", setup))


def control_transfer(function: UsbFunction, setup: bytes, data: bytes) -> bytes:
    """Answer one control transfer.  Returns the data of an IN request, or ``b""``.

    Raises ``UsbStall`` for what the function does not support: the kernel sees STALL, which
    is what a device answers to a request it does not know.
    """
    function.faults.check_connected()  # a Device that has left the bus answers nothing
    control = ControlRequest.from_setup(setup)
    kind = (control.request_type, control.request)
    if kind == (DEVICE_IN, GET_DESCRIPTOR):
        descriptor_type, index = control.value >> 8, control.value & 0xFF
        return function.get_descriptor(descriptor_type, index, control.index, control.length)
    if kind == (DEVICE_OUT, SET_CONFIGURATION):
        value = control.value & 0xFF
        if value == 1 and function.configured:
            # The kernel does not forward a port reset over USB/IP (the root hub of the virtual
            # host controller answers it), but the USB core selects the configuration again after
            # every reset.  A Device that is configured and is told to configure again has been
            # reset.
            function.bus_reset()
        function.set_configuration(value)
        return b""
    if kind == (DEVICE_IN, GET_CONFIGURATION):
        return bytes([1 if function.configured else 0])[: control.length]
    if kind == (DEVICE_OUT, SET_ADDRESS):
        return b""  # the kernel numbers the device; the function has no address of its own
    if control.request == GET_STATUS and control.request_type in (DEVICE_IN, INTERFACE_IN):
        return bytes(2)[: control.length]  # bus powered, no remote wakeup
    if kind == (ENDPOINT_IN, GET_STATUS):
        endpoint = control.index & 0xFF
        if endpoint & 0x7F and endpoint not in function.endpoints():  # 0 and 0x80: the control pipe
            raise UsbStall(f"there is no endpoint {endpoint:#x}")
        return struct.pack("<H", int(endpoint in function.halted))[: control.length]
    if kind == (ENDPOINT_OUT, CLEAR_FEATURE) and control.value == ENDPOINT_HALT:
        function.clear_halt(control.index & 0xFF)
        return b""
    if kind == (INTERFACE_OUT, SET_INTERFACE) and control.value == 0 and control.index == 0:
        return b""  # the interface has the one alternate setting 0
    if kind == (INTERFACE_IN, GET_INTERFACE):
        return bytes(1)[: control.length]
    if kind == (PORT_OUT, SET_FEATURE) and control.value == PORT_RESET:
        function.bus_reset()  # a reset of the port: the Device resets and is unconfigured
        return b""
    raise UsbStall(f"unsupported control request {control}")


@dataclass
class _Completion:
    """How a transfer ended: the URB status, and the data and length it gives back."""

    status: int = 0
    data: bytes = b""
    actual_length: int = 0


@dataclass(frozen=True)
class _Urb:
    """One CMD_SUBMIT: a transfer the host asks for.  ``length`` is the size of an IN read's
    buffer, or the size of the OUT data."""

    seqnum: int
    direction: int
    endpoint: int
    length: int
    flags: int
    setup: bytes
    data: bytes = b""

    @property
    def is_read(self) -> bool:
        """An IN read on a data endpoint: the kind that is held while there is nothing to read."""
        return self.endpoint in READ_ENDPOINTS and self.direction == DIR_IN


class _Session:
    """An attached host: answers its URBs, and completes held IN reads when data arrives.

    Two threads work for it: the one that reads commands, and a poller that completes held reads.
    Both finish a transfer under the Device's lock, which only queues the answer; the answers are
    written afterwards, outside the lock, so a host that stops reading cannot keep a control
    command or a test from reaching the Device.
    """

    def __init__(self, server: UsbipServer, connection) -> None:
        self._function = server.function
        self._lock = server.lock  # the Device is not thread safe: reads and polling share it
        self._socket = connection.request
        self._input = connection.rfile
        self._outbox: deque[bytes] = deque()  # answers in the order the transfers completed
        self._send_lock = threading.Lock()  # one writer at a time; guards the socket's output
        self._writable: selectors.BaseSelector | None = None  # made by ``run``, closed when it ends
        self._held_reads: deque[_Urb] = deque()
        self._closed = threading.Event()

    def run(self) -> None:
        self._writable = selectors.DefaultSelector()
        self._writable.register(self._socket, selectors.EVENT_WRITE)
        poller = threading.Thread(target=self._complete_reads_when_ready, daemon=True)
        poller.start()
        try:
            while True:
                self._read_one_command()
        except (EOFError, OSError):
            pass  # the host detached, or the session was closed
        finally:
            self.close()
            poller.join()
            self._writable.close()

    def close(self) -> None:
        """End the session: the thread that waits for the next command wakes up and returns."""
        self._closed.set()
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # the host is gone already

    # ---- reading commands
    def _read(self, size: int) -> bytes:
        data = self._input.read(size)
        if len(data) < size:
            raise EOFError
        return data

    def _read_one_command(self) -> None:
        command, seqnum, _devid, direction, endpoint = BASIC.unpack(self._read(BASIC.size))
        if command == CMD_SUBMIT:
            self._submit(seqnum, direction, endpoint)
        elif command == CMD_UNLINK:
            (target,) = UNLINK.unpack(self._read(UNLINK.size))
            self._unlink(seqnum, target)
        else:
            raise OSError(f"unknown USB/IP command {command:#x}")

    def _submit(self, seqnum: int, direction: int, endpoint: int) -> None:
        flags, length, _start, packets, _interval, setup = SUBMIT.unpack(self._read(SUBMIT.size))
        data = self._read(length) if direction == DIR_OUT and length > 0 else b""
        if packets not in (0, NOT_ISOCHRONOUS):  # the function has no isochronous endpoint
            self._read(packets * ISO_PACKET_DESCRIPTOR_SIZE)
        urb = _Urb(seqnum, direction, endpoint, length, flags, setup, data)
        with self._lock:
            completion = self._run_or_hold(urb)
            if completion is not None:
                self._queue_return(urb, completion)
        self._send_queued_answers()

    def _run_or_hold(self, urb: _Urb) -> _Completion | None:
        """Run the transfer, or hold it when it is an IN read with nothing to read yet.

        A read also waits behind the reads held on its endpoint, so that they end in order.
        """
        completion = None
        if not (urb.is_read and self._held_on(urb.endpoint)):
            completion = self._perform(urb)
        if completion is None:
            self._held_reads.append(urb)
        return completion

    def _held_on(self, endpoint: int) -> list[_Urb]:
        return [read for read in self._held_reads if read.endpoint == endpoint]

    def _unlink(self, seqnum: int, target: int) -> None:
        """The kernel cancels transfer ``target``.  A held read ends; a done one is too late."""
        with self._lock:
            was_held = any(read.seqnum == target for read in self._held_reads)
            self._held_reads = deque(read for read in self._held_reads if read.seqnum != target)
            status = -ECONNRESET if was_held else 0
            self._outbox.append(
                BASIC.pack(RET_UNLINK, seqnum, 0, 0, 0) + UNLINK_RETURN.pack(status)
            )
        self._send_queued_answers()

    # ---- doing the transfers
    def _perform(self, urb: _Urb) -> _Completion | None:
        """Run one transfer on the function.  ``None``: an IN read with nothing to send."""
        completion = self._run_on_function(urb)
        if completion is not None and urb.direction == DIR_IN and urb.flags & URB_SHORT_NOT_OK:
            got_less_than_asked = completion.actual_length < urb.length
            if completion.status == 0 and got_less_than_asked:
                completion.status = -EREMOTEIO  # the host asked for a full buffer or an error
        return completion

    def _run_on_function(self, urb: _Urb) -> _Completion | None:
        function = self._function
        try:
            if urb.endpoint == CONTROL_ENDPOINT:
                answer = control_transfer(function, urb.setup, urb.data)
                if urb.direction == DIR_IN:
                    return _Completion(
                        data=answer[: urb.length], actual_length=len(answer[: urb.length])
                    )
                return _Completion(actual_length=len(urb.data))
            if urb.endpoint == DATA_ENDPOINT and urb.direction == DIR_OUT:
                function.bulk_out(urb.data, zero_packet=bool(urb.flags & URB_ZERO_PACKET))
                return _Completion(actual_length=len(urb.data))
            if urb.endpoint == DATA_ENDPOINT and urb.direction == DIR_IN:
                return _completion_of_read(function.bulk_in(urb.length))
            if urb.endpoint == INTERRUPT_ENDPOINT and urb.direction == DIR_OUT:
                function.interrupt_out(urb.data)
                return _Completion(actual_length=len(urb.data))
            if urb.endpoint == INTERRUPT_ENDPOINT and urb.direction == DIR_IN:
                return _completion_of_read(function.interrupt_in(urb.length))
        except Disconnected:  # a fault: the Device leaves the bus, so the connection closes
            function.faults.replug()
            self.close()
            return _Completion(status=-ENODEV)
        except InjectedTransferError:  # a fault: the transfer fails on the wire
            return _Completion(status=-EPROTO)
        except UsbStall:
            return _Completion(status=-EPIPE)
        except UsbError:  # the Device sent more than the read's buffer holds
            return _Completion(status=-EOVERFLOW)
        return _Completion(status=-EPIPE)  # there is no such endpoint

    def _complete_reads_when_ready(self) -> None:
        while not self._closed.wait(POLL_INTERVAL_S):
            with self._lock:
                self._complete_held_reads()
            self._send_queued_answers()

    def _complete_held_reads(self) -> None:
        for endpoint in READ_ENDPOINTS:
            for held in self._held_on(endpoint):
                completion = self._perform(held)
                if completion is None:
                    break  # the reads behind it wait
                self._held_reads.remove(held)
                self._queue_return(held, completion)

    # ---- sending answers
    def _queue_return(self, urb: _Urb, completion: _Completion) -> None:
        """Queue the answer.  Called with the Device's lock held, which fixes the order."""
        header = BASIC.pack(RET_SUBMIT, urb.seqnum, 0, 0, 0)
        result = RETURN.pack(completion.status, completion.actual_length, 0, NOT_ISOCHRONOUS, 0)
        data = completion.data if urb.direction == DIR_IN else b""
        self._outbox.append(header + result + data)

    def _send_queued_answers(self) -> None:
        """Write the queued answers, oldest first.  Called without the Device's lock."""
        if not self._outbox:
            return
        with self._send_lock:
            while self._outbox:
                if not self._write(self._outbox.popleft()):
                    self._outbox.clear()  # nobody is there to read them
                    return

    def _write(self, message: bytes) -> bool:
        """Write to the host, at most ``SEND_TIMEOUT_S`` seconds in all.

        A host that stops reading, or goes away, ends the session: ``close`` wakes the thread
        that waits for the next command, so the device is released for the next attach.
        """
        deadline = time.monotonic() + SEND_TIMEOUT_S
        remaining = memoryview(message)
        try:
            while remaining:
                if not self._writable.select(max(deadline - time.monotonic(), 0)):
                    raise TimeoutError("the host does not read its answers")
                try:
                    remaining = remaining[self._socket.send(remaining, socket.MSG_DONTWAIT) :]
                except BlockingIOError:
                    pass  # the buffer filled up since select said it had room: wait again
        except (OSError, ValueError) as error:  # ValueError: the selector was closed
            trace.event("USB/IP: the answer cannot be written (%s): the session ends", error)
            self.close()
            return False
        return True


def _completion_of_read(received: bytes | None) -> _Completion | None:
    """The completion of an IN read; ``None`` when there was nothing to send (a NAK)."""
    if received is None:
        return None
    return _Completion(data=received, actual_length=len(received))


class _Handler(socketserver.StreamRequestHandler):
    """One connection: ``usbip list`` asks for the device list, ``usbip attach`` imports."""

    server: UsbipServer

    def handle(self) -> None:
        try:
            _version, code, _status = OP_HEADER.unpack(self.rfile.read(OP_HEADER.size))
        except struct.error:
            return  # the peer closed without a word
        if code == OP_REQ_DEVLIST:
            self._send_device_list()
        elif code == OP_REQ_IMPORT:
            self._import_device()

    def _send_device_list(self) -> None:
        interface = INTERFACE_RECORD.pack(*self.server.interface_class)
        reply = OP_HEADER.pack(VERSION, OP_REP_DEVLIST, 0) + struct.pack(">I", 1)
        self.wfile.write(reply + self.server.device_record() + interface)

    def _import_device(self) -> None:
        wanted = self.rfile.read(BUSID_SIZE).rstrip(b"\0").decode(errors="replace")
        session = _Session(self.server, self)
        refusal = "no such bus id" if wanted != self.server.busid else self.server.claim(session)
        if refusal is not None:
            trace.event("USB/IP: import of %r refused: %s", wanted, refusal)
            self.wfile.write(OP_HEADER.pack(VERSION, OP_REP_IMPORT, 1))
            return
        try:
            trace.event("USB/IP: host attached; the Device boots as after a replug")
            with self.server.lock:
                self.server.function.bus_reset()
            self.wfile.write(
                OP_HEADER.pack(VERSION, OP_REP_IMPORT, 0) + self.server.device_record()
            )
            self.wfile.flush()
            session.run()
        finally:
            self.server.release(session)
            trace.event("USB/IP: host detached")


class UsbipServer(socketserver.ThreadingTCPServer):
    """Serves one ``UsbFunction`` over USB/IP.  ``start`` runs it on a background thread."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        function: UsbFunction,
        address: tuple[str, int] = ("0.0.0.0", DEFAULT_PORT),
        busid: str = DEFAULT_BUSID,
    ) -> None:
        check_busid(busid)
        super().__init__(address, _Handler)
        self.function = function
        self.busid = busid
        self.lock = threading.Lock()  # guards the function and the Device behind it
        self.interface_class = (0xEF, 0x09, 0x01)  # the OBMF-ICP interface, see simulator/usb.py
        self._session: _Session | None = None  # the attached host, if any
        self._stopping = False
        self._session_ended = threading.Condition(self.lock)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> threading.Thread:
        thread = threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        return thread

    def stop(self) -> None:
        """Stop serving (``start`` was called), then ``close``."""
        with self.lock:
            self._stopping = True
        self.shutdown()
        self.close()

    def close(self) -> None:
        """Close the listening socket and end the session of the attached host, if there is
        one.  For a server that ``serve_forever`` ran on the calling thread: ``stop`` is for one
        that ``start`` runs."""
        with self.lock:
            self._stopping = True
            session = self._session
        self.server_close()
        if session is not None:
            session.close()
            with self._session_ended:
                self._session_ended.wait_for(lambda: self._session is None, STOP_TIMEOUT_S)

    def claim(self, session: _Session) -> str | None:
        """Give the device to ``session``.  Returns why not, or ``None`` when it has it.

        Whether the Device is on the bus and whether another host has it are decided together,
        under the lock that ``detach`` takes: a host that detaches because of a ``disconnect
        stay`` leaves the Device off the bus before the next host can ask.
        """
        with self.lock:
            if self._stopping:
                return "the server is stopping"
            if self._session is not None:
                return "busy"
            if self.function.faults.off_bus:
                return "the Device is off the bus (send connect)"
            self._session = session
            return None

    def release(self, session: _Session) -> None:
        """``session`` has ended: the device is free for the next host."""
        with self._session_ended:
            if self._session is session:
                self._session = None
            self._session_ended.notify_all()

    def device_record(self) -> bytes:
        """The 312-byte device description that ``usbip list`` and ``usbip attach`` read."""
        usb = self.function.usb
        return DEVICE_RECORD.pack(
            f"/sys/devices/simulator/usb{BUS_NUMBER}/{self.busid}".encode(),
            self.busid.encode(),
            BUS_NUMBER, DEVICE_NUMBER, SPEED_CODE[self.function.packet_size],
            usb.vendor_id, usb.product_id, 0x0100,  # bcdDevice
            0, 0, 0,  # device class, subclass, protocol: the interface says what it is
            0, 1, 1,  # bConfigurationValue (not configured yet), configurations, interfaces
        )  # fmt: skip
