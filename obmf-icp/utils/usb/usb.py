# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""USB access for the OBMF-ICP QA suite: wire (libusb), driver (sysfs) and capture.

This module moves bytes and reads descriptors.  It knows nothing about OBMF-ICP messages: building
and parsing them is ``utils/obmf``, which depends on this module and not the other way round.

Three ways to look at the same Device, kept apart on purpose:

* wire:    libusb with the kernel driver detached.  Full control of every packet.
* driver:  the kernel driver stays bound.  Read-only view through sysfs and the Linux clients
           (``utils/linux``).
* capture: packet capture with timestamps (``capture.py``).

``WireInterface`` is written against a small ``Transport``.  ``libusb.py`` is the transport for
real hardware; ``simulator/bench.py`` has one for the simulated USB hub, so the suite can run
on a laptop.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from utils.device_config import UsbId
from utils.params import IDLE_WINDOW_S, RESPONSE_BOUND_S

from .descriptors import (
    OBMF_CLASS_TRIPLE,
    ConfigurationDescriptor,
    DescriptorType,
    DeviceDescriptor,
    Direction,
    FunctionalDescriptor,
    InterfaceBlock,
    TransferType,
    find_obmf_interface,
    parse_configuration,
    parse_device_descriptor,
)

# The error types live in errors.py; they are imported here too, for the tests' one import.
from .errors import UsbError, UsbTimeout
from .errors import UsbStall as UsbStall

# How long a read waits for a response.  A response is allowed RESPONSE_BOUND_S, so a read that
# gives up earlier would report a Device that is within its bound as silent; the margin is for the
# Host's own scheduling between the end of the request and the start of the read.
RESPONSE_MARGIN_S = 0.25
RESPONSE_READ_TIMEOUT_S = RESPONSE_BOUND_S + RESPONSE_MARGIN_S
# Stale data on Bulk IN is dropped until the pipe has been quiet this long, for at most the limit.
STALE_QUIET_S = 0.3
STALE_LIMIT_S = 3.0
# Longest wait for the next packet of a message whose first packet has already arrived.
PACKET_GAP_S = 0.5

SYSFS_USB_DEVICES = Path("/sys/bus/usb/devices")


class Speed(Enum):
    LOW = "low"
    FULL = "full"
    HIGH = "high"
    SUPER = "super"


# wMaxPacketSize of the bulk endpoints (USB §5.3.1, §5.3.2) and bInterval of the interrupt
# endpoints (USB §5.3.3, §5.3.4) that the class allows at each speed.
BULK_PACKET_SIZES: dict[Speed, tuple[int, ...]] = {Speed.FULL: (8, 16, 32, 64), Speed.HIGH: (512,)}
INTERRUPT_INTERVALS: dict[Speed, tuple[int, int]] = {  # inclusive range of bInterval
    Speed.FULL: (1, 255),
    Speed.HIGH: (1, 16),
}


@dataclass(frozen=True)
class UsbLocation:
    """Where the OBMF-ICP interface sits."""

    bus: int
    ports: tuple[int, ...]
    sysfs_name: str  # e.g. "1-2:1.0"

    @property
    def interface_number(self) -> int:
        """The part after the last dot of ``sysfs_name``; 0 when the name has none."""
        _, _, interface = self.sysfs_name.rpartition(".")
        return int(interface) if interface.isdigit() and ":" in self.sysfs_name else 0


@dataclass(frozen=True)
class Packet:
    """One USB packet (bulk) or one transfer (interrupt), with its capture time."""

    data: bytes
    timestamp_s: float

    @property
    def is_zlp(self) -> bool:
        return not self.data


@dataclass(frozen=True)
class BulkMessage:
    """One OBMF-ICP message from Bulk IN: its packets and how it ended.

    A message ends with a short packet, or with a zero-length packet when its length is an
    exact multiple of wMaxPacketSize.  A zero-length packet on its own is a message with no data.
    """

    packets: tuple[Packet, ...]
    ended_by_zlp: bool
    unfinished: bool = False  # the last packet was full and no ending packet followed

    @property
    def data(self) -> bytes:
        """All the bytes of the message, packets joined."""
        return b"".join(packet.data for packet in self.packets)


