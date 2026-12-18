# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A readable trace of what the simulated Device receives, answers and decides.

Two streams, so that the amount of output can be chosen:

``traffic``  every request and response (decoded, with register names and bit names), USB
             events (configuration, bus reset, halted endpoints, dropped messages), resets, and
             the requests the Device sends on its own.
``logic``    why the Device did what it did: "applying the buffered configuration now",
             "APPLY ignored: committed (locked) and runtime configuration is off", "commit now:
             saved Channel 0 and ch3 HUB_UART".  A commentary on the traffic lines around it.

The simulator is silent by default.  Turn it on with ``--simulator-trace`` (traffic and logic) or
``--simulator-trace=traffic`` (traffic only) on the pytest command line, or with the environment
variable ``OBMF_SIM_TRACE=all`` (or ``traffic``).  pytest hides output of passing tests: add
``-s`` to see the trace live; a failing test shows it under "Captured stderr".  With
``--simulator-trace-file PATH`` the trace goes to that file instead of stderr, whatever pytest
captures (an unattended run uses it to keep the trace of every test).

A trace line looks like this (``>>`` from the host, ``<<`` from the Device, ``!!`` an event,
``..`` a decision)::

  sim  187.3 ms   >> ch0 Short Write ch1 HUB_GPIO.CHANNEL_CONTROL (0x0414) = 05 [ENABLE|APPLY]
  sim  187.3 ms        .. ch1 HUB_GPIO: applying the buffered configuration now (702 bytes)
  sim  187.3 ms        .. ch1 HUB_GPIO: accepted, the configuration is in effect
  sim  187.4 ms   << ch0 SUCCESS
"""

from __future__ import annotations

import io
import os
import re
import struct
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from . import registers as reg
from .messages import Message, Status

MAX_HEX_BYTES = 32  # longer data is cut: "00 01 ... (+700 bytes)"
START = time.monotonic()
_file: TextIO | None = None  # where the trace goes; None means stderr


class Stream:
    """One kind of trace line.  ``write`` does nothing until the stream is turned on.

    (The standard ``logging`` module is not used: pytest adds its own capture handlers to every
    logger, so each line would be printed twice when a test fails.)
    """

    def __init__(self) -> None:
        self.enabled = False

    def write(self, message: str, *args: object) -> None:
        if self.enabled:
            elapsed_ms = (time.monotonic() - START) * 1000
            text = message % args if args else message
            _emit(f"sim {elapsed_ms:9.1f} ms  {text}\n")


def _emit(line: str) -> None:
    """Write one trace line to the file, or to stderr.

    A trace that cannot be written must not break the USB transfer that caused the line: a full
    disk would otherwise end the USB/IP session half way through SET_CONFIGURATION.  A failed
    trace file is given up (the trace goes to stderr from then on) and a failed stderr turns the
    trace off; either way one notice says so.
    """
    output = _file or sys.stderr  # stderr as it is *now*, which pytest may have replaced
    try:
        output.write(line)
        output.flush()
        return
    except (OSError, ValueError) as error:  # ValueError: the stream was closed under us
        failure = error
    if _file is not None:
        close_file()
        _notice(f"simulator trace: the trace file cannot be written ({failure}); "
                "the trace goes to stderr from now on")  # fmt: skip
        _emit(line)
    else:
        traffic.enabled = logic.enabled = False
        _notice(f"simulator trace: stderr cannot be written ({failure}); the trace is off")


def _notice(text: str) -> None:
    """Say something about the trace itself, when stderr still takes it."""
    try:
        sys.stderr.write(text + "\n")
    except (OSError, ValueError):
        pass  # nowhere is left to say it


traffic = Stream()
logic = Stream()


def enable(*, logic_too: bool = True) -> None:
    """Start tracing to stderr.  ``logic_too=False`` leaves out the decisions."""
    traffic.enabled = True
    logic.enabled = logic_too


def disable() -> None:
    """Stop tracing."""
    traffic.enabled = logic.enabled = False


def write_to_file(path: Path) -> None:
    """Send the trace to ``path`` (replaced if it exists) instead of stderr."""
    global _file
    close_file()
    _file = path.open("w", encoding="utf-8")


def close_file() -> None:
    """Go back to writing the trace to stderr."""
    global _file
    finished, _file = _file, None
    if finished is not None:
        try:
            finished.close()
        except OSError:
            pass  # closing flushes, and a file that could not be written cannot be flushed


@contextmanager
def isolated() -> Iterator[None]:
    """Run a block with the trace off and going to stderr; afterwards put back what it was.

    What the session asked for with ``--simulator-trace``, ``--simulator-trace-file`` or
    ``OBMF_SIM_TRACE`` is untouched by whatever the block enables, redirects or closes.  A trace
    file that the block opened is closed on the way out.
    """
    global _file
    saved_file, saved_flags = _file, (traffic.enabled, logic.enabled)
    _file = None
    disable()
    try:
        yield
    finally:
        if _file is not None:
            close_file()
        _file = saved_file
        traffic.enabled, logic.enabled = saved_flags


@contextmanager
def captured(*, logic_too: bool = True) -> Iterator[io.StringIO]:
    """Trace into a string for the length of the block, whatever the session's trace settings."""
    global _file
    with isolated():
        text = io.StringIO()
        _file = text
        enable(logic_too=logic_too)
        try:
            yield text
        finally:
            _file = None  # ``isolated`` closes what is left, and ``text`` must stay readable


