# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""usbmon, the kernel's own USB capture, as a ``UsbCapture``.

usbmon has two interfaces, and this module reads both.  The binary one (``/dev/usbmon<bus>``,
needs ``modprobe usbmon`` and root) is the better: it keeps the whole transfer, has 64-bit
timestamps, and carries the URB's transfer flags, so it shows ``URB_ZERO_PACKET``.  The text one
(below, needs debugfs) is the fallback.  ``UsbmonCapture`` uses the binary one when its device
node exists.
It reads that node with the ``MON_IOCX_GETX`` ioctl, one event at a time: ``read()`` gives a
shorter header, without the transfer flags.

usbmon reports every URB the host controller driver handles, so unlike a libusb tap it sees what
the *kernel driver* sends and reads.  The text interface (``/sys/kernel/debug/usb/usbmon/<bus>u``,
needs ``mount -t debugfs`` and root) prints one line per event::

    ffff8a1c3b2d1a80 3575914555 S Bo:1:004:1 -115 12 = 01000800 00000600
    ffff8a1c3b2d1a80 3575914900 C Bo:1:004:1 0 12 >
    ffff8a1c3b2d1b40 3575915100 C Bi:1:004:2 0 8 = 01800400 00000000

    URB tag, time in microseconds, S submit / C complete / E error,
    <type><direction>:<bus>:<device>:<endpoint>, status, length, <data tag> <data words>

What this capture is, and is not:

* One ``Packet`` is one URB, not one USB packet.  A message that spans several packets is one
  packet here; usbmon cannot show the packet boundaries or the zero-length packet the host
  controller adds on its own.  A driver sets ``URB_ZERO_PACKET`` for a message that ends on a
  packet boundary.  Only the binary interface carries that flag; ``bulk_out_messages`` turns the
  URBs back into messages with the packets the controller is asked to send.  That shows what the
  driver *asked for*: that the controller then sends the zero-length packet is not observed.
  The text interface has no flag, so ``shows_zero_length_packets`` is False there and
  TS-DRV-USB-001 skips.
* The text format keeps at most 32 bytes of each transfer.  ``length`` says how many there were.
  A message header (4 bytes), an MMIO header and an address (6 bytes) always fit.  The binary
  format keeps the whole transfer, up to a fifth of its ring buffer: a larger URB is cut, which
  ``UsbmonPacket.is_truncated`` and ``UsbmonCapture.truncated_transfers`` show.
* The binary ring drops events when the reader falls behind.  The capture reads the kernel's count
  of dropped events before it closes the file; a capture that lost events, or whose reader
  stopped on an error, raises ``UsbError`` from every result accessor and from ``__exit__``
  (unless the test body raised first), so it never yields a measurement from partial data.

Bulk OUT is recorded when it is submitted; Bulk IN and Interrupt IN when they complete, with data.
Each packet is a ``UsbmonPacket``: a ``Packet`` that also has the full ``length`` of the transfer.
"""

from __future__ import annotations

import ctypes
import fcntl
import os
import select
import struct
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from utils.usb.usb import BulkMessage, Packet, UsbError, UsbLocation

USBMON_ROOT = Path("/sys/kernel/debug/usb/usbmon")
BINARY_ROOT = Path("/dev")  # holds usbmon<bus>, made by udev once the usbmon module is loaded
# struct usbmon_packet of Documentation/usb/usbmon.rst, 64 bytes: id, type, xfer_type, epnum,
# devnum, busnum, flag_setup, flag_data, ts_sec, ts_usec, status, length, len_cap, setup,
# interval, start_frame, xfer_flags, ndesc.  The data (len_cap bytes) follows the header.
BINARY_HEADER = struct.Struct("<QBBBBHBBqiiII8siiII")
# ``read()`` on /dev/usbmon<bus> gives the older 48-byte header, which stops before xfer_flags, and
# the kernel only fills in the 64 bytes above through the MON_IOCX_GETX ioctl.  Reading the file
# as 64-byte records takes the second record's header from the wrong place.
MON_IOC_MAGIC = 0x92
MON_IOCX_GETX_NUMBER = 10
MON_IOCG_STATS_NUMBER = 3
# struct mon_bin_stats: events queued, and events dropped since the last MON_IOCG_STATS.
MON_BIN_STATS = struct.Struct("=II")
URB_ZERO_PACKET = 0x0040  # urb->transfer_flags: end a Bulk OUT with a zero-length packet
_BINARY_TRANSFER = {0: "Z", 1: "I", 2: "C", 3: "B"}  # isochronous, interrupt, control, bulk
READ_CHUNK = 65536
POLL_S = 0.02
SETTLE_S = 0.1  # events still in flight when the block ends
TEXT_DATA_LIMIT = 32  # bytes of data per event in the text interface


class _MonBinGet(ctypes.Structure):
    """``struct mon_bin_get``: where the kernel is to put one event's header and data."""

    _fields_ = (
        ("header", ctypes.c_void_p),
        ("data", ctypes.c_void_p),
        ("capacity", ctypes.c_size_t),
    )