# ---------------------------------------------------------------- discovery


def _parse_sysfs_name(name: str) -> UsbLocation:
    """``1-2.5:1.0`` is bus 1, ports (2, 5), interface 0 of configuration 1."""
    match = re.fullmatch(r"(\d+)-(\d+(?:\.\d+)*):\d+\.\d+", name)
    if match is None:
        raise UsbError(f"{name!r} is not a USB interface name such as 1-2.5:1.0")
    return UsbLocation(
        bus=int(match[1]), ports=tuple(int(port) for port in match[2].split(".")), sysfs_name=name
    )


def _read_hex(path: Path) -> int | None:
    try:
        return int(path.read_text().strip(), 16)
    except (OSError, ValueError):
        return None


def _usb_id_of(interface_dir: Path) -> UsbId | None:
    """``idVendor:idProduct`` of the USB device that owns the interface, from sysfs."""
    device_dir = interface_dir.parent / interface_dir.name.split(":", 1)[0]
    vendor_id, product_id = (
        _read_hex(device_dir / "idVendor"),
        _read_hex(device_dir / "idProduct"),
    )
    if vendor_id is None or product_id is None:
        return None
    return UsbId(vendor_id, product_id)


def find_obmf_interfaces(
    usb_path: str | None = None, root: Path = SYSFS_USB_DEVICES, usb_id: UsbId | None = None
) -> list[UsbLocation]:
    """Every interface with the OBMF-ICP class triple, or the one named by ``usb_path``.

    With ``usb_id`` (the VID:PID of the device config) only interfaces of a USB device with that
    ID are returned, and an interface named by ``usb_path`` that belongs to another device is an
    error: the tests would otherwise run against the wrong Device.
    """
    if usb_path is not None:
        if not (root / usb_path).is_dir():
            raise UsbError(f"no USB interface {usb_path!r} in {root}")
        found_id = _usb_id_of(root / usb_path)
        if usb_id is not None and found_id not in (None, usb_id):
            raise UsbError(
                f"USB interface {usb_path} is device {found_id}, the device config expects {usb_id}"
            )
        return [_parse_sysfs_name(usb_path)]
    found = []
    for entry in sorted(root.glob("*:*")):
        triple = tuple(
            _read_hex(entry / name)
            for name in ("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol")
        )
        if triple == OBMF_CLASS_TRIPLE and usb_id in (None, _usb_id_of(entry)):
            found.append(_parse_sysfs_name(entry.name))
    return found


def claimed_speeds(device: DeviceDescriptor) -> list[Speed]:
    """Speeds the Device claims, from bcdUSB: 1.1 is full speed, 2.0 is full and high.

    A USB 3 device claims super speed and falls back to high speed, not to full speed.
    """
    if device.bcd_usb >= 0x0300:
        return [Speed.HIGH, Speed.SUPER]
    if device.bcd_usb >= 0x0200:
        return [Speed.FULL, Speed.HIGH]
    return [Speed.FULL]


# --------------------------------------------------------------------- wire


class Transport(Protocol):
    """The few USB operations that ``WireInterface`` needs.  One instance is one connection."""

    @property
    def speed(self) -> Speed: ...

    def open(self) -> None:
        """Detach the kernel driver (if any) and claim the interface."""

    def close(self) -> None:
        """Release the interface; give it back to the kernel driver."""

    def reopen(self) -> None:
        """Claim the interface again after the Device went away and came back (a power cycle).

        Finds the Device again, waiting for it to enumerate; a handle from before is of no use.
        """

    def get_descriptor(self, descriptor_type: int, index: int, lang_id: int, length: int) -> bytes:
        """GET_DESCRIPTOR on the default control pipe."""
        ...

    def bulk_out(self, endpoint: int, data: bytes) -> None:
        """One Bulk OUT transfer.  Empty ``data`` is a zero-length packet."""

    def bulk_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        """One Bulk IN transfer of up to ``length`` bytes; ``None`` when nothing arrives."""
        ...

    def interrupt_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        """One Interrupt IN transfer; ``None`` when nothing arrives."""
        ...

    def interrupt_out(self, endpoint: int, data: bytes) -> None:
        """One Interrupt OUT transfer: the whole message in one transfer."""

    def endpoint_halted(self, endpoint: int) -> bool: ...

    def clear_halt(self, endpoint: int) -> None: ...

    def reset(self) -> None:
        """USB port reset.  Waits for the Device to enumerate again and claims the interface."""