def enable_from_option(value: str | None) -> None:
    """``--simulator-trace`` or ``OBMF_SIM_TRACE``: ``all`` (or empty) or ``traffic``."""
    if value is None:
        return
    if value not in ("", "all", "traffic"):
        raise ValueError(f"trace {value!r}: use 'all' or 'traffic'")
    enable(logic_too=value != "traffic")


enable_from_option(os.environ.get("OBMF_SIM_TRACE"))


CANNOT_LOCK = "the Device is not in manufacturing mode, or its configuration is committed already"


def tracing() -> bool:
    """True when the traffic trace is on (the logic trace is on only with it)."""
    return traffic.enabled


def event(message: str, *args: object) -> None:
    """A line in the traffic trace that is not a request or a response: a reset, a USB event."""
    traffic.write(" !! " + message, *args)


def say(message: str, *args: object) -> None:
    """A line in the logic trace: what the Device decided and why."""
    logic.write("      .. " + message, *args)


# ------------------------------------------------------------------ formatting helpers


def hex_bytes(data: bytes, limit: int = MAX_HEX_BYTES) -> str:
    shown = " ".join(f"{byte:02x}" for byte in data[:limit])
    return shown + (f" ... (+{len(data) - limit} bytes)" if len(data) > limit else "")


def flag_names(value: int, names: dict[int, str]) -> str:
    """``[ENABLE|APPLY]`` for the set bits that have a name; empty string when none."""
    set_names = [name for mask, name in names.items() if value & mask]
    return f" [{'|'.join(set_names)}]" if set_names else ""


CONFIG_STATUS_BITS = {
    reg.MANUF_CONFIG_LOCK_SUPPORTED: "LOCK_SUPPORTED",
    reg.MANUF_CONFIG_LOCKED: "LOCKED",
    reg.RUNTIME_CONFIG_SUPPORTED: "RUNTIME_SUPPORTED",
    reg.MANUF_CONFIG_VALID: "VALID",
    reg.RUNTIME_CONFIG_APPLIED: "RUNTIME_APPLIED",
    reg.CONFIGURATION_VALID: "CONFIG_VALID",
    reg.CONFIGURATION_LOCKED: "CONFIG_LOCKED",
}
CONFIG_CONTROL_BITS = {
    reg.RUNTIME_CONFIG_DISABLE: "RUNTIME_CONFIG_DISABLE",
    reg.MANUF_PERSIST_ON_APPLY: "PERSIST_ON_APPLY",
    reg.APPLY_CONFIGURATION: "APPLY_CONFIGURATION",
    reg.MANUF_CONFIG_LOCK_REQUEST: "LOCK_REQUEST",
    reg.MANUF_CONFIG_LOCK_COMMIT: "COMMIT",
}
CHANNEL_CONTROL_BITS = {
    reg.CONTROL_ENABLE: "ENABLE",
    reg.CONTROL_RESET: "RESET",
    reg.CONTROL_APPLY: "APPLY",
    reg.CONTROL_LOCK_REQUEST: "LOCK_REQUEST",
    reg.CONTROL_CLEAR_ERROR: "CLEAR_ERROR",
    reg.CONTROL_RUNTIME_CONFIG_DISABLE: "RUNTIME_CONFIG_DISABLE",
}
CHANNEL_STATUS_BITS = {
    reg.STATUS_RESET_DONE: "RESET_DONE",
    reg.STATUS_CONFIG_VALID: "VALID",
    reg.STATUS_CONFIG_LOCKED: "LOCKED",
    reg.STATUS_ERROR: "ERROR",
    reg.STATUS_RUNTIME_CONFIG_SUPPORTED: "RUNTIME_SUPPORTED",
    reg.STATUS_ENABLED: "ENABLED",
}
HEALTH_NAMES = {
    reg.HEALTH_OK: "ready",
    reg.HEALTH_DISABLED: "disabled",
    reg.HEALTH_CONFIG_ERROR: "not ready",
    reg.HEALTH_ERROR: "channel error",
}


