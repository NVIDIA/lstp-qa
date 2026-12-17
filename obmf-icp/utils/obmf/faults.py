# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Transfer faults, resets and suspend, for the reliability test cases.

OBMF-ICP 1.0.0 section 5.15 (reset behaviour), Errata 1 issues 8 and 9, USB Device Class
Specification for OBMF-ICP 1.0.0 section 8 (error recovery).

``suspend_and_resume`` and ``usb_address`` need a bench that can suspend a port or read the host
controller; a test skips when the bench cannot.
"""

from __future__ import annotations

import random
import struct
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from utils.stimulus import PowerSwitch
from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import BulkMessage, UsbError, UsbStall, WireInterface

from .channel0 import OBMF_VER
from .discovery import power_cycle
from .errors import ObmfError, ObmfUnavailable
from .messages import (
    SHORT_WRITE_OVERHEAD,
    byte_pattern,
    frame,
    parse_message,
    short_read,
    short_write,
)
from .multichannel import DataChannels

SYSFS_USB_DEVICES = Path("/sys/bus/usb/devices")
RESUME_SETTLE_S = 0.5  # the device answers again after the resume
SUSPEND_WAIT_S = 5.0  # how long a device may take to reach runtime_status "suspended"
SUSPEND_POLL_S = 0.05
LONG_READ_EXTRA_BYTES = 40  # past wMaxPacketSize, so the response spans two packets
UNLISTED_CHANNEL = 0xEE
RESERVED_MMIO_TYPES = (4, 7)
RESERVED_GPIO_COMMANDS = (6, 0xFF)
RESERVED_I2C_COMMANDS = (5, 0x7F)
SERIAL_RESERVED_BITS = 0xF0


class Fault(Enum):
    """The ten ways the reliability cases damage a transfer (TS-WIRE-RAS-008)."""

    TWO_BYTE_TRANSFER = "a Bulk OUT transfer of 2 bytes (00 00)"
    ZERO_LENGTH_PACKET = "a zero-length packet with no message in progress"
    WRONG_SIZE = "a Short Read whose header Size says 99"
    UNKNOWN_CHANNEL = "a request to channel 0xEE"
    OVERSIZED_TRANSFER = "a transfer of wMaxWrTransferSize + wMaxPacketSize bytes"
    UNFINISHED_PACKET = "one full wMaxPacketSize packet with no short packet"
    ABANDONED_RESPONSE = "a response read only as far as its first packet"


def inject(link: WireInterface, fault: Fault) -> bool:
    """Send ``fault`` once and return whether a transfer reported STALL.

    Leave the pipes as the fault left them so the test can inspect and clear a halt.
    """
    wrong_size = bytearray(short_read(OBMF_VER, 2))
    wrong_size[2:4] = (99).to_bytes(2, "little")
    try:
        if fault is Fault.TWO_BYTE_TRANSFER:
            link.send_message(b"\x00\x00")
        elif fault is Fault.ZERO_LENGTH_PACKET:
            link.send_zlp()
        elif fault is Fault.WRONG_SIZE:
            link.send_message(bytes(wrong_size))
        elif fault is Fault.UNKNOWN_CHANNEL:
            link.send_message(frame(UNLISTED_CHANNEL, bytes(8)))
        elif fault is Fault.OVERSIZED_TRANSFER:
            length = link.functional().w_max_wr_transfer_size + link.max_out_packet_size
            link.send_message(bytes(length))
        elif fault is Fault.UNFINISHED_PACKET:
            link.send_message(bytes(link.max_out_packet_size), zlp=False)
        elif fault is Fault.ABANDONED_RESPONSE:
            read_first_packet_only(link, OBMF_VER, link.max_packet_size + LONG_READ_EXTRA_BYTES)
    except UsbStall:
        return True
    return False


@dataclass(frozen=True)
class MalformedFrame:
    """One bad request and the answer the spec gives it (TS-WIRE-RAS-007)."""

    kind: str  # for example "unlisted channel number"
    request: bytes
    expected_status: int | None  # 0x05, 0x01 or 0x06; ``None`` when the Device must not answer


def malformed_frames(channels: DataChannels, seed: int) -> list[MalformedFrame]:
    """The kinds of malformed frame, each once, in an order drawn from ``seed``: an unlisted channel
    number; a Channel 0 MMIO transaction type 4 and 7; a Size above the length of the frame; a GPIO
    command 6 and 0xFF; a Serial request with bits 7:4 set; an I2C command 5 and 0x7F; a payload
    above MAX_REQUEST_PAYLOAD_SIZE on each data channel.  A truncated or extended read, a read
    length above the Short Read limit and an address beyond the register space are left out: the
    spec does not give their status."""
    gpio, i2c, serial = (channels.gpio, channels.i2c, channels.serial)
    register_read = struct.pack("<IH", 0, 2)
    frames = [MalformedFrame("unlisted channel number", frame(UNLISTED_CHANNEL, bytes(8)), 0x05)]
    frames += [
        MalformedFrame(
            f"Channel 0 MMIO transaction type {kind}",
            frame(0, bytes([kind, 0]) + register_read),
            0x01,
        )
        for kind in RESERVED_MMIO_TYPES
    ]
    frames += [
        MalformedFrame(f"GPIO command {command:#04x}", frame(gpio.number, bytes([command])), 0x01)
        for command in RESERVED_GPIO_COMMANDS
    ]
    frames += [
        MalformedFrame(
            f"I2C command {command:#04x}", frame(i2c.number, bytes([command, 0x50, 0, 0])), 0x01
        )
        for command in RESERVED_I2C_COMMANDS
    ]
    frames.append(
        MalformedFrame(
            "Serial request with bits 7:4 set",
            frame(serial.number, bytes([SERIAL_RESERVED_BITS, 0, 0])),
            0x01,
        )
    )
    frames += [
        MalformedFrame(
            f"payload above MAX_REQUEST_PAYLOAD_SIZE on channel {number}",
            frame(number, bytes(largest + 1)),
            0x06,
        )
        for number, largest in (
            (gpio.number, gpio.max_request),
            (i2c.number, channels.i2c_limits.max_request),
            (serial.number, serial.max_request),
        )
    ]
    disagreeing = bytearray(short_read(OBMF_VER, 2))
    disagreeing[2:4] = (len(disagreeing) + 20).to_bytes(2, "little")
    frames.append(MalformedFrame("Size above the length", bytes(disagreeing), None))
    random.Random(seed).shuffle(frames)
    return frames


def clear_halt_on(link: WireInterface, endpoint: str) -> None:
    """Send CLEAR_FEATURE(ENDPOINT_HALT) to one endpoint: ``"bulk-out"``, ``"bulk-in"`` or
    ``"interrupt-in"``.  Fails the test when the request is stalled on the control pipe."""
    interface = link.obmf_interface()
    kinds = {
        "bulk-out": (TransferType.BULK, Direction.OUT),
        "bulk-in": (TransferType.BULK, Direction.IN),
        "interrupt-in": (TransferType.INTERRUPT, Direction.IN),
    }
    transfer_type, direction = kinds[endpoint]
    address = interface.endpoints(transfer_type, direction)[0].b_endpoint_address
    try:
        link.clear_halt(address)
    except UsbError as problem:
        raise ObmfError(f"CLEAR_FEATURE(ENDPOINT_HALT) on {endpoint} was refused: {problem}")


def interface_class_codes(link: WireInterface) -> tuple[int, int, int]:
    """bInterfaceClass, bInterfaceSubClass and bInterfaceProtocol of the OBMF-ICP interface, read
    from a fresh descriptor dump."""
    return link.obmf_interface().interface.class_triple


def answer_status(messages: list[BulkMessage]) -> int | None:
    """The Status of the first response in ``messages``; ``None`` when the list is empty."""
    return parse_message(messages[0].data).status if messages else None


def clear_both_halts(link: WireInterface) -> None:
    """Send CLEAR_FEATURE(ENDPOINT_HALT) to Bulk OUT and to Bulk IN.  Fails the test when either
    request is stalled on the control pipe."""
    clear_halt_on(link, "bulk-out")
    clear_halt_on(link, "bulk-in")


def cut_write_short(link: WireInterface, address: int, *, packets: float) -> None:
    """Send the whole packets of a Channel 0 Short Write to ``address`` that is ``packets`` x
    wMaxPacketSize bytes long, and nothing more: no short packet and no zero-length packet.

    ``packets`` is 2 (the message is two whole packets, and only the ZLP that would end it is
    missing) or 2.5 (the last, half packet that would end it is missing, so the transfer stops
    inside the payload).  A transfer that includes the half packet would be ended by it, so that
    case is never sent whole.
    """
    maximum = link.max_out_packet_size
    message_length = int(packets * maximum)
    request = short_write(address, byte_pattern(message_length - SHORT_WRITE_OVERHEAD))
    whole_packets_only = request[: int(packets) * maximum]
    try:
        link.send_message(whole_packets_only, zlp=False)
    except UsbStall:
        pass  # the cut is longer than wMaxWrTransferSize: the Device halts the endpoint


def send_oversized_write(link: WireInterface, address: int, data: bytes) -> None:
    """Send one Bulk OUT transfer of wMaxWrTransferSize + wMaxPacketSize bytes whose payload is
    a Channel 0 Short Write of ``data`` at ``address``.  A stall or a silent drop both return."""
    length = link.functional().w_max_wr_transfer_size + link.max_out_packet_size
    padding = bytes(length - len(short_write(address, data)))
    try:
        link.send_message(short_write(address, data + padding))
    except UsbStall:
        pass  # a stall and a silent drop both mean the Device did not take it


def read_first_packet_only(link: WireInterface, address: int, length: int) -> bytes:
    """Send a Short Read of ``length`` bytes (longer than wMaxPacketSize) and return the first
    Bulk IN packet, leaving the rest of the response unread."""
    link.send_message(short_read(address, length))
    packet = link.read_packet(1.0)
    if packet is None:
        raise ObmfError("no Bulk IN packet answered the long read")
    return packet.data


def port_resets_while_transfer_is_open(link: WireInterface, case: str) -> None:
    """Leave a transfer open, then issue a USB port reset.  ``case`` is ``"A"`` (two full Bulk
    OUT packets, no short packet) or ``"B"`` (a response longer than wMaxPacketSize, first packet
    read).  Returns once the Device enumerates again and ``link`` is claimed."""
    if case == "A":
        cut_write_short(link, 0, packets=2)
    else:
        read_first_packet_only(link, OBMF_VER, link.max_packet_size + LONG_READ_EXTRA_BYTES)
    link.reset_port()


class Reset(Enum):
    """A Device Reset: any event that makes the Device enumerate again (the suite's reading)."""

    PORT = "USB port reset"
    BUS = "USB bus reset"
    POWER_CYCLE = "power cycle"


def reset_device_by(
    kind: Reset, link: WireInterface, power_switch: PowerSwitch | None = None
) -> None:
    """Reset the Device by ``kind``, wait until it enumerates, and claim it again.  A power cycle
    needs ``power_switch``; the test skips on a bench that has none."""
    if kind is Reset.POWER_CYCLE:
        if power_switch is None:
            raise ObmfUnavailable("the bench has no power switch")
        power_cycle(link, power_switch)
    else:
        link.reset_port()  # a bus reset reaches the Device as a reset of its port


def _device_directory(link: WireInterface) -> Path:
    """The sysfs directory of the USB device (``/sys/bus/usb/devices/1-2``).  Skips the test on a
    bench with no such directory, such as the simulator, or a link with no USB location."""
    if link.location is None:
        raise ObmfUnavailable(
            "this link has no USB location, so there is no sysfs directory to use"
        )
    name = link.location.sysfs_name.partition(":")[0]
    path = SYSFS_USB_DEVICES / name
    if not path.is_dir():
        raise ObmfUnavailable(f"this host cannot suspend the port: there is no {path}")
    return path


def suspend_and_resume(link: WireInterface, seconds: float) -> None:
    """Suspend the port for ``seconds`` (runtime autosuspend of the device), then resume it.  Skips
    the test on a bench that cannot suspend the port: no sysfs power control, no permission to
    write it, or a device that does not reach ``suspended``.

    The ``seconds`` are counted from the moment ``runtime_status`` reads ``suspended`` (a device
    may need up to ``SUSPEND_WAIT_S`` to get there).  The power settings are put back whatever
    happened; each one is tried even when another cannot be written.
    """
    power = _device_directory(link) / "power"
    control, delay = power / "control", power / "autosuspend_delay_ms"
    try:
        control_before, delay_before = control.read_text().strip(), delay.read_text().strip()
    except OSError as error:
        raise ObmfUnavailable(f"this host cannot suspend the port: {error}")
    try:
        why_not = _hold_suspended(power, seconds)
    except BaseException:
        _restore_power_settings(power, control_before, delay_before)  # the error in flight wins
        raise
    problems = _restore_power_settings(power, control_before, delay_before)
    if problems:
        raise ObmfError(
            f"the power settings of {power} could not be put back: {'; '.join(problems)}"
        )
    if why_not:
        raise ObmfUnavailable(f"this host cannot suspend the port: {why_not}")
    time.sleep(RESUME_SETTLE_S)


def _hold_suspended(power: Path, seconds: float) -> str:
    """Autosuspend the device at once and keep it suspended for ``seconds``.

    Returns "" on success, otherwise why the bench cannot do it (the caller skips).
    """
    status_file = power / "runtime_status"
    try:
        (power / "autosuspend_delay_ms").write_text("0")
        (power / "control").write_text("auto")
        wait_ends = time.monotonic() + SUSPEND_WAIT_S
        while (status := status_file.read_text().strip()) != "suspended":
            if time.monotonic() >= wait_ends:
                return f"runtime_status reads {status!r} {SUSPEND_WAIT_S} s after autosuspend"
            time.sleep(SUSPEND_POLL_S)
        time.sleep(seconds)
        status = status_file.read_text().strip()
    except OSError as error:
        return str(error)
    return "" if status == "suspended" else f"runtime_status reads {status!r} after the hold"


def _restore_power_settings(power: Path, control_before: str, delay_before: str) -> list[str]:
    """Resume the device and write the saved settings back; the problems, one per failed write."""
    steps = (
        ("control", "on"),  # a write of "on" resumes the device
        ("autosuspend_delay_ms", delay_before),
        ("control", control_before),
    )
    problems = []
    for name, value in steps:
        try:
            (power / name).write_text(value)
        except OSError as error:
            problems.append(f"{name} = {value!r}: {error}")
    return problems


def usb_address(link: WireInterface) -> int:
    """The USB address the Device holds now (from the host controller; the bench reads it, the
    Device has no register for it)."""
    return int((_device_directory(link) / "devnum").read_text())