# A tap sees every packet the interface moves: kind is "bulk_in", "bulk_out", "interrupt_in"
# or "control" (the 8-byte setup packet of a control request).
Tap = Callable[[str, Packet], None]


class WireInterface(AbstractContextManager["WireInterface"]):
    """An OBMF-ICP interface claimed through libusb.

    Entering detaches the kernel driver and claims the interface; leaving releases it and
    re-binds the driver.  The wire and driver suites must never run at the same time.

    ``discard_stale=True`` reads and drops whatever arrives on Bulk IN on initial entry only,
    until the pipe has been quiet for ``STALE_QUIET_S``.  The driver may have had
    requests outstanding when it was detached, or it may still be running its discovery; their
    responses would otherwise be taken for the answers to the first requests of the test.  What
    was dropped stays in ``discarded`` for the one who wants to know.
    """

    location: UsbLocation | None

    def __init__(
        self,
        transport: Transport,
        location: UsbLocation | None = None,
        *,
        discard_stale: bool = False,
    ) -> None:
        self.transport = transport
        self.location = location
        self.discarded: list[BulkMessage] = []
        # Requests of the Device's that a read for a response passed over.  Nobody has answered
        # them yet; the owner of the channel does (``UartLine.drain``).
        self.passed_over: list[BulkMessage] = []
        self._discard_stale = discard_stale
        self._taps: list[Tap] = []
        self._block: InterfaceBlock | None = None

    def __enter__(self) -> WireInterface:
        self.transport.open()
        try:
            self._start_clean()
        except BaseException:
            self.transport.close()  # Python does not call __exit__ when __enter__ raises
            raise
        return self

    def _start_clean(self) -> None:
        """Begin a session the way a Host does when it finds a Device that has been in use.

        Only a flush (CLEAR_FEATURE(ENDPOINT_HALT), class spec §8.2) or a bus reset frees a
        channel from a request of the Device's that nobody answered, because the Device sends
        one at a time.  An earlier test or the kernel driver may have left one.  Whatever is
        still on Bulk IN afterwards is dropped and kept in ``discarded``.
        """
        if self._discard_stale:
            self.flush_endpoints()
            self._discard_stale_messages()
        else:
            self.discarded = []

    def flush_endpoints(self) -> None:
        """CLEAR_FEATURE(ENDPOINT_HALT) on every Bulk and Interrupt endpoint of the interface.

        Each endpoint flushes the requests that the Device sent on it, so a notification that
        waits on Interrupt IN for an answer is forgotten only by clearing that endpoint.
        """
        endpoints = self.obmf_interface().endpoints
        for transfer_type in (TransferType.BULK, TransferType.INTERRUPT):
            for direction in (Direction.OUT, Direction.IN):
                for endpoint in endpoints(transfer_type, direction):
                    self.clear_halt(endpoint.b_endpoint_address)

    def _discard_stale_messages(self) -> None:
        """Read Bulk IN until it is quiet; keep what was read in ``discarded``.

        A stale message may itself be broken (a full last packet and nothing after it), so an
        unfinished one is dropped like any other instead of failing the claim."""
        self.discarded = self._read_until_quiet()

    def _read_until_quiet(self) -> list[BulkMessage]:
        """Every message Bulk IN delivers until it has been quiet for ``STALE_QUIET_S``, but for
        no longer than ``STALE_LIMIT_S``; a broken message is kept, marked ``unfinished``."""
        dropped: list[BulkMessage] = []
        deadline = time.monotonic() + STALE_LIMIT_S
        while time.monotonic() < deadline:
            arrived = self.bulk_in_messages(STALE_QUIET_S, allow_unfinished=True)
            if not arrived:
                break
            dropped.extend(arrived)
        return dropped

    def __exit__(self, *exc: object) -> None:
        self.transport.close()

    def add_tap(self, tap: Tap) -> None:
        self._taps.append(tap)

    def remove_tap(self, tap: Tap) -> None:
        self._taps.remove(tap)

    def _tell(self, kind: str, data: bytes) -> None:
        if self._taps:
            packet = Packet(data, time.monotonic())
            for tap in tuple(self._taps):
                tap(kind, packet)

    # ---- descriptors
    def _get_descriptor(self, descriptor_type: int, index: int, lang_id: int, length: int) -> bytes:
        self._tell(
            "control",
            bytes([0x80, 0x06, index, descriptor_type])
            + lang_id.to_bytes(2, "little")
            + length.to_bytes(2, "little"),
        )
        return self.transport.get_descriptor(descriptor_type, index, lang_id, length)

    def device_descriptor(self) -> DeviceDescriptor:
        """GET_DESCRIPTOR(Device)."""
        return parse_device_descriptor(self._get_descriptor(DescriptorType.DEVICE, 0, 0, 18))

    def configuration_descriptors(self) -> list[ConfigurationDescriptor]:
        """GET_DESCRIPTOR(Configuration) for every configuration the Device reports."""
        configurations = []
        for index in range(self.device_descriptor().b_num_configurations):
            header = self._get_descriptor(DescriptorType.CONFIGURATION, index, 0, 9)
            total = int.from_bytes(header[2:4], "little")
            raw = self._get_descriptor(DescriptorType.CONFIGURATION, index, 0, total)
            configurations.append(parse_configuration(raw))
        return configurations

    def string_descriptor(self, index: int, lang_id: int = 0x0409) -> bytes:
        """GET_DESCRIPTOR(String, index, LANGID); the raw descriptor, header included."""
        return self._get_descriptor(DescriptorType.STRING, index, lang_id, 255)

    def obmf_interface(self) -> InterfaceBlock:
        """The OBMF-ICP interface of configuration 0: interface, endpoints, functional."""
        if self._block is None:
            self._block = find_obmf_interface(self.configuration_descriptors()[0])
        return self._block

    def functional(self) -> FunctionalDescriptor:
        """The OCP_OBMF_FUNCTIONAL descriptor of ``obmf_interface()``."""
        return self.obmf_interface().functional[0]

    @property
    def speed(self) -> Speed:
        """Negotiated speed of the link."""
        return self.transport.speed

    def _bulk_endpoint(self, direction: Direction):
        return self.obmf_interface().endpoints(TransferType.BULK, direction)[0]

    @property
    def max_packet_size(self) -> int:
        """wMaxPacketSize of the Bulk IN endpoint at the current speed."""
        return self._bulk_endpoint(Direction.IN).w_max_packet_size

    @property
    def max_out_packet_size(self) -> int:
        """Bulk OUT may have a different packet size from Bulk IN at full speed."""
        return self._bulk_endpoint(Direction.OUT).w_max_packet_size

    # ---- bulk
    def send_message(self, data: bytes, *, zlp: bool | None = None) -> None:
        """Send one message on Bulk OUT, split at wMaxPacketSize.

        ``zlp=None`` ends it the way the class requires: a ZLP only when the length is an exact
        multiple of wMaxPacketSize.  ``True`` and ``False`` force the choice, for the tests that
        break the rule.
        """
        size = self.max_out_packet_size
        endpoint = self._bulk_endpoint(Direction.OUT).b_endpoint_address
        packets = [data[start : start + size] for start in range(0, len(data), size)]
        if zlp is None:
            zlp = len(data) % size == 0
        if zlp:
            packets.append(b"")
        for packet in packets:
            self._tell("bulk_out", packet)
            self.transport.bulk_out(endpoint, packet)

    def send_zlp(self) -> None:
        """Send a zero-length packet on Bulk OUT."""
        endpoint = self._bulk_endpoint(Direction.OUT).b_endpoint_address
        self._tell("bulk_out", b"")
        self.transport.bulk_out(endpoint, b"")

    def _read_packet(self, timeout_s: float) -> Packet | None:
        endpoint = self._bulk_endpoint(Direction.IN).b_endpoint_address
        data = self.transport.bulk_in(endpoint, self.max_packet_size, timeout_s)
        if data is None:
            return None
        self._tell("bulk_in", data)
        return Packet(data, time.monotonic())

    def read_packet(self, timeout_s: float = RESPONSE_READ_TIMEOUT_S) -> Packet | None:
        """The next Bulk IN packet, or ``None`` when none arrives.  A test that wants only the
        first packet of a longer response reads it with this and leaves the rest."""
        return self._read_packet(timeout_s)

    def _finish_message(self, first: Packet, allow_unfinished: bool = False) -> BulkMessage:
        """Read packets after ``first`` until a short packet or a ZLP ends the message."""
        packets = [first]
        while len(packets[-1].data) == self.max_packet_size:
            packet = self._read_packet(PACKET_GAP_S)
            if packet is None:
                if allow_unfinished:
                    return BulkMessage(tuple(packets), ended_by_zlp=False, unfinished=True)
                raise UsbTimeout(f"message of {len(packets)} full packets has no ending packet")
            packets.append(packet)
        return BulkMessage(tuple(packets), ended_by_zlp=packets[-1].is_zlp)

    def read_message(
        self, timeout_s: float = RESPONSE_READ_TIMEOUT_S, *, allow_unfinished: bool = False
    ) -> BulkMessage:
        """Read Bulk IN one packet at a time until a short packet or a ZLP ends the message.

        A message whose last packet is full and is followed by nothing never ends.  That raises
        ``UsbTimeout``, unless ``allow_unfinished`` asks for the packets that did arrive, marked
        ``unfinished``: the test that checks the ending can then report it as a failed check.
        """
        first = self._read_packet(timeout_s)
        if first is None:
            raise UsbTimeout(f"no message on Bulk IN within {timeout_s} s")
        return self._finish_message(first, allow_unfinished)

    def bulk_in_messages(
        self, window_s: float = IDLE_WINDOW_S, *, allow_unfinished: bool = False
    ) -> list[BulkMessage]:
        """Every message Bulk IN delivers during the window.  An empty list means idle.

        A message whose last packet is full and has no ending packet raises ``UsbTimeout``,
        unless ``allow_unfinished`` keeps it, marked ``unfinished`` (see ``read_message``)."""
        deadline = time.monotonic() + window_s
        messages = []
        while (remaining := deadline - time.monotonic()) > 0:
            first = self._read_packet(remaining)
            if first is not None:
                messages.append(self._finish_message(first, allow_unfinished))
        return messages

    def exchange(
        self, request: bytes, timeout_s: float = RESPONSE_READ_TIMEOUT_S
    ) -> BulkMessage | None:
        """Send one request message, read the response message; ``None`` if none arrives.

        When none arrives, what the Device still sends within ``STALE_QUIET_S`` is dropped (see
        ``discard_pending``): a late response must not be taken for the answer to the next request.
        """
        self.send_message(request)
        try:
            return self.read_message(timeout_s)
        except UsbTimeout:
            self.discard_pending()
            return None

    def discard_pending(self) -> None:
        """Drop what the Device sends on Bulk IN until it is quiet; keep it in ``discarded``.

        For a Host that has given up waiting for a response: the response may still come, and the
        next read would take it for the answer to the next request.
        """
        self.discarded.extend(self._read_until_quiet())

    # ---- interrupt
    def send_interrupt_message(self, data: bytes) -> None:
        """Send one message on Interrupt OUT: a message is one transfer."""
        endpoints = self.obmf_interface().endpoints(TransferType.INTERRUPT, Direction.OUT)
        if not endpoints:
            raise UsbError("the interface has no Interrupt OUT endpoint")
        self.transport.interrupt_out(endpoints[0].b_endpoint_address, data)

    def interrupt_in_transfers(self, window_s: float) -> list[Packet]:
        """Every transfer the Interrupt IN endpoint delivers during the window."""
        block = self.obmf_interface()
        endpoints = block.endpoints(TransferType.INTERRUPT, Direction.IN)
        if not endpoints:
            return []
        endpoint = endpoints[0]
        length = self.functional().w_max_rd_interrupt_size or endpoint.w_max_packet_size
        deadline = time.monotonic() + window_s
        transfers = []
        while (remaining := deadline - time.monotonic()) > 0:
            data = self.transport.interrupt_in(endpoint.b_endpoint_address, length, remaining)
            if data is not None:
                self._tell("interrupt_in", data)
                transfers.append(Packet(data, time.monotonic()))
        return transfers

    # ---- recovery
    def bulk_out_halted(self) -> bool:
        """GET_STATUS on Bulk OUT (USB 2.0 §9.4.5), without clearing the halt."""
        address = self._bulk_endpoint(Direction.OUT).b_endpoint_address
        self._tell("control", bytes([0x82, 0, 0, 0, address, 0, 2, 0]))
        return self.transport.endpoint_halted(address)

    def clear_halt(self, endpoint_address: int) -> None:
        """CLEAR_FEATURE(ENDPOINT_HALT) on one endpoint."""
        self.transport.clear_halt(endpoint_address)

    def reset_port(self) -> None:
        """USB port reset; the interface is claimed again afterwards."""
        self.transport.reset()
        self._start_again()

    def reclaim(self) -> None:
        """Start again on the same interface, after the Device went away and came back.

        Opens the transport again, because its handle is of no use once the Device has
        enumerated anew, then does what ``reset_port`` does.
        """
        self.transport.reopen()
        self._start_again()

    def _start_again(self) -> None:
        """Invalidate the old descriptors and requests awaiting a Host reply.

        Do not flush or read either IN pipe. Even a fragment left by the interrupted transfer
        is evidence for RAS-015 and STRS-002. We cannot distinguish it from driver discovery
        traffic if the kernel rebound during enumeration.
        """
        self._block = None
        self.passed_over.clear()