IOC_WRITE = 1  # the direction bits of an ioctl number: the caller writes to the kernel
IOC_READ = 2  # ... or the kernel writes to the caller


def _ioctl_number(direction: int, magic: int, number: int, size: int) -> int:
    """``_IOC(direction, magic, number, size)`` of Linux (the layout of arm, arm64 and x86)."""
    return (direction << 30) | (size << 16) | (magic << 8) | number


MON_IOCX_GETX = _ioctl_number(
    IOC_WRITE, MON_IOC_MAGIC, MON_IOCX_GETX_NUMBER, ctypes.sizeof(_MonBinGet)
)
MON_IOCG_STATS = _ioctl_number(IOC_READ, MON_IOC_MAGIC, MON_IOCG_STATS_NUMBER, MON_BIN_STATS.size)


def read_record(descriptor: int) -> bytes:
    """The next event of a usbmon binary file, 64-byte header and then the captured data.

    Raises ``BlockingIOError`` when no event waits and the file is not blocking.
    """
    header = ctypes.create_string_buffer(BINARY_HEADER.size)
    data = ctypes.create_string_buffer(READ_CHUNK)
    request = _MonBinGet(ctypes.addressof(header), ctypes.addressof(data), READ_CHUNK)
    fcntl.ioctl(descriptor, MON_IOCX_GETX, bytes(request))
    captured = BINARY_HEADER.unpack_from(header.raw)[12]  # len_cap
    return header.raw + data.raw[:captured]


def read_dropped_count(descriptor: int) -> int:
    """How many events the kernel dropped from the ring since this was last asked.

    The kernel resets the count on each call, so the capture asks once, before it closes the file.
    Raises ``OSError`` when the file does not answer (it is not a usbmon binary node).
    """
    answer = bytearray(MON_BIN_STATS.size)
    fcntl.ioctl(descriptor, MON_IOCG_STATS, answer, True)
    _queued, dropped = MON_BIN_STATS.unpack(answer)
    return dropped


@dataclass(frozen=True)
class UsbmonPacket(Packet):
    """One URB: its data (at most 32 bytes in the text interface) and its real length."""

    length: int = 0
    status: int = 0
    zero_packet: bool = False  # URB_ZERO_PACKET (binary interface only; False if not shown)

    @property
    def is_zlp(self) -> bool:
        return self.length == 0

    @property
    def is_truncated(self) -> bool:
        """True when the capture kept fewer bytes than the URB carried."""
        return len(self.data) < self.length


@dataclass(frozen=True)
class UsbmonEvent:
    """One parsed line of the usbmon text format."""

    tag: str
    time_us: int
    event: str  # "S", "C" or "E"
    transfer: str  # "B" bulk, "I" interrupt, "C" control, "Z" isochronous
    direction: str  # "i" or "o"
    bus: int
    device: int
    endpoint: int
    status: int | str  # a number, or "s" for a control setup
    length: int
    data: bytes
    setup: bytes | None  # the 8 bytes of a control setup packet
    flags: int = 0  # the URB's transfer flags (binary interface only)


