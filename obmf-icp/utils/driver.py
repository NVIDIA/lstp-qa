# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: what the bound OBMF-ICP driver shows to the outside, and what it sent.

The driver tests watch the driver from its upper interface (sysfs, device nodes, the kernel log)
and from a USB capture of the link.  This module is the bridge between the two worlds:

* ``rebind_driver``, ``exposed_channels``, ``driver_log``, ``exercise_every_channel`` and
  ``wire_link`` act on the Linux side (``utils/linux``).
* Everything else reads a ``UsbCapture`` and says what the *driver* did: which Channel 0
  registers it wrote, which requests it sent, what the Device answered.

How a capture is read.  One ``Packet`` of a usbmon capture is one URB, which holds one whole
message (``utils/linux/usbmon.py``).  Responses are paired with requests by channel, in order: the
driver sends one request at a time on a channel, so the n-th response of a channel answers its
n-th request.  The layout of Channel 0 (where each channel's registers are) is not assumed: it is
rebuilt from the reads the driver itself made during discovery. For captures that start after
discovery, pass the layout from the preceding bind explicitly.

usbmon's text format keeps 32 bytes of each transfer, so a long Configuration Data write is seen
by its address and first bytes (``UsbmonCapture.keeps_whole_transfers`` is False).
"""

from __future__ import annotations

import fcntl
import re
import struct
import time
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from utils.linux.kernel_log import KernelLog, KernelLogError, driver_lines
from utils.i2c.tools import ToolResult
from utils.linux.sysfs import BIND_WAIT_S, DRIVER_NAME, POLL_S, Sysfs, wait_until
from utils.linux.usbmon import InTransfer, device_number
from utils.usb.libusb import LibusbTransport
from utils.usb.usb import Packet, UsbCapture, UsbLocation, WireInterface

from .obmf.channel0 import (
    CH_NUMBER,
    CH_TYPE,
    CHANNEL_OFFSET_TABLE,
    CONFIG_CONTROL,
    CONFIG_CONTROL_RESERVED,
    ERRATA1_HEADER,
    NUM_OF_CHANNELS,
    OBMF_VER,
    ChannelType,
    enable_channel,
    read_channel_list,
)
from .obmf.gpio import SET_INTERRUPT_CONFIG
from .obmf.i2c import NO_STOP, REQUEST_HEADER_SIZE, RESPONSE_HEADER_SIZE
from .obmf.messages import Message, Status, parse_message
from .obmf.mmio import decode_short_request
from .obmf.reserved import CHANNEL_CONTROL_RESERVED, MMIO_TRANSACTION_RESERVED, SPECIFIC_RESERVED

if TYPE_CHECKING:
    from utils.gpio.lines import DriverPins, PinLine

CHANNEL_0 = 0
USBFS_ROOT = Path("/dev/bus/usb")
USBDEVFS_RESET = 0x5514  # linux/usbdevice_fs.h: _IO('U', 20)
DISCOVERY_QUIET_S = 1.0  # the function devices have not changed for this long: discovery is over
DISCOVERY_LIMIT_S = BIND_WAIT_S
# A quiet device list is not a completion signal while the driver is still discovering channels.
DISCOVERY_REPORT_LIMIT_S = 5.0
DISCOVERY_REPORT_POLL_S = 0.25
# The driver's lines that end a discovery: the device line of a bind, or the reason it did not bind.
DISCOVERY_ENDS = re.compile(
    r"OBMF-ICP \S+ device |discovery failed|unsupported OBMF-ICP version"
    r"|channel 0 changed during discovery"
)
# A host request on an I2C Controller channel: command, address, Read Length (2 bytes), write field.
I2C_ADDRESS_BYTE = 1
# Settle time after the driver is bound again, so the next test does not start in its discovery.
REBIND_SETTLE_S = 0.5


# ------------------------------------------------------------------ the Linux side


@dataclass(frozen=True)
class Rebind:
    """What happened when the driver was bound again: its own log lines from that moment on."""

    log: list[str]


def ensure_driver_bound(location: UsbLocation, sysfs: Sysfs | None = None) -> None:
    """Bind the driver if nothing is bound, and wait for discovery to finish."""
    sysfs = sysfs or Sysfs()
    bound = sysfs.bound_driver(location)
    if bound is None:
        reports = _discovery_reports(location)
        sysfs.bind(location)
        _wait_for_discovery(location, sysfs, reports)
    elif bound != DRIVER_NAME:
        pytest.fail(f"{location.sysfs_name} is bound to {bound}, expected {DRIVER_NAME}")


def rebind_driver(
    location: UsbLocation,
    sysfs: Sysfs | None = None,
    log: KernelLog | None = None,
    *,
    allow_bind_refusal: bool = False,
) -> Rebind:
    """Unbind the driver from the interface and bind it again, so it runs discovery afresh.

    Returns when discovery is over: the driver is bound and its function devices have not changed
    for ``DISCOVERY_QUIET_S``.  Only a test of a refused Device may inspect the driver's log
    and exposed channels even when the driver did not stay bound.
    """
    sysfs, log = sysfs or Sysfs(), log or KernelLog()
    mark = log.mark()
    if sysfs.bound_driver(location) is not None:
        sysfs.unbind(location)
    reports = _discovery_reports(location, log)
    sysfs.bind(location)
    _wait_for_discovery(location, sysfs, reports, log, allow_bind_refusal=allow_bind_refusal)
    return Rebind(driver_lines(log.since(mark), location.sysfs_name))


def _discovery_reports(location: UsbLocation, log: KernelLog | None = None) -> int | None:
    """How many lines the driver has logged so far that end a discovery for the interface;
    ``None`` when the kernel log cannot be read."""
    try:
        lines = driver_lines((log or KernelLog()).lines(), location.sysfs_name)
    except KernelLogError:
        return None
    return sum(1 for line in lines if DISCOVERY_ENDS.search(line))


def _wait_for_discovery(
    location: UsbLocation,
    sysfs: Sysfs,
    reports_before: int | None = None,
    log: KernelLog | None = None,
    *,
    allow_bind_refusal: bool = False,
) -> None:
    """Wait until the driver has bound and finished discovery.

    Discovery reads every channel over the link, which takes seconds over USB/IP, and the
    function devices appear only at the end, so a quiet function-device list does not say that it
    is over. Prefer a fresh discovery report. If the log omits it, require the newly bound
    driver to publish a function device. Then wait for the list to settle.
    """
    if not wait_until(lambda: sysfs.driver_is_bound(location), DISCOVERY_LIMIT_S):
        if allow_bind_refusal:
            return
        pytest.fail(
            f"{DRIVER_NAME} did not bind to {location.sysfs_name} within {DISCOVERY_LIMIT_S} s"
        )
    if reports_before is not None:
        reported = wait_until(
            lambda: (_discovery_reports(location, log) or 0) > reports_before,
            DISCOVERY_REPORT_LIMIT_S,
            DISCOVERY_REPORT_POLL_S,
        )
        if not reported and not sysfs.function_devices(location):
            pytest.fail(
                f"{location.sysfs_name}: no discovery result or function device within "
                f"{DISCOVERY_REPORT_LIMIT_S} s"
            )
    deadline = time.monotonic() + DISCOVERY_LIMIT_S
    last = [d.name for d in sysfs.function_devices(location)]
    quiet_since = time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(POLL_S)
        now = [d.name for d in sysfs.function_devices(location)]
        if now != last:
            last, quiet_since = now, time.monotonic()
        elif time.monotonic() - quiet_since >= DISCOVERY_QUIET_S:
            break
    else:
        pytest.fail(f"function devices on {location.sysfs_name} did not settle during discovery")
    time.sleep(REBIND_SETTLE_S)
    if not allow_bind_refusal and not sysfs.driver_is_bound(location):
        pytest.fail(f"{DRIVER_NAME} detached from {location.sysfs_name} during discovery")


def exposed_channels(location: UsbLocation, sysfs: Sysfs | None = None) -> list[int]:
    """Numbers of the channels for which the driver exposes a device node or sysfs entry."""
    return (sysfs or Sysfs()).exposed_channels(location)


def driver_log(
    location: UsbLocation, log: KernelLog | None = None, since: str | None = None
) -> list[str]:
    """Interface and function-driver messages, oldest first (``since`` is a mark)."""
    log = log or KernelLog()
    lines = log.since(since) if since else log.lines()
    prefixes = _log_prefixes(location, function_names(location))
    return [line.split(prefix, 1)[1] for line in lines for prefix in prefixes if prefix in line]


@contextmanager
def wire_link(location: UsbLocation, sysfs: Sysfs | None = None) -> Iterator[WireInterface]:
    """The wire, for a read or a write the driver cannot make: the driver is unbound, the
    interface is claimed through libusb, and on leaving the driver is bound again.

    Binding makes the driver run discovery, so the function devices (and their numbers, such as
    ``gpiochipN``) are new afterwards.  A test that needs them looks them up again.
    """
    sysfs = sysfs or Sysfs()
    # Built first: it does not touch the Device, and it fails when pyusb is missing, which must
    # leave the driver bound.
    link = WireInterface(
        LibusbTransport(location, reattach_driver=False), location, discard_stale=True
    )
    if sysfs.bound_driver(location) is not None:
        sysfs.unbind(location)
    try:
        with link:
            yield link
    finally:
        reports = _discovery_reports(location)
        sysfs.bind(location)
        _wait_for_discovery(location, sysfs, reports)


def ensure_channel_enabled(
    location: UsbLocation, channel_type: ChannelType, kind: str, sysfs: Sysfs | None = None
) -> None:
    """Enable the Device's channel of ``channel_type`` when the driver has not registered it.

    The driver registers only the channels that are enabled when it runs discovery.  A Device that
    boots with a channel disabled (the simulator does, for its I2C Controller and its UART) shows
    the driver nothing, so the Setup enables the channel on the wire; ``wire_link`` then binds the
    driver again and it finds the channel.  ``kind`` is how sysfs names the driver's function
    devices for it (``"i2c"`` or ``"serial"``).  Skips when the Device has no such channel.
    """
    sysfs = sysfs or Sysfs()
    if sysfs.function_devices(location, kind):
        return
    with wire_link(location, sysfs) as link:
        channel = next((c for c in read_channel_list(link) if c.type == channel_type), None)
        if channel is None:
            pytest.skip(f"the Device lists no {kind} channel")
        enable_channel(link, channel)


def enable_client_channels(location: UsbLocation, sysfs: Sysfs | None = None) -> None:
    """Make sure the driver has registered the gpiochip, the I2C adapter and the tty, for the
    cases that use every Linux client (``Clients``).

    Waits for discovery to produce its function devices first, so a Device that has just been
    connected is not mistaken for one with the channels disabled.  Enables each of the three on
    the wire when the Device lists it and the driver has not registered it: a Device that has
    just been connected boots with all of them disabled.  A Device without the channel is left
    alone: the case that needs the client reports it.
    """
    sysfs = sysfs or Sysfs()
    sysfs.wait_for_functions(location)
    missing = {
        channel_type
        for channel_type, kind in (
            (ChannelType.GPIO, "gpio"),
            (ChannelType.I2C_CONTROLLER, "i2c"),
            (ChannelType.SERIAL, "serial"),
        )
        if not sysfs.function_devices(location, kind)
    }
    if not missing:
        return
    with wire_link(location, sysfs) as link:
        for channel in read_channel_list(link):
            if channel.type in missing:
                enable_channel(link, channel)


def _check_pin(chip: str, pin: PinLine, direction: str) -> None:
    """The tools resolve by name, so a duplicate or a changed offset is unsafe."""
    from utils.gpio.tools import gpioinfo

    matches = [(line.offset, line.direction) for line in gpioinfo(chip) if line.name == pin.name]
    if not pin.name or matches != [(pin.index, direction)]:
        pytest.fail(
            f"{chip}: expected {pin.name!r} at GPIO {pin.index} ({direction}), got {matches}"
        )


def exercise_every_channel(
    location: UsbLocation, pins: DriverPins, sysfs: Sysfs | None = None
) -> None:
    """Use every channel type the driver supports once, through its upper interface.

    One request of each kind: read a GPIO line and set an output, read the I2C bus, send a
    character on the serial port.  Whether each request succeeds does not matter here: the
    caller wants to see what the driver sent.
    """
    from utils.gpio.lines import find_gpiochip
    from utils.gpio.tools import gpioget, gpioset_running
    from utils.i2c.adapter import find_i2c_adapter
    from utils.i2c.tools import i2cget
    from utils.uart.tty import find_tty, write_to_tty

    sysfs = sysfs or Sysfs()
    chip = find_gpiochip(location, sysfs)
    _check_pin(chip, pins.c, "input")
    _check_pin(chip, pins.a, "output")
    gpioget(chip, [pins.c.name])
    with gpioset_running(chip, {pins.a.name: 0}):
        pass
    i2cget(find_i2c_adapter(location, sysfs), 0x50)
    write_to_tty(find_tty(location, sysfs), b"\x55")


def change_one_gpio_line(location: UsbLocation, pin: PinLine) -> None:
    """Change the configuration of one GPIO line through the driver's upper interface (gpiolib).

    The driver answers by writing the GPIO channel's configuration.  A consumer that asks for a
    bias (``gpioget --bias pull-up``) is how a user reaches a per-line configuration change; a
    driver that has no ``set_config`` refuses it and writes nothing, which the test then reports.
    """
    from utils.gpio.lines import find_gpiochip
    from utils.gpio.libgpiod import libgpiod
    from utils.gpio.tools import run_tool

    chip = find_gpiochip(location)
    _check_pin(chip, pin, "input")
    command = libgpiod().get_command(chip, [pin.index], "pull-up")
    result = run_tool(command)
    if result.returncode and not result.stderr.strip().endswith("Operation not supported"):
        pytest.fail(f"gpioget {pin.name} exited {result.returncode}: {result.stderr.strip()}")


def start_i2c_bus_recovery(location: UsbLocation, sysfs: Sysfs | None = None) -> None:
    """Start an I2C bus recovery through the driver's upper interface (the I2C adapter).

    Linux starts a recovery when a transfer on an adapter that has recovery information fails
    with the bus stuck; there is no other way for a user.  The helper makes such a transfer
    (``i2cget`` of an address that answers), so a driver with no recovery writes nothing and the
    caller's check says so.
    """
    from utils.i2c.adapter import find_i2c_adapter
    from utils.i2c.tools import i2cget

    i2cget(find_i2c_adapter(location, sysfs), 0x50)


def skip_without_i2c_adapter(location: UsbLocation, sysfs: Sysfs | None = None) -> None:
    """Skip the test when the driver has no I2C adapter for the interface.

    The Device's I2C Controller channel is enabled first when the Device boots with it disabled
    (``ensure_channel_enabled``).  A case that makes the Device misbehave calls this first:
    skipping after the Device has been disconnected or made to stall would leave it that way for
    the next test.
    """
    ensure_channel_enabled(location, ChannelType.I2C_CONTROLLER, "i2c", sysfs)
    _skip_unless_an_i2c_adapter_is_registered(location, sysfs)


def _skip_unless_an_i2c_adapter_is_registered(
    location: UsbLocation, sysfs: Sysfs | None = None
) -> None:
    if not (sysfs or Sysfs()).i2c_adapters(location):
        pytest.skip(
            "the driver registered no I2C adapter (is i2c-obmf.ko loaded?): "
            "this case reads through I2C"
        )


def read_through_the_driver(location: UsbLocation, sysfs: Sysfs | None = None) -> ToolResult:
    """Make the driver send one read request, as a user does: ``i2cget`` of address 0x50.

    The I2C channel is the one where every Device can be asked something without changing it.
    The result is what the tool printed and how it exited, so the caller sees what reached the
    user.  Skips the test when the driver registered no I2C adapter; a case that disturbs the
    Device calls ``skip_without_i2c_adapter`` first, so that the channel is enabled by then.
    """
    from utils.i2c.tools import i2cget

    _skip_unless_an_i2c_adapter_is_registered(location, sysfs)
    return i2cget((sysfs or Sysfs()).i2c_adapters(location)[0], 0x50)


def reset_usb_port(location: UsbLocation, sysfs: Sysfs | None = None) -> None:
    """Reset the USB device (the same as ``usbreset``): the Device enumerates again.

    The kernel binds the driver again by itself; this waits for discovery to finish.  A test that
    needs the driver to run discovery afresh calls ``rebind_driver`` after it.
    """
    sysfs = sysfs or Sysfs()
    number = device_number(location, sysfs.root / "bus/usb/devices")
    node = USBFS_ROOT / f"{location.bus:03d}" / f"{number:03d}"
    reports = _discovery_reports(location)
    with node.open("r+b", buffering=0) as usb:
        fcntl.ioctl(usb, USBDEVFS_RESET)
    if not wait_until(lambda: sysfs.interface_dir(location).exists(), BIND_WAIT_S):
        pytest.fail(f"{location.sysfs_name} did not return after the USB port reset")
    _wait_for_discovery(location, sysfs, reports)


# ------------------------------------------------------------------ messages in a capture


@dataclass(frozen=True)
class Seen:
    """One message in a capture, with the capture time of its URB and the direction."""

    message: Message
    time_s: float
    to_device: bool

    @property
    def host_request(self) -> bool:
        return self.to_device and self.message.rq_resp == 0

    @property
    def device_response(self) -> bool:
        return not self.to_device and self.message.rq_resp == 1


def _messages(packets: list[Packet], to_device: bool) -> list[Seen]:
    seen = []
    for packet in packets:
        if len(packet.data) < 4:  # a zero-length packet, or a stray fragment
            continue
        seen.append(Seen(parse_message(packet.data), packet.timestamp_s, to_device))
    return seen


def traffic(capture: UsbCapture) -> list[Seen]:
    """Every message in the capture, in time order (a request goes before its response)."""
    seen = _messages(capture.bulk_out(), True) + _messages(capture.bulk_in(), False)
    return sorted(seen, key=lambda item: (item.time_s, not item.to_device))


def host_requests(capture: UsbCapture) -> list[Message]:
    """Bulk OUT requests only; a Host answer carries status in byte 1, not reserved bits."""
    return [item.message for item in _messages(capture.bulk_out(), True) if item.host_request]


def host_answers(capture: UsbCapture) -> list[Message]:
    """Bulk OUT responses to Device requests."""
    return [
        item.message for item in _messages(capture.bulk_out(), True) if item.message.rq_resp == 1
    ]


def longest_time_without_pending_read(transfers: list[InTransfer]) -> float:
    """The longest stretch, in seconds, in which the driver had no Bulk IN read submitted.

    Counted from the first submit in the capture to the last event: a stretch that is still open
    when the capture ends is not counted (the caller checks whether a read is pending at the end).
    """
    changes = [(item.submitted_s, 1) for item in transfers]
    changes += [(item.completed_s, -1) for item in transfers if item.completed_s is not None]
    pending, empty_since, longest = 0, None, 0.0
    for time_s, change in sorted(changes, key=lambda item: (item[0], -item[1])):
        if pending == 0 and empty_since is not None:
            longest = max(longest, time_s - empty_since)
            empty_since = None
        pending += change
        if pending == 0:
            empty_since = time_s
    return longest


@dataclass(frozen=True)
class Exchange:
    """A request the Host sent and the response the Device gave, if one is in the capture."""

    request: Message
    response: Message | None
    position: int  # index among the Host's requests, from 0


def exchanges(capture: UsbCapture) -> list[Exchange]:
    """The Host's requests, each with its response, paired per channel in order."""
    waiting: dict[int, deque[int]] = defaultdict(deque)
    requests: list[Message] = []
    responses: dict[int, Message] = {}
    for item in traffic(capture):
        message = item.message
        if item.to_device:
            if message.rq_resp == 0:
                waiting[message.channel].append(len(requests))
                requests.append(message)
        elif message.rq_resp == 1 and waiting[message.channel]:
            responses[waiting[message.channel].popleft()] = message
    return [Exchange(request, responses.get(i), i) for i, request in enumerate(requests)]


# ------------------------------------------------------------------ Channel 0


@dataclass(frozen=True)
class Channel0Write:
    """One Short Write the Host sent on Channel 0."""

    address: int
    data: bytes
    is_channel_control_write: bool  # the address is a CHANNEL_CONTROL register
    position: int = field(default=-1, compare=False)  # place in the Host's Channel 0 writes


@dataclass(frozen=True)
class ControlAccess:
    """One read or write of a channel's CHANNEL_SPECIFIC_CONTROL byte, from the capture."""

    is_write: bool
    value: int
    read_before: ControlAccess | None  # the read that came before a write, if any


@dataclass(frozen=True)
class ChannelSlot:
    """Where one channel's registers are in Channel 0, as the driver's discovery read them."""

    number: int
    type: int
    base: int


@dataclass(frozen=True)
class MmioAccess:
    """One Channel 0 Short Read or Short Write, with the data that went either way."""

    is_write: bool
    address: int
    length: int
    data: bytes  # written, or read back (empty for a read with no usable response)
    position: int


def _mmio_accesses(capture: UsbCapture) -> list[MmioAccess]:
    """Every Channel 0 access the Host made, in order, with the data of its response."""
    accesses = []
    for exchange in exchanges(capture):
        if exchange.request.channel != CHANNEL_0:
            continue
        request = decode_short_request(exchange.request)
        if request is None:
            continue
        data = request.data
        response = exchange.response
        if not request.is_write and response is not None and response.status == Status.SUCCESS:
            data = response.data
        accesses.append(
            MmioAccess(request.is_write, request.address, request.length, data, exchange.position)
        )
    return accesses


def _bytes_read(accesses: list[MmioAccess]) -> dict[int, int]:
    """Channel 0 as the driver read it: address to byte, from every successful read."""
    image: dict[int, int] = {}
    for access in accesses:
        if not access.is_write:
            for offset, value in enumerate(access.data):
                image[access.address + offset] = value
    return image


def channel_layout(capture: UsbCapture) -> list[ChannelSlot]:
    """The channels Channel 0 listed, from the driver's discovery reads in the capture.

    Read the table at its fixed Table 64 address, including when it spans several reads.
    A missing table or a header that does not identify its entry is not usable discovery.
    """
    image = _bytes_read(_mmio_accesses(capture))
    count = image.get(NUM_OF_CHANNELS)
    if not count:
        return []
    table_end = CHANNEL_OFFSET_TABLE + 4 * count
    try:
        table = bytes(image[address] for address in range(CHANNEL_OFFSET_TABLE, table_end))
    except KeyError:
        return []
    slots = []
    for entry, base in enumerate(struct.unpack(f"<{count}I", table), start=1):
        if base < table_end or image.get(base + CH_NUMBER) != entry or base + CH_TYPE not in image:
            return []
        slots.append(ChannelSlot(entry, image[base + CH_TYPE], base))
    return slots


def _register_ranges(slots: list[ChannelSlot]) -> dict[int, ChannelSlot]:
    return {slot.base + ERRATA1_HEADER.control: slot for slot in slots}


def discovery_layout(
    location: UsbLocation, usb_capture: UsbCapture, channel_type: ChannelType
) -> list[ChannelSlot]:
    """Capture discovery separately so probe reads cannot count as runtime accesses."""
    with usb_capture as capture:
        rebind_driver(location)
    layout = channel_layout(capture)
    matches = [slot for slot in layout if slot.type == channel_type]
    if len(matches) != 1:
        pytest.fail(f"expected one {channel_type.name} in the discovery capture, got {matches}")
    return layout


def _channel0_writes(
    capture: UsbCapture, layout: list[ChannelSlot] | None = None
) -> list[Channel0Write]:
    control_registers = _register_ranges(channel_layout(capture) if layout is None else layout)
    writes = []
    for access in _mmio_accesses(capture):
        if access.is_write:
            writes.append(
                Channel0Write(
                    access.address,
                    access.data,
                    access.address in control_registers,
                    position=access.position,
                )
            )
    return writes


def channel0_writes(capture: UsbCapture) -> list[tuple[int, bytes]]:
    """(address, data) of every Short Write the Host sent on Channel 0, in order."""
    return [(write.address, write.data) for write in _channel0_writes(capture)]


def channel_control_writes(capture: UsbCapture) -> list[tuple[int, bytes]]:
    """The Channel 0 writes that go to a CHANNEL_CONTROL register: (address, data).

    The addresses of the registers come from the channel list the Host read in the same capture.
    """
    return [
        (write.address, write.data)
        for write in _channel0_writes(capture)
        if write.is_channel_control_write
    ]


def configuration_data_writes(
    capture: UsbCapture, channel_type: int, layout: list[ChannelSlot] | None = None
) -> list[Channel0Write]:
    """The writes to CONFIGURATION_DATA of the channel of ``channel_type``, in order.

    Includes the write that the Device failed, and every repeat of it.
    """
    if layout is None:
        layout = channel_layout(capture)
    slots = sorted(layout, key=lambda slot: slot.base)
    slot = next((s for s in slots if s.type == channel_type), None)
    if slot is None:
        return []
    start = slot.base + ERRATA1_HEADER.configuration_data
    later = [s.base for s in slots if s.base > slot.base]
    end = min(later) if later else float("inf")
    return [w for w in _channel0_writes(capture, layout) if start <= w.address < end]


def channel0_writes_after(
    capture: UsbCapture, failed_write: Channel0Write, layout: list[ChannelSlot] | None = None
) -> list[Channel0Write]:
    """Every Channel 0 write the Host sent after ``failed_write``, in order."""
    return [w for w in _channel0_writes(capture, layout) if w.position > failed_write.position]


def control_accesses(
    capture: UsbCapture, channel_type: int, layout: list[ChannelSlot] | None = None
) -> list[ControlAccess]:
    """Every access to CHANNEL_SPECIFIC_CONTROL of the channel of ``channel_type``, in order."""
    if layout is None:
        layout = channel_layout(capture)
    slot = next((slot for slot in layout if slot.type == channel_type), None)
    if slot is None:
        return []
    address = slot.base + ERRATA1_HEADER.specific_control
    accesses: list[ControlAccess] = []
    last_read: ControlAccess | None = None
    for access in _mmio_accesses(capture):
        offset = address - access.address
        if not 0 <= offset < len(access.data):
            continue
        value = access.data[offset]
        if access.is_write:
            accesses.append(ControlAccess(True, value, last_read))
        else:
            last_read = ControlAccess(False, value, None)
            accesses.append(last_read)
    return accesses


def reserved_bits_set_by_host(capture: UsbCapture) -> list[str]:
    """Reserved bits that are 1 in the Host's requests and Channel 0 writes.

    Byte 1 of every request, the MMIO header of every Channel 0 request, CONFIG_CONTROL bits
    15:5, CHANNEL_CONTROL bits 15:6 and the reserved bits of CHANNEL_SPECIFIC_CONTROL. The
    Configuration Data tables are not decoded: usbmon keeps 32 bytes of a transfer, and the driver
    of the snapshot writes none.
    """
    problems = []
    for request in host_requests(capture):
        if request.raw[1]:
            problems.append(
                f"byte 1 of a request to channel {request.channel} is {request.raw[1]:#04x}"
            )
        if request.channel == CHANNEL_0 and len(request.payload) >= 2:
            if request.payload[0] & MMIO_TRANSACTION_RESERVED:
                problems.append(f"MMIO transaction byte {request.payload[0]:#04x}, bits 7:3")
            if request.payload[1]:
                problems.append(f"reserved MMIO byte {request.payload[1]:#04x}")
    slots = channel_layout(capture)
    types = _register_ranges(slots)
    specific = {slot.base + ERRATA1_HEADER.specific_control: slot for slot in slots}
    for write in _channel0_writes(capture):
        if write.address in types:
            slot = types[write.address]
            written = int.from_bytes(write.data[: ERRATA1_HEADER.control_size], "little")
            if written & CHANNEL_CONTROL_RESERVED:
                problems.append(
                    f"CHANNEL_CONTROL of channel {slot.number} written {written:#06x}, "
                    "reserved bits"
                )
        if write.address in specific:
            slot = specific[write.address]
            mask = SPECIFIC_RESERVED.get(slot.type, (0, 0))[1]
            if write.data[0] & mask:
                problems.append(
                    f"CHANNEL_SPECIFIC_CONTROL of channel {slot.number} "
                    f"written {write.data[0]:#04x}"
                )
        if _sets(write, CONFIG_CONTROL, CONFIG_CONTROL_RESERVED):
            problems.append(f"CONFIG_CONTROL written {write.data[:2].hex()}, bits 15:5")
    return problems


# ------------------------------------------------------------------ GPIO and I2C requests


@dataclass(frozen=True)
class InterruptConfigRequest:
    """One Set Interrupt Config entry the Host sent for a pin, and what the Device answered."""

    mode: int  # 0 disabled, 3 rising, 4 falling, 5 both edges (Core Table 18)
    status: int  # Status of the response to the request


def interrupt_config_requests(capture: UsbCapture, pin_index: int) -> list[InterruptConfigRequest]:
    """Every Set Interrupt Config the Host has sent for the pin so far, oldest first.

    Read from the capture while it runs, so a test can take the list before gpiomon starts, while
    it runs and after it exits, and compare the three.  A request that names several pins gives
    one entry for each pin it names.
    """
    from .obmf.gpio_commands import entries_of

    gpio_channels = {
        slot.number for slot in channel_layout(capture) if slot.type == ChannelType.GPIO
    }
    found = []
    for exchange in exchanges(capture):
        request = exchange.request
        if (
            gpio_channels
            and request.channel not in gpio_channels
            or not request.payload
            or request.payload[0] != SET_INTERRUPT_CONFIG
        ):
            continue
        status = exchange.response.status if exchange.response is not None else -1
        found += [
            InterruptConfigRequest(mode, status)
            for pin, mode in entries_of(request)
            if pin == pin_index
        ]
    return found


def _i2c_exchanges_for(capture: UsbCapture, channel: int, address: int) -> list[Exchange]:
    """The exchanges of I2C requests on ``channel`` for ``address``, oldest first.

    ``channel`` comes from the driver (the ``channel`` file of its I2C function device), not from
    the capture: a capture that starts after discovery holds no Channel 0 reads to name it.
    """
    return [
        exchange
        for exchange in exchanges(capture)
        if exchange.request.channel == channel
        and len(exchange.request.payload) > I2C_ADDRESS_BYTE
        and exchange.request.payload[I2C_ADDRESS_BYTE] == address
    ]


def i2c_statuses_for(capture: UsbCapture, channel: int, address: int) -> list[int]:
    """The Status of every response to an I2C request for ``address``, oldest first.

    A response does not name the address, so each one is paired with the request it answers.
    """
    return [
        exchange.response.status
        for exchange in _i2c_exchanges_for(capture, channel, address)
        if exchange.response is not None
    ]


@dataclass(frozen=True)
class I2cTransaction:
    """One I2C request the Host sent to a target, and what the Device answered (Tables 26, 28).

    ``write`` is the write field of the request and ``read_data`` the data of the response, so for
    an SMBus operation they are what the target sees on the bus.  ``status`` is ``None`` when the
    capture holds no response.
    """

    command: int
    write: bytes
    read_length: int
    status: int | None
    read_data: bytes


def i2c_transactions(capture: UsbCapture, channel: int, address: int) -> list[I2cTransaction]:
    """What the driver asked of the target at ``address``, and what came back, oldest first.

    This is what a user without a logic analyser can see of the bus: the Host's requests on the
    link, which the Device puts on the bus as they are.
    """
    transactions = []
    for exchange in _i2c_exchanges_for(capture, channel, address):
        request = exchange.request.payload
        response = exchange.response
        transactions.append(
            I2cTransaction(
                command=request[0] & ~NO_STOP,
                write=bytes(request[REQUEST_HEADER_SIZE:]),
                read_length=int.from_bytes(request[2:REQUEST_HEADER_SIZE], "little"),
                status=None if response is None else response.status,
                read_data=b""
                if response is None
                else bytes(response.payload[RESPONSE_HEADER_SIZE:]),
            )
        )
    return transactions


# ------------------------------------------------------------------ what a test looks for

LOCK_REQUEST_BITS = 0x08  # CHANNEL_CONTROL LOCK_REQUEST; CONFIG_CONTROL LOCK_REQUEST
COMMIT_BITS = 0x10  # CONFIG_CONTROL LOCK_COMMIT
PERSIST_ON_APPLY_BIT = 0x02  # CONFIG_CONTROL bit 1
KERNEL_FAULT_MARKERS = ("BUG:", "Oops", "WARNING:", "Call Trace:")
DRIVER_PROBLEM_WORDS = re.compile(r"\b(error|warn(ing)?|fail(ed|ure)?)\b", re.IGNORECASE)


def requests_after_reset(capture: UsbCapture) -> list[Seen]:
    """The Host's requests from the start of discovery to the first request on a channel other
    than Channel 0, in order, with that request last.

    usbmon shows URBs and not bus resets, so the reset is found by what follows it: the driver
    reads OBMF_VER first.  The capture is started before the reset, so the first read of
    OBMF_VER in it is the start of the driver's discovery after the reset.  Empty when the
    capture holds no such read.
    """
    requests = [item for item in traffic(capture) if item.host_request]
    starts = [position for position, item in enumerate(requests) if _reads_obmf_ver(item.message)]
    if not starts:
        return []
    after_reset = requests[starts[0] :]
    first_elsewhere = next(
        (
            position
            for position, item in enumerate(after_reset)
            if item.message.channel != CHANNEL_0
        ),
        None,
    )
    return after_reset if first_elsewhere is None else after_reset[: first_elsewhere + 1]


def _reads_obmf_ver(message: Message) -> bool:
    if message.channel != CHANNEL_0:
        return False
    access = decode_short_request(message)
    return access is not None and not access.is_write and access.address == OBMF_VER


def _sets(write: Channel0Write, address: int, bits: int) -> bool:
    return write.address == address and bool(int.from_bytes(write.data[:2], "little") & bits)


def lock_or_commit_writes(capture: UsbCapture) -> list[Channel0Write]:
    """Every Channel 0 write that sets a lock request bit or a commit bit of CONFIG_CONTROL or
    CHANNEL_CONTROL (Tables 64 and 65)."""
    return [
        write
        for write in _channel0_writes(capture)
        if (
            _sets(write, CONFIG_CONTROL, LOCK_REQUEST_BITS | COMMIT_BITS)
            or (write.is_channel_control_write and write.data and write.data[0] & LOCK_REQUEST_BITS)
        )
    ]


def persist_on_apply_writes(capture: UsbCapture) -> list[Channel0Write]:
    """Every CONFIG_CONTROL write with bit 1 (persist on apply, value 0x02) set."""
    return [
        write
        for write in _channel0_writes(capture)
        if _sets(write, CONFIG_CONTROL, PERSIST_ON_APPLY_BIT)
    ]


FUNCTION_KIND_OF_TYPE = {
    ChannelType.GPIO: "gpio",
    ChannelType.I2C_CONTROLLER: "i2c",
    ChannelType.SERIAL: "serial",
    ChannelType.MMIO: "mmio",
}


def channel_number(location: UsbLocation, channel_type: int, sysfs: Sysfs | None = None) -> int:
    """The number the driver uses for the channel of ``channel_type`` in its messages, as its
    function device in sysfs says.  Read from sysfs and not from a capture, because a capture
    that starts after the driver bound holds no discovery.  Fails the test when the driver
    exposes none, or more than one."""
    kind = FUNCTION_KIND_OF_TYPE.get(ChannelType(channel_type))
    if kind is None:
        pytest.fail(f"the driver has no function device for channel type {channel_type:#x}")
    devices = (sysfs or Sysfs()).function_devices(location, kind)
    numbers = [device.channel for device in devices if device.channel is not None]
    if len(numbers) != 1:
        pytest.fail(f"the driver exposes {len(numbers)} {kind} channel(s): {numbers}")
    return numbers[0]


def function_names(location: UsbLocation, sysfs: Sysfs | None = None) -> set[str]:
    """Save the auxiliary names while sysfs can still attribute them to the interface."""
    return {device.name for device in (sysfs or Sysfs()).function_devices(location)}


def _log_prefixes(location: UsbLocation, functions: set[str]) -> list[str]:
    return [f"obmf {location.sysfs_name}: ", *(f"{name}: " for name in functions)]


def problem_lines(
    lines: list[str], location: UsbLocation, functions: set[str] | None = None
) -> list[str]:
    """What a test treats as a fault in the kernel log: an oops (``BUG:``, ``Oops``), a
    ``WARNING:`` with a stack trace, and any line of the driver for ``location`` that says
    error or warning.  Empty when the log is clean."""
    if functions is None:
        functions = function_names(location)
    prefixes = _log_prefixes(location, functions)
    return [
        line
        for line in lines
        if any(marker in line for marker in KERNEL_FAULT_MARKERS)
        or any(
            prefix in line and DRIVER_PROBLEM_WORDS.search(line.split(prefix, 1)[1])
            for prefix in prefixes
        )
    ]