# ------------------------------------------------------------------- driver


def sysfs_interface_dir(location: UsbLocation, root: Path = SYSFS_USB_DEVICES) -> Path:
    """``/sys/bus/usb/devices/<sysfs_name>``."""
    return root / location.sysfs_name


def sysfs_bound_driver(location: UsbLocation, root: Path = SYSFS_USB_DEVICES) -> str | None:
    """Name of the kernel driver bound to the interface, or ``None``."""
    link = sysfs_interface_dir(location, root) / "driver"
    return link.resolve().name if link.exists() else None


def sysfs_descriptors(location: UsbLocation, root: Path = SYSFS_USB_DEVICES) -> bytes:
    """Raw descriptors of the device, as the kernel cached them (sysfs ``descriptors``)."""
    device_dir = sysfs_interface_dir(location, root).parent / location.sysfs_name.split(":")[0]
    return (device_dir / "descriptors").read_bytes()


# ---------------------------------------------------------- speed and capture


class SpeedControl(Protocol):
    """A port that can limit the link to one speed: a hub port, or a speed-limiting adapter."""

    def connect_at(self, speed: Speed) -> AbstractContextManager[WireInterface]:
        """Limit the link to ``speed``, enumerate, and claim the interface.

        Leaving the context releases the interface and lifts the limit.
        """
        ...