def parse_line(line: str) -> UsbmonEvent | None:
    """One line of the text format, or ``None`` for a line that is not an event."""
    words = line.split()
    if len(words) < 6:
        return None
    tag, time_text, event, address = words[:4]
    parts = address.split(":")
    if len(parts) != 4 or event not in ("S", "C", "E") or len(parts[0]) != 2:
        return None
    try:
        time_us = int(time_text)
        bus, device, endpoint = (int(part) for part in parts[1:])
    except ValueError:
        return None
    rest = words[4:]
    setup = None
    status: int | str
    if parts[0][0] == "C" and rest and rest[0] == "s":
        # a control setup: s <bmRequestType> <bRequest> <wValue> <wIndex> <wLength> <length> ...
        if len(rest) < 7:
            return None
        setup = _setup_bytes(rest[1:6])
        status, rest = "s", rest[6:]
    else:
        status, rest = _status(rest[0]), rest[1:]
    if not rest:
        return None
    try:
        length = int(rest[0])
    except ValueError:
        return None
    data = b""
    if len(rest) > 1 and rest[1] == "=":
        data = bytes.fromhex("".join(rest[2:]))
    return UsbmonEvent(
        tag,
        time_us,
        event,
        parts[0][0],
        parts[0][1],
        bus,
        device,
        endpoint,
        status,
        length,
        data,
        setup,
    )


def parse_binary(stream: bytes) -> tuple[list[UsbmonEvent], bytes]:
    """The events in a stretch of the binary interface, and the bytes of a record not complete
    yet (keep them and add the next read to them)."""
    events: list[UsbmonEvent] = []
    position = 0
    while len(stream) - position >= BINARY_HEADER.size:
        (ident, kind, transfer, endpoint, device, bus, flag_setup, _, seconds, microseconds,
         status, length, captured, setup, _, _, flags, _) = BINARY_HEADER.unpack_from(
            stream, position
        )  # fmt: skip
        end = position + BINARY_HEADER.size + captured
        if len(stream) < end:
            break
        data = stream[position + BINARY_HEADER.size : end]
        position = end
        if kind not in b"SCE":
            continue
        has_setup = chr(kind) == "S" and transfer == 2 and flag_setup == 0
        events.append(
            UsbmonEvent(
                tag=str(ident),
                time_us=seconds * 1_000_000 + microseconds,
                event=chr(kind),
                transfer=_BINARY_TRANSFER[transfer],
                direction="i" if endpoint & 0x80 else "o",
                bus=bus,
                device=device,
                endpoint=endpoint & 0x7F,
                status=status,
                length=length,
                data=data,
                setup=setup if has_setup else None,
                flags=flags,
            )
        )
    return events, stream[position:]


def _status(word: str) -> int | str:
    """The status word is a number, or ``-115:`` style text on some kernels; keep what parses."""
    head = word.split(":")[0]
    try:
        return int(head)
    except ValueError:
        return word


def _setup_bytes(fields: list[str]) -> bytes:
    request_type, request, value, index, length = (int(field, 16) for field in fields)
    return (
        bytes([request_type, request])
        + value.to_bytes(2, "little")
        + index.to_bytes(2, "little")
        + length.to_bytes(2, "little")
    )


@dataclass(frozen=True)
class InTransfer:
    """One Bulk IN transfer: when the driver submitted it and when it ended.

    ``completed_s`` is ``None`` for a transfer that had not ended when the capture stopped: a
    read the driver was still waiting on."""

    submitted_s: float
    completed_s: float | None
    status: int | None


def in_transfers_of(
    events: list[UsbmonEvent], bus: int, device: int, start_us: int = 0
) -> list[InTransfer]:
    """Every Bulk IN transfer of the device, a submit event paired with its completion by tag.

    A transfer that was submitted before the capture began has no submit event and is not here.
    """
    transfers: list[InTransfer] = []
    open_by_tag: dict[str, int] = {}  # tag of a submitted transfer -> its place in ``transfers``
    for event in events:
        if event.bus != bus or event.device != device:
            continue
        if event.transfer != "B" or event.direction != "i":
            continue
        seconds = max(event.time_us - start_us, 0) / 1e6
        if event.event == "S":
            open_by_tag[event.tag] = len(transfers)
            transfers.append(InTransfer(seconds, None, None))
        elif event.tag in open_by_tag:
            place = open_by_tag.pop(event.tag)
            status = event.status if isinstance(event.status, int) else None
            transfers[place] = InTransfer(transfers[place].submitted_s, seconds, status)
    return transfers