# (first address or offset, size, name), Tables 64 and 65 with Errata 1 issues 7 and 8.
CHANNEL0_REGISTERS = (
    (reg.OBMF_VER, 2, "OBMF_VER"),
    (reg.VENDOR_ID, 2, "VENDOR_ID"),
    (reg.DEVICE_ID, 2, "DEVICE_ID"),
    (reg.DEVICE_NAME, reg.DEVICE_NAME_SIZE, "OBMF_DEVICE_NAME"),
    (reg.NUM_OF_CHANNELS, 1, "NUM_OF_CHANNELS"),
    (reg.RESERVED, 1, "reserved"),
    (reg.CONFIG_STATUS, 2, "CONFIG_STATUS"),
    (reg.CONFIG_CONTROL, 2, "CONFIG_CONTROL"),
    (reg.VENDOR_CONFIGURATION_OFFSET, 4, "VENDOR_CONFIGURATION_OFFSET"),
)
HEADER = reg.ERRATA1_HEADER
HEADER_REGISTERS = (
    (reg.CHANNEL_TYPE, 1, "CHANNEL_TYPE"),
    (reg.CHANNEL_NUMBER, 1, "CHANNEL_NUMBER"),
    (reg.CHANNEL_NAME, reg.CHANNEL_NAME_SIZE, "CHANNEL_NAME"),
    (reg.DEVICE_ROLE, 1, "DEVICE_ROLE"),
    (HEADER.status, HEADER.status_size, "CHANNEL_STATUS"),
    (HEADER.control, HEADER.control_size, "CHANNEL_CONTROL"),
    (HEADER.specific_status, 1, "CHANNEL_SPECIFIC_STATUS"),
    (HEADER.specific_control, 1, "CHANNEL_SPECIFIC_CONTROL"),
    (HEADER.max_request_payload_size, 2, "MAX_REQUEST_PAYLOAD_SIZE"),
    (HEADER.max_response_payload_size, 2, "MAX_RESPONSE_PAYLOAD_SIZE"),
    (HEADER.config_size, 4, "CONFIG_SIZE"),
)


@dataclass(frozen=True)
class RegisterMap:
    """What the trace needs to name an MMIO address: the channel names and where the vendor
    region starts."""

    channel_names: Sequence[str]
    vendor_start: int

    def name_of(self, address: int) -> str:
        """``CONFIG_STATUS``, ``ch1 HUB_GPIO.CHANNEL_CONTROL``, ``vendor+0x10`` ..."""
        if address >= self.vendor_start:
            return f"vendor+{address - self.vendor_start:#x}"
        if address < reg.FIRST_CHANNEL_SLOT:
            return self._channel0_name(address)
        position, offset = divmod(address - reg.FIRST_CHANNEL_SLOT, reg.CHANNEL_SLOT_SIZE)
        owner = f"ch{position + 1} {self.channel_names[position]}"
        if offset >= HEADER.configuration_data:
            return f"{owner}.CONFIGURATION_DATA+{offset - HEADER.configuration_data:#x}"
        return f"{owner}.{_lookup(HEADER_REGISTERS, offset, 'header')}"

    def register_started_by(self, address: int) -> tuple[str, int] | None:
        """(name, size) of the register that ``address`` is the first byte of; ``None`` if it is
        not the first byte of one.

        Data that begins there starts with the value of that register, so its flags can be
        named.  Data that begins earlier (a read from OBMF_VER on) does not: its first bytes are
        another register's.
        """
        if address >= self.vendor_start:
            return None
        if address < reg.FIRST_CHANNEL_SLOT:
            if address >= reg.CHANNEL_OFFSETS:
                return None
            table, owner, local = CHANNEL0_REGISTERS, "", address
        else:
            position, local = divmod(address - reg.FIRST_CHANNEL_SLOT, reg.CHANNEL_SLOT_SIZE)
            if local >= HEADER.configuration_data:
                return None
            table = HEADER_REGISTERS
            owner = f"ch{position + 1} {self.channel_names[position]}."
        for first, size, name in table:
            if first == local:
                return owner + name, size
        return None

    def span_name(self, address: int, length: int) -> str:
        """The register at ``address``, or ``first .. last`` when the read covers several."""
        first, last = self.name_of(address), self.name_of(address + length - 1)
        same_register = re.sub(r"\+\w+$", "", first) == re.sub(r"\+\w+$", "", last)
        return first if same_register else f"{first} .. {last}"

    def _channel0_name(self, address: int) -> str:
        if address >= reg.CHANNEL_OFFSETS:
            return f"CHANNEL_OFFSET[{(address - reg.CHANNEL_OFFSETS) // 4}]"
        return _lookup(CHANNEL0_REGISTERS, address, "channel 0")