class UsbCapture(Protocol):
    """Packet capture with timestamps (usbmon or an analyser).  Use it as a context manager."""

    def __enter__(self) -> UsbCapture: ...

    def __exit__(self, *exc: object) -> None: ...

    # False when a zero-length packet is not visible (usbmon shows URBs, not packets).
    shows_zero_length_packets: bool

    def bulk_in(self) -> list[Packet]: ...

    def bulk_out(self) -> list[Packet]: ...

    def interrupt_in(self) -> list[Packet]: ...

    def control_requests(self) -> list[bytes]:
        """Setup packets of every control transfer, in order."""
        ...

    def bulk_out_messages(self, max_packet_size: int) -> list[BulkMessage]:
        """The Bulk OUT messages, each with its packets and whether a zero-length packet ended it.

        Needs ``shows_zero_length_packets``: without it the answer cannot say how a message ended.
        """
        ...


class DeviceSimulator(Protocol):
    """A Device (simulator or gadget) that can be told to misbehave once, for driver tests."""

    def command(self, line: str) -> str:
        """Send one command line of the control channel (``simulator/control.py``).  Raises when
        the simulator answers ``error``."""
        ...

    def answer_with_wrong_size(self, extra_bytes: int) -> None:
        """Make the next response carry a header Size that is ``extra_bytes`` too large."""
        ...

    def stall_bulk_in(self, again: int = 0) -> None:
        """Make the next Bulk IN request end in a STALL, until the Host clears the halt.

        The first ``again`` clears are followed by another STALL: a fault that clearing the
        halt does not cure."""
        ...

    def disconnect(self, stay: bool = False) -> None:
        """Remove the Device from the bus while a request is outstanding.  The Host can attach it
        again at once, unless ``stay``: then it stays off the bus until ``connect``."""
        ...

    def offer_every_channel_type(self) -> None:
        """Make the Device list one channel of each type the driver supports."""
        ...

    def report_obmf_version(self, version: int) -> None:
        """Make Channel 0 report ``version`` (0x0200 is major 2, minor 0) in OBMF_VER."""
        ...

    def send_request_to_host(self, request: bytes) -> None:
        """Send ``request`` to the Host on its own, as a Device that starts a request does."""
        ...

    def fail_configuration_data_write(self, channel_type: int, write_number: int) -> None:
        """Fail the ``write_number``-th write (1 is the first) of one configuration sequence to
        the CONFIGURATION_DATA of the channel of ``channel_type`` with a USB transfer error."""
        ...

    def clear_faults(self) -> None:
        """Forget the wrong-size and fail-configuration-write faults that were armed and have not
        fired, and undo every ``set_channel_specific_control`` preload, so that a test which
        ended early does not leave them for the next one."""
        ...

    def set_channel_specific_control(self, channel_type: int, value: int) -> None:
        """Preload CHANNEL_SPECIFIC_CONTROL of the channel of ``channel_type`` with ``value``."""
        ...

    def connect(self) -> None:
        """Put the Device back on the bus after ``disconnect(stay=True)``."""
        ...

    def delay_channel(self, channel_type: int, seconds: float) -> None:
        """Hold every response of the channel of ``channel_type`` back for ``seconds`` after its
        request, while the other channels answer at once.  Undone by ``clear_faults``."""
        ...

    def hold_response(self, channel_type: int) -> None:
        """Keep the next response of the channel of ``channel_type`` until ``release_responses``."""
        ...

    def release_responses(self) -> None:
        """Send every response that ``hold_response`` is keeping, in the order the requests came."""
        ...

    def send_malformed_response(self, kind: str) -> None:
        """Send one response that answers nothing the Host asked, once.  ``kind`` is
        ``"wrong-size"`` (header Size 2 bytes too large), ``"unlisted-channel"`` (a channel number
        that Channel 0 does not list) or ``"unsolicited"`` (RqResp=1 with no request)."""
        ...


def iter_messages(packets: Sequence[Packet], max_packet_size: int) -> list[BulkMessage]:
    """Group captured packets into messages (a short packet or a ZLP ends one).  Trailing full
    packets that nothing ended are a message marked ``unfinished``, not dropped."""
    messages: list[BulkMessage] = []
    current: list[Packet] = []
    for packet in packets:
        current.append(packet)
        if len(packet.data) < max_packet_size:  # a short packet or a ZLP
            messages.append(BulkMessage(tuple(current), ended_by_zlp=packet.is_zlp))
            current = []
    if current:  # full packets and then nothing: a message the Device never ended
        messages.append(BulkMessage(tuple(current), ended_by_zlp=False, unfinished=True))
    return messages