def packets_of(
    events: list[UsbmonEvent], bus: int, device: int, start_us: int = 0
) -> dict[str, list[UsbmonPacket]]:
    """Sort the events of one device into the packet lists a ``UsbCapture`` offers.

    Bulk OUT is taken from the submit event, Bulk IN and Interrupt IN from the completion that
    carries data (a completion with no data and status 0 is a zero-length transfer, kept).
    Times are seconds from the first event of the capture.
    """
    lists: dict[str, list[UsbmonPacket]] = {
        "bulk_in": [],
        "bulk_out": [],
        "interrupt_in": [],
        "control": [],
    }
    for event in events:
        if event.bus != bus or event.device != device:
            continue
        seconds = max(event.time_us - start_us, 0) / 1e6
        status = event.status if isinstance(event.status, int) else 0
        if event.transfer == "C" and event.event == "S" and event.setup is not None:
            lists["control"].append(UsbmonPacket(event.setup, seconds, 8, 0))
        elif event.transfer == "B" and event.direction == "o" and event.event == "S":
            lists["bulk_out"].append(
                UsbmonPacket(
                    event.data, seconds, event.length, status, bool(event.flags & URB_ZERO_PACKET)
                )
            )
        elif event.transfer == "B" and event.direction == "i" and event.event == "C":
            if status == 0:
                lists["bulk_in"].append(UsbmonPacket(event.data, seconds, event.length, status))
        elif event.transfer == "I" and event.direction == "i" and event.event == "C":
            if status == 0:
                lists["interrupt_in"].append(UsbmonPacket(event.data, seconds, event.length, 0))
    return lists


def _truncation_message(kept: int, length: int, binary: bool) -> str:
    cut = f"the capture kept {kept} of {length} bytes of a URB"
    if binary:
        return (
            f"{cut}: binary usbmon keeps at most a fifth of its ring buffer for one transfer; "
            "enlarge the buffer (MON_IOCT_RING_SIZE) or send smaller messages"
        )
    return f"{cut}: use the binary usbmon interface (modprobe usbmon, /dev/usbmon<bus>)"


def bulk_out_messages(
    packets: Sequence[Packet], max_packet_size: int, binary: bool = False
) -> list[BulkMessage]:
    """The Bulk OUT messages in a list of URBs, each with the packets that carry it.

    The driver sends one message in one URB, so a URB is a message.  The controller cuts it into
    ``max_packet_size`` packets, and adds a zero-length packet when the URB asks for one
    (``URB_ZERO_PACKET``) and the length is an exact multiple of the packet size.  A zero-length
    URB that follows an exactly full message is that message's ending, the other way to send it.
    A full last packet with no zero-length packet leaves the message ``unfinished``.

    A URB whose data the capture cut short cannot be cut into packets: raises ``UsbError``.
    ``binary`` only chooses the advice in that message (the binary interface keeps at most a fifth
    of its ring buffer per URB, the text one 32 bytes).
    """
    built: list[tuple[list[Packet], bool]] = []  # a message's packets, ended by a ZLP
    for packet in packets:
        length = packet.length if isinstance(packet, UsbmonPacket) else len(packet.data)
        if length != len(packet.data):
            raise UsbError(_truncation_message(len(packet.data), length, binary))
        asked = isinstance(packet, UsbmonPacket) and packet.zero_packet
        if length == 0:
            ends_the_last_message = False
            if built:
                last_pieces, last_ended = built[-1]
                last_length = sum(len(piece.data) for piece in last_pieces)
                ends_the_last_message = not last_ended and last_length % max_packet_size == 0
            if ends_the_last_message:
                last_pieces.append(Packet(b"", packet.timestamp_s))
                built[-1] = (last_pieces, True)
            else:
                built.append(([Packet(b"", packet.timestamp_s)], True))
            continue
        pieces = [
            Packet(packet.data[start : start + max_packet_size], packet.timestamp_s)
            for start in range(0, length, max_packet_size)
        ]
        ended = asked and length % max_packet_size == 0
        if ended:
            pieces.append(Packet(b"", packet.timestamp_s))
        built.append((pieces, ended))
    return [
        BulkMessage(
            tuple(pieces),
            ended_by_zlp=ended,
            unfinished=not ended and len(pieces[-1].data) == max_packet_size,
        )
        for pieces, ended in built
    ]