def _lookup(table: Sequence[tuple[int, int, str]], address: int, where: str) -> str:
    for first, size, name in table:
        if first <= address < first + size:
            inside = f"+{address - first}" if address != first else ""
            return name + inside
    return f"({where} {address:#x})"


def decode_register_value(register: str, data: bytes) -> str:
    """Bit names for the registers that are bit fields, for a value of 1 to 4 bytes."""
    value = int.from_bytes(data[:4], "little")
    if register.endswith("CONFIG_STATUS"):
        return flag_names(value, CONFIG_STATUS_BITS)
    if register.endswith("CONFIG_CONTROL"):
        return flag_names(value, CONFIG_CONTROL_BITS)
    if register.endswith(".CHANNEL_CONTROL"):
        return flag_names(value, CHANNEL_CONTROL_BITS)
    if register.endswith(".CHANNEL_STATUS"):
        health = HEALTH_NAMES.get(value & 0x0F, f"health {value & 0x0F}")
        return f" [{health}]" + flag_names(value, CHANNEL_STATUS_BITS)
    return ""


def status_text(status: int, names: dict[int, str] | None = None) -> str:
    if names and status in names:
        return f"{names[status]} ({status:#04x})"
    try:
        return f"{Status(status).name} ({status:#04x})" if status else "SUCCESS"
    except ValueError:
        return f"status {status:#04x}"


# ------------------------------------------------------------------ requests and responses

MMIO_STATUS_NAMES = {reg.MMIO_ADDRESS_OUT_OF_RANGE: "ADDRESS_OUT_OF_RANGE"}


@dataclass(frozen=True)
class Reading:
    """What the response to a Short Read needs from its request."""

    register: str  # what the read is called: a register, or ``first .. last``
    bit_field: tuple[str, int] | None = None  # (name, size) of the register the data begins with


def _decode_bit_field(bit_field: tuple[str, int] | None, data: bytes) -> str:
    """The flags of the register the data begins with; nothing when it begins with none."""
    if bit_field is None:
        return ""
    name, size = bit_field
    return decode_register_value(name, data[:size])


def describe_mmio_request(payload: bytes, registers: RegisterMap) -> tuple[str, Reading | None]:
    """The text of a Channel 0 request, and what its response needs to be decoded."""
    if len(payload) >= reg.SHORT_READ_SIZE and payload[0] & 0x07 == reg.SHORT_READ:
        address, length = struct.unpack_from("<IH", payload, 2)
        register = registers.span_name(address, max(length, 1))
        reading = Reading(register, registers.register_started_by(address))
        return f"Short Read {register} ({address:#06x}, {length} byte(s))", reading
    if len(payload) >= reg.SHORT_WRITE_MIN_SIZE and payload[0] & 0x07 == reg.SHORT_WRITE:
        address = struct.unpack_from("<I", payload, 2)[0]
        data = payload[6:]
        register = registers.name_of(address)
        text = f"Short Write {register} ({address:#06x}) = {hex_bytes(data)}"
        flags = _decode_bit_field(registers.register_started_by(address), data)
        return text + flags, None
    return f"malformed MMIO request: {hex_bytes(payload)}", None


def log_request(request: Message, registers: RegisterMap, channel) -> Reading | None:
    """Log one message from the host.  ``channel`` is the addressed channel, or ``None``.

    Returns what ``log_response`` needs to decode the answer to a Short Read.
    """
    if request.is_response:
        traffic.write(" >> ch%d the host answers a request of the Device", request.channel)
        return None
    reading = None
    if request.channel == 0:
        text, reading = describe_mmio_request(request.payload, registers)
    elif channel is not None:
        text = channel.describe_request(request.payload)
    else:
        text = f"to a channel the Device does not have: {hex_bytes(request.payload)}"
    reserved = " (Status field is reserved, should be 0)" if request.status else ""
    traffic.write(" >> ch%d %s%s", request.channel, text, reserved)
    return reading


def log_response(reply: Message | None, reading: Reading | None, channel) -> None:
    """Log the Device's answer to the request ``log_request`` logged."""
    if reply is None:
        return
    names = MMIO_STATUS_NAMES if channel is None else channel.STATUS_NAMES
    text = status_text(reply.status, names)
    if reply.status == Status.SUCCESS and channel is not None and reply.payload:
        text += " " + channel.describe_response(reply.payload)
    elif reply.status == Status.SUCCESS and reading and len(reply.payload) > 2:
        data = reply.payload[2:]
        text += f" {reading.register} = {hex_bytes(data)}"
        text += _decode_bit_field(reading.bit_field, data)
    traffic.write(" << ch%d %s", reply.channel, text)