class UsbmonCapture:
    """``UsbCapture`` over usbmon.  Use it as a context manager, around the part of a test whose
    traffic is wanted.

    The reader thread starts before the block's first statement and stops after the events that
    were already in flight when the block ended (``SETTLE_S``).  Everything it recorded since the
    last ``__enter__`` is available after the block, and during it.
    """

    # The class says what the text interface can do; an instance on the binary interface says more.
    shows_zero_length_packets = False  # URBs, not packets, and no URB_ZERO_PACKET flag
    keeps_whole_transfers = False  # the text format keeps 32 bytes of each transfer
    # (the binary one keeps a transfer up to a fifth of its ring: ``truncated_transfers``)

    def __init__(
        self,
        location: UsbLocation,
        root: Path = USBMON_ROOT,
        binary_root: Path = BINARY_ROOT,
        binary: bool | None = None,
        sysfs_root: Path = Path("/sys/bus/usb/devices"),
    ) -> None:
        """``binary`` None picks the binary interface when ``/dev/usbmon<bus>`` exists."""
        self.location = location
        self._root = root
        self._binary_root = binary_root
        self._sysfs_root = sysfs_root
        if binary is None:
            binary = (binary_root / f"usbmon{location.bus}").exists()
        self.binary = binary
        self.shows_zero_length_packets = binary  # the URB's flag says a ZLP was asked for
        self.keeps_whole_transfers = binary
        self._events: list[UsbmonEvent] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._started_us = 0
        self._device = 0
        self._bytes_read = 0
        self._reader_error: BaseException | None = None  # why the reader stopped, if it failed
        self._dropped_events = 0  # events the kernel's ring lost (binary interface)

    # ---- context manager
    def __enter__(self) -> UsbmonCapture:
        if self.binary:
            path = self._binary_root / f"usbmon{self.location.bus}"
            hint = (
                "modprobe usbmon; be root or in the udev rule's group "
                "(README.md, 'Setup: run without sudo')"
            )
        else:
            path = self._root / f"{self.location.bus}u"
            hint = "modprobe usbmon, mount -t debugfs none /sys/kernel/debug, and run as root"
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as error:
            raise UsbError(f"cannot read {path}: {error} ({hint})") from error
        # The reader owns the descriptor once it runs; until then this method does.
        try:
            self._device = device_number(self.location, self._sysfs_root)
            self._events = []
            self._started_us = 0
            self._bytes_read = 0
            self._reader_error = None
            self._dropped_events = 0
            self._stop.clear()
            reader = threading.Thread(
                target=self._read_until_stopped,
                args=(descriptor, self._chunk_reader(), self._chunk_consumer()),
                daemon=True,
            )
            reader.start()
        except BaseException:
            os.close(descriptor)
            raise
        self._reader = reader
        return self

    def __exit__(self, exc_type: object, *_: object) -> None:
        time.sleep(SETTLE_S)
        self._stop.set()
        if self._reader is not None:
            self._reader.join()
            self._reader = None
        if exc_type is None:  # a failure of the test body is the more useful one: keep it
            self._require_intact()

    def _chunk_reader(self) -> Callable[[int], bytes]:
        if self.binary:
            return read_record
        return lambda descriptor: os.read(descriptor, READ_CHUNK)

    def _chunk_consumer(self) -> Callable[[bytes], None]:
        """What turns one chunk the reader read into events: binary records are whole, text
        chunks end anywhere, so the text consumer keeps the unfinished last line for the next."""
        if self.binary:
            return lambda record: self._add_events(parse_binary(record)[0])
        pending = ""

        def consume_text(chunk: bytes) -> None:
            nonlocal pending
            *complete, pending = (pending + chunk.decode(errors="replace")).split("\n")
            self._add_events([event for line in complete if (event := parse_line(line))])

        return consume_text

    def _read_until_stopped(
        self, descriptor: int, read: Callable[[int], bytes], consume: Callable[[bytes], None]
    ) -> None:
        """The reader thread: read, parse and record until the capture is stopped.

        Any failure (the read, the parser, the dropped-event count) ends the capture and is kept in
        ``_reader_error``: events after it would be missing, so the results must not be used.
        """
        try:
            while not self._stop.is_set():
                ready, _, _ = select.select([descriptor], [], [], POLL_S)
                if not ready:
                    continue
                try:
                    chunk = read(descriptor)
                except BlockingIOError:
                    continue
                self._bytes_read += len(chunk)
                consume(chunk)
            if self.binary:
                self._dropped_events += read_dropped_count(descriptor)
        except Exception as error:  # noqa: BLE001 - whatever stopped the reader fails the capture
            self._reader_error = error
        finally:
            os.close(descriptor)

    def _add_events(self, events: list[UsbmonEvent]) -> None:
        with self._lock:
            for event in events:
                if not self._started_us:
                    self._started_us = event.time_us
                self._events.append(event)

    def _require_intact(self) -> None:
        """Raise ``UsbError`` when the capture may have missed events.  An answer built from it
        could show a gap, or a read still pending, that never happened."""
        if self._reader_error is not None:
            raise UsbError(
                f"the usbmon reader stopped on {type(self._reader_error).__name__}: "
                f"{self._reader_error}; events after that are missing ({self.describe()})"
            ) from self._reader_error
        if self._dropped_events:
            raise UsbError(
                f"usbmon dropped {self._dropped_events} events because its ring buffer was full, "
                "so the capture is incomplete (a completion may be missing for a submit that is "
                "shown as pending); enlarge the buffer or capture less traffic "
                f"({self.describe()})"
            )

    # ---- results (each raises ``UsbError`` when the capture is incomplete, see _require_intact)
    def _packets(self, kind: str) -> list[UsbmonPacket]:
        self._require_intact()
        with self._lock:
            events = list(self._events)
            started = self._started_us
        return packets_of(events, self.location.bus, self._device, started)[kind]

    def bulk_in(self) -> list[Packet]:
        return list(self._packets("bulk_in"))

    def bulk_out(self) -> list[Packet]:
        return list(self._packets("bulk_out"))

    def interrupt_in(self) -> list[Packet]:
        return list(self._packets("interrupt_in"))

    def control_requests(self) -> list[bytes]:
        return [packet.data for packet in self._packets("control")]

    def bulk_out_messages(self, max_packet_size: int) -> list[BulkMessage]:
        """The Bulk OUT messages, with the packets that carry each (see ``bulk_out_messages``)."""
        return bulk_out_messages(self._packets("bulk_out"), max_packet_size, self.binary)

    def truncated_transfers(self) -> list[UsbmonPacket]:
        """The Bulk and Interrupt transfers whose data the capture cut short.  A check that
        compares payload bytes needs this to be empty; one that only needs timing does not."""
        return [
            packet
            for kind in ("bulk_out", "bulk_in", "interrupt_in")
            for packet in self._packets(kind)
            if packet.is_truncated
        ]

    def events_seen(self) -> int:
        """How many events the reader has recorded so far (of every device on the bus)."""
        with self._lock:
            return len(self._events)

    def describe(self) -> str:
        """What the last capture recorded, for a failure message: which interface, and how many
        events of which devices.  An empty capture of the right device says the wrong bus or
        device number was read; events of other devices only say the filter dropped them."""
        with self._lock:
            events = list(self._events)
        seen = Counter(
            (event.bus, event.device, event.transfer + event.direction) for event in events
        )
        counts = ", ".join(
            f"bus {bus} device {device} {kind}: {count}"
            for (bus, device, kind), count in sorted(seen.items())
        )
        interface = "binary" if self.binary else "text"
        return (
            f"usbmon {interface} interface, wanted bus {self.location.bus} device {self._device}"
            f" ({self.location.sysfs_name}); {len(events)} events"
            + (f": {counts}" if counts else "")
            + f"; read {self._bytes_read} bytes"
            + (f"; the read failed: {self._reader_error}" if self._reader_error else "")
            + (
                f"; the kernel dropped {self._dropped_events} events"
                if self._dropped_events
                else ""
            )
        )

    def bulk_in_transfers(self) -> list[InTransfer]:
        """Every Bulk IN transfer submitted during the capture, with its completion if any.

        A completion the ring dropped would leave its submit looking like a read still pending,
        so a capture that lost events raises ``UsbError`` here instead."""
        self._require_intact()
        with self._lock:
            events = list(self._events)
            started = self._started_us
        return in_transfers_of(events, self.location.bus, self._device, started)


def device_number(location: UsbLocation, sysfs: Path = Path("/sys/bus/usb/devices")) -> int:
    """The USB device address usbmon names the device by (``devnum`` in sysfs)."""
    device = location.sysfs_name.split(":", 1)[0]
    try:
        return int((sysfs / device / "devnum").read_text().strip())
    except (OSError, ValueError) as error:
        raise UsbError(f"cannot read the device number of {device}: {error}") from error
