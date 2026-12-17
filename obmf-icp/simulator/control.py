# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fault injection: the one door through which the simulated Device is made to misbehave.

Without a command the simulator follows the specification.  A fault exists only after somebody
sends a command on the *control channel*: one line of text per command, one line of text back.
Nothing else arms a fault: the rest of the simulator contains no way to ask for one, only the
places where an armed fault takes effect (``FaultState``, below, asked by ``UsbFunction``).

This file has four parts, top to bottom:

1. ``FaultState``       what can be armed on a USB function, and what it does when it fires.
2. ``FaultCommands``    the command lines (``report-version 0x200``) and what each one arms.
3. ``ControlServer``    the TCP server that carries command lines to ``FaultCommands``.
4. ``ControlClient``    what a test uses: it implements ``DeviceSimulator``
                        (``utils/usb/usb.py``) by sending command lines.  A line can go over TCP
                        (``SocketLine``, the standalone simulator) or straight to a
                        ``FaultCommands`` in the same process (``DirectLine``, ``--simulator``).
                        Both carry the same text, so a test cannot tell them apart.

Typing the commands by hand (standalone simulator, ``python -m simulator.serve --control 3241``)::

    $ nc localhost 3241
    report-version 0x0200
    ok OBMF_VER now reads 0x0200
    status
    ok armed: nothing

Every command and what it does is listed by ``help``.  Each arming and each firing is also a
``!! fault:`` line in the trace (``--simulator-trace``).
"""

from __future__ import annotations

import socket
import socketserver
import struct
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING

from utils.stimulus import ALWAYS
from utils.usb.errors import UsbError

from . import registers as reg
from . import trace
from .i2c import SDA_STUCK_PERMANENT, SDA_STUCK_TARGET
from .messages import HEADER, RESPONSE_BIT, Message

if TYPE_CHECKING:
    from .channel import Channel
    from .usb import UsbFunction

DEFAULT_CONTROL_PORT = 3241
SIZE_FIELD = slice(2, 4)  # bytes 3:2 of the message header
CHANNEL_TYPES = {
    "mmio": reg.TYPE_MMIO,
    "gpio": reg.TYPE_GPIO,
    "serial": reg.TYPE_SERIAL,
    "i2c-controller": reg.TYPE_I2C_CONTROLLER,
}


class Disconnected(UsbError):
    """The Device has left the bus.  The USB/IP server drops the connection for this."""


class InjectedTransferError(UsbError):
    """A transfer failed on the wire.  The USB/IP server reports a protocol error for this."""


# =============================================================================================
# 1. What can be armed on a USB function
# =============================================================================================


@dataclass
class _ConfigurationWriteFailure:
    """Fail the ``write_number``-th Short Write into ``[first, end)``."""

    first: int
    end: int
    write_number: int
    seen: int = 0


class FaultState:
    """The faults armed on one USB function.  Nothing is armed until a command arms it.

    ``UsbFunction`` asks it at the places where a fault can take effect: ``check_connected`` at
    every USB operation, ``check_request`` for every message from the Host and ``shape_response``
    for every response.  Only ``FaultCommands`` arms anything.
    """

    def __init__(self) -> None:
        self.disconnected = False
        self.disconnect_fired = False  # a USB operation has met the armed disconnect
        self.stays_off_bus = False  # after the disconnect fires the Device is not plugged in again
        self.off_bus = False  # the disconnect fired and ``connect`` has not been sent
        self.hold_next: set[int] = set()  # channel numbers whose next response is kept back
        self.delays: dict[int, float] = {}  # channel number -> seconds every response waits
        self.wrong_size_extra = 0  # added to the Size field of the next response
        self.configuration_write_failure: _ConfigurationWriteFailure | None = None

    # ---- asked by the USB function
    def check_connected(self) -> None:
        if self.disconnected:
            self.disconnect_fired = True
            raise Disconnected("the Device was disconnected from the bus")

    def replug(self) -> None:
        """The Device is on the bus again (the USB/IP server calls this after it dropped the
        connection for ``Disconnected``).  A Device that was told to stay off the bus stays off
        until ``connect``."""
        self.disconnected = False
        self.disconnect_fired = False
        self.off_bus = self.stays_off_bus

    def arm_disconnect(self, *, stay: bool) -> None:
        """The Device leaves the bus at the next USB operation."""
        self.disconnected = True
        self.disconnect_fired = False
        self.stays_off_bus = stay

    def cancel_unfired_disconnect(self) -> bool:
        """Take back a disconnect that no USB operation has met yet; True if there was one.

        One that has fired is a Device that is off the bus: only ``connect`` plugs it in.
        """
        if not self.disconnected or self.disconnect_fired:
            return False
        self.connect()
        return True

    def connect(self) -> None:
        """Plug the Device in again: after a ``disconnect`` that stays off the bus, or to take
        back one that has not fired yet."""
        self.disconnected = False
        self.disconnect_fired = False
        self.stays_off_bus = False
        self.off_bus = False

    def check_request(self, request: Message) -> None:
        """Called with each message before the Device sees it; raises for a failed transfer."""
        fault = self.configuration_write_failure
        if fault is None or request.channel != 0 or request.is_response:
            return
        payload = request.payload
        if len(payload) < reg.SHORT_WRITE_MIN_SIZE or payload[0] & 0x07 != reg.SHORT_WRITE:
            return
        (address,) = struct.unpack_from("<I", payload, 2)
        if not fault.first <= address < fault.end:
            return
        fault.seen += 1
        if fault.seen == fault.write_number:
            self.configuration_write_failure = None
            trace.event(
                "fault: write %d into CONFIGURATION_DATA (%#06x) fails with a transfer error, "
                "the Device never sees it", fault.seen, address,
            )  # fmt: skip
            raise InjectedTransferError("USB transfer error (injected fault)")

    def shape_response(self, packed: bytes) -> bytes:
        """The response as it goes on the wire: with a wrong Size field if one is armed."""
        if not self.wrong_size_extra:
            return packed
        (size,) = struct.unpack_from("<H", packed, SIZE_FIELD.start)
        wrong = (size + self.wrong_size_extra) & 0xFFFF
        trace.event("fault: this response says Size %d, it carries %d byte(s)", wrong, size)
        self.wrong_size_extra = 0
        return packed[: SIZE_FIELD.start] + struct.pack("<H", wrong) + packed[SIZE_FIELD.stop :]

    def armed(self) -> list[str]:
        """What is armed now, for the ``status`` command."""
        armed = []
        if self.disconnected:
            armed.append("disconnect (the next USB operation drops the connection)")
        if self.off_bus:
            armed.append("off the bus (until connect)")
        if self.hold_next:
            armed.append(f"hold-response on channel(s) {sorted(self.hold_next)}")
        if self.delays:
            armed.append(f"delay-channel {self.delays}")
        if self.wrong_size_extra:
            armed.append(f"wrong-size {self.wrong_size_extra} (next response)")
        fault = self.configuration_write_failure
        if fault:
            armed.append(f"fail-config-write: write {fault.write_number}, {fault.seen} seen")
        return armed


# =============================================================================================
# 2. The commands
# =============================================================================================


class CommandError(Exception):
    """A command line that cannot be carried out; its text goes back after ``error``."""


def _number(text: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        raise CommandError(f"{text!r} is not a number (decimal or 0x...)") from None


def _channel_type(text: str) -> int:
    if text in CHANNEL_TYPES:
        return CHANNEL_TYPES[text]
    try:
        return int(text, 0)
    except ValueError:
        raise CommandError(
            f"channel type {text!r}: use {', '.join(CHANNEL_TYPES)} or a number"
        ) from None


def _hex_bytes(words: list[str]) -> bytes:
    try:
        return bytes.fromhex("".join(words))
    except ValueError:
        raise CommandError("the bytes must be hexadecimal, for example 00 00 08 00") from None


I2C_FAULT_HELP = (
    "scl-low | sda-low | sda-stuck (nothing frees it) | bus-busy | "
    "nack [n|always] | arbitration [n|always] | alert <address>"
)


I2C_TARGET_HELP = (
    "add <address> [hex bytes] (a target of your own, 256-byte memory) | remove <address> | "
    "memory <address> <offset> <hex bytes> | answer <address> <command code> <hex bytes> (a read "
    "after a write that starts with the code returns these bytes) | nack-byte <address> "
    "<index|off> | pec <address> <right|wrong> (the PEC byte after a block) | restore | list"
)


def _times(words: list[str]) -> int:
    """The optional count of a counted fault: a number, or ``always`` (the default)."""
    if not words or words[0] == "always":
        return ALWAYS
    count = _number(words[0])
    if count < 1:
        raise CommandError("the count must be at least 1, or 'always'")
    return count


def _describe(times: int) -> str:
    return "every" if times == ALWAYS else str(times)


def _expect(words: list[str], count: int, usage: str) -> None:
    if len(words) != count:
        raise CommandError(f"usage: {usage}")


class FaultCommands:
    """Carries out command lines on the USB function of the connection that is open now.

    ``function`` is asked for at each command, so a command works on the current connection.
    ``lock`` guards the function when other threads use it (the USB/IP server's lock).
    """

    def __init__(
        self,
        function: Callable[[], UsbFunction],
        lock: AbstractContextManager[object] | None = None,
    ) -> None:
        self._function = function
        self._lock = lock or nullcontext()
        self._commands: dict[str, tuple[Callable[[list[str]], str], str, str]] = {
            "help": (self._help, "help [command]", "list the commands, or explain one"),
            "status": (self._status, "status", "what is armed now"),
            "report-version": (
                self._report_version, "report-version <version>",
                "Channel 0 reports this OBMF_VER (0x0200 is major 2, minor 0) from now on",
            ),
            "wrong-size": (
                self._wrong_size, "wrong-size <extra-bytes>",
                "the Size field of the next response is that many bytes too large",
            ),
            "stall-bulk-in": (
                self._stall_bulk_in, "stall-bulk-in [<again>]",
                "Bulk IN halts: reads get a STALL until the Host clears the halt; the first "
                "<again> clears are followed by another halt (a fault the clear does not cure)",
            ),
            "disconnect": (
                self._disconnect, "disconnect [stay]",
                "the Device leaves the bus at the next USB operation (USB/IP: the connection "
                "closes and the Host can attach again; with 'stay' it cannot until connect)",
            ),
            "connect": (
                self._connect, "connect",
                "the Device is on the bus again after 'disconnect stay' (or the disconnect is "
                "taken back if it has not fired)",
            ),
            "hold-response": (
                self._hold_response, "hold-response <channel-type>",
                "the next response of that channel is kept back until release-responses",
            ),
            "release-responses": (
                self._release_responses, "release-responses",
                "send the responses that hold-response kept back, in the order the requests came",
            ),
            "delay-channel": (
                self._delay_channel, "delay-channel <channel-type> <seconds>",
                "every response of that channel is sent that long after its request, while the "
                "other channels answer at once; clear-faults undoes it",
            ),
            "malformed-response": (
                self._malformed_response, "malformed-response <kind>",
                "send one response that answers nothing, once: wrong-size (Size 2 bytes too "
                "large), unlisted-channel or unsolicited (RqResp=1 with no request)",
            ),
            "send-request": (
                self._send_request, "send-request <hex bytes>",
                "the Device sends these bytes to the Host on its own, unchecked: they may be "
                "malformed (a whole message: 4-byte header, then the payload)",
            ),
            "fail-config-write": (
                self._fail_config_write, "fail-config-write <channel-type> <n>",
                "the n-th Short Write (1 is the first, counting from now) into that channel's "
                "CONFIGURATION_DATA fails with a transfer error; the Device never sees it",
            ),
            "clear-faults": (
                self._clear_faults, "clear-faults",
                "forget the faults that were armed and did not fire: wrong-size, "
                "fail-config-write, hold-response, delay-channel, a disconnect that has not "
                "happened yet and the specific-control preloads (a test that ends early leaves "
                "them for the next one); report-version and stall-bulk-in stay, a halt being "
                "something the Host cures itself",
            ),
            "specific-control": (
                self._specific_control, "specific-control <channel-type> <value>",
                "CHANNEL_SPECIFIC_CONTROL of that channel holds this value, also after a "
                "channel reset, and all its bits are writable",
            ),
            "i2c-fault": (
                self._i2c_fault, "i2c-fault <fault> [value]",
                "disturb the I2C bus: " + I2C_FAULT_HELP,
            ),
            "i2c-release": (
                self._i2c_release, "i2c-release",
                "release every I2C fault (lines, bus, NACKs, arbitration) and put the targets "
                "back as the device file lists them",
            ),
            "i2c-target": (
                self._i2c_target, "i2c-target <action> ...",
                "play the targets on the I2C bus: " + I2C_TARGET_HELP,
            ),
            "i2c-log": (
                self._i2c_log, "i2c-log [count]",
                "the last transfers on the I2C bus (default 10): address, bytes written, bytes "
                "read, outcome",
            ),
            "i2c-log-clear": (
                self._i2c_log_clear, "i2c-log-clear", "forget the I2C bus log",
            ),
            "check-channel-types": (
                self._check_channel_types, "check-channel-types",
                "check that the hub lists an MMIO, a GPIO, a serial and an I2C controller channel",
            ),
        }  # fmt: skip

    def execute(self, line: str) -> str:
        """Run one command line.  Returns one reply line: ``ok ...`` or ``error ...``."""
        words = line.split()
        if not words:
            return "error empty command, try: help"
        handler = self._commands.get(words[0])
        if handler is None:
            reply = f"error unknown command {words[0]!r}, try: help"
        else:
            try:
                with self._lock:
                    reply = "ok " + handler[0](words[1:])
            except (CommandError, UsbError, ValueError) as error:
                reply = f"error {error}"
        trace.event("control: %s -> %s", line.strip(), reply)
        return reply

    # ---- helpers
    def _current(self) -> UsbFunction:
        return self._function()

    def _channel(self, channel_type: int) -> tuple[int, Channel]:
        """(position, channel) of the channel of ``channel_type``; the hub has one of each."""
        for position, channel in enumerate(self._current().device.channels.values()):
            if channel.type_code == channel_type:
                return position, channel
        raise CommandError(f"the simulated hub has no channel of type {channel_type:#04x}")

    # ---- the commands: each arms one fault and says what it did
    def _help(self, words: list[str]) -> str:
        if not words:
            return "commands: " + ", ".join(self._commands)
        if words[0] not in self._commands:
            raise CommandError(f"unknown command {words[0]!r}")
        _, usage, text = self._commands[words[0]]
        return f"{usage}: {text}"

    def _status(self, words: list[str]) -> str:
        _expect(words, 0, "status")
        function = self._current()
        armed = function.faults.armed()
        for channel in function.device.channels.values():
            armed += getattr(getattr(channel, "faults", None), "armed", list)()
        return "armed: " + ("; ".join(armed) if armed else "nothing")

    def _report_version(self, words: list[str]) -> str:
        _expect(words, 1, "report-version <version>")
        version = _number(words[0])
        trace.event("fault: OBMF_VER now reads %#06x", version)
        self._current().device.obmf_version = version
        return f"OBMF_VER now reads {version:#06x}"

    def _wrong_size(self, words: list[str]) -> str:
        _expect(words, 1, "wrong-size <extra-bytes>")
        extra = _number(words[0])
        trace.event("fault armed: the next response gets a Size %d too large", extra)
        self._current().faults.wrong_size_extra = extra
        return f"the next response gets a Size {extra} too large"

    def _stall_bulk_in(self, words: list[str]) -> str:
        if len(words) > 1:
            raise CommandError("usage: stall-bulk-in [<again>]")
        again = _number(words[0]) if words else 0
        if again < 0:
            raise CommandError("<again> cannot be negative")
        again_text = f", and again after the first {again} clear(s)" if again else ""
        trace.event("fault armed: Bulk IN stalls until CLEAR_FEATURE(ENDPOINT_HALT)" + again_text)
        self._current().halt_bulk_in(again)
        return "Bulk IN is halted"

    def _disconnect(self, words: list[str]) -> str:
        if words not in ([], ["stay"]):
            raise CommandError("usage: disconnect [stay]")
        stay = bool(words)
        suffix = " and stays off the bus until connect" if stay else ""
        trace.event("fault armed: the Device is disconnected at the next USB operation%s", suffix)
        self._current().faults.arm_disconnect(stay=stay)
        return "the Device is disconnected" + suffix

    def _connect(self, words: list[str]) -> str:
        _expect(words, 0, "connect")
        trace.event("fault undone: the Device is on the bus")
        self._current().faults.connect()
        return "the Device is on the bus"

    def _channel_number(self, channel_type: int) -> int:
        _, channel = self._channel(channel_type)
        for number, candidate in self._current().device.channels.items():
            if candidate is channel:
                return number
        raise CommandError(f"the simulated hub has no channel of type {channel_type:#04x}")

    def _hold_response(self, words: list[str]) -> str:
        _expect(words, 1, "hold-response <channel-type>")
        number = self._channel_number(_channel_type(words[0]))
        trace.event("fault armed: the next response of channel %d is kept back", number)
        self._current().faults.hold_next.add(number)
        return f"the next response of channel {number} is kept back"

    def _release_responses(self, words: list[str]) -> str:
        _expect(words, 0, "release-responses")
        function = self._current()
        function.faults.hold_next.clear()
        sent = function.release_withheld()
        trace.event("fault undone: %d kept-back response(s) sent", sent)
        return f"{sent} kept-back response(s) sent"

    def _delay_channel(self, words: list[str]) -> str:
        _expect(words, 2, "delay-channel <channel-type> <seconds>")
        number = self._channel_number(_channel_type(words[0]))
        try:
            seconds = float(words[1])
        except ValueError:
            raise CommandError(f"{words[1]!r} is not a number of seconds") from None
        if seconds < 0:
            raise CommandError("the delay cannot be negative")
        trace.event("fault armed: responses of channel %d wait %.3f s", number, seconds)
        self._current().faults.delays[number] = seconds
        return f"responses of channel {number} wait {seconds:g} s"

    def _malformed_response(self, words: list[str]) -> str:
        _expect(words, 1, "malformed-response <kind>")
        function = self._current()
        data_channels = [number for number in function.device.channels if number != 0]
        channel = data_channels[0] if data_channels else 0
        if words[0] == "wrong-size":
            raw = HEADER.pack(channel, RESPONSE_BIT, 2)  # says 2 payload bytes, carries none
        elif words[0] == "unlisted-channel":
            unlisted = next(n for n in range(1, 256) if n not in function.device.channels)
            raw = HEADER.pack(unlisted, RESPONSE_BIT, 0)
        elif words[0] == "unsolicited":
            raw = HEADER.pack(0, RESPONSE_BIT, 0)
        else:
            raise CommandError("the kind is wrong-size, unlisted-channel or unsolicited")
        if not function.send_raw(raw):
            raise CommandError("the Host has not configured the function: nothing was sent")
        trace.event("fault: malformed response (%s) sent to the Host: %s", words[0],
                    trace.hex_bytes(raw))  # fmt: skip
        return f"a {words[0]} response was sent to the Host"

    def _send_request(self, words: list[str]) -> str:
        message = _hex_bytes(words)
        if not message:
            raise CommandError("usage: send-request <hex bytes>")
        function = self._current()
        sent = function.send_raw(message)
        trace.event(
            "fault: request sent to the Host on its own%s: %s",
            "" if sent else " (dropped: not configured)", trace.hex_bytes(message),
        )  # fmt: skip
        if not sent:
            raise CommandError("the Host has not configured the function: nothing was sent")
        return f"sent {len(message)} byte(s) to the Host"

    def _fail_config_write(self, words: list[str]) -> str:
        _expect(words, 2, "fail-config-write <channel-type> <n>")
        channel_type, write_number = _channel_type(words[0]), _number(words[1])
        if write_number < 1:
            raise CommandError("n counts from 1")
        position, channel = self._channel(channel_type)
        slot = reg.channel_slot(position)
        trace.event(
            "fault armed: write %d into the CONFIGURATION_DATA of %s fails",
            write_number, channel.label,
        )  # fmt: skip
        self._current().faults.configuration_write_failure = _ConfigurationWriteFailure(
            first=slot + reg.ERRATA1_HEADER.configuration_data,
            end=slot + reg.CHANNEL_SLOT_SIZE,
            write_number=write_number,
        )
        return f"write {write_number} into the CONFIGURATION_DATA of {channel.label} will fail"

    def _clear_faults(self, words: list[str]) -> str:
        _expect(words, 0, "clear-faults")
        trace.event(
            "faults cleared: wrong-size, fail-config-write, hold-response, delay-channel, "
            "an unfired disconnect and the specific-control preloads are gone"
        )
        current = self._current()
        current.faults.wrong_size_extra = 0
        current.faults.configuration_write_failure = None
        current.faults.hold_next.clear()
        current.faults.delays.clear()
        disconnect_taken_back = current.faults.cancel_unfired_disconnect()
        current.release_withheld()
        restored = [
            channel.label
            for channel in current.device.channels.values()
            if channel.restore_specific_control()
        ]
        text = "no wrong-size and no fail-config-write is armed"
        if disconnect_taken_back:
            text += "; the disconnect that had not happened yet is taken back"
        if restored:
            text += f"; CHANNEL_SPECIFIC_CONTROL back to its reset value on {', '.join(restored)}"
        return text

    def _specific_control(self, words: list[str]) -> str:
        _expect(words, 2, "specific-control <channel-type> <value>")
        _, channel = self._channel(_channel_type(words[0]))
        value = _number(words[1])
        trace.event(
            "fault: CHANNEL_SPECIFIC_CONTROL of %s preloaded with %#04x", channel.label, value
        )
        channel.preload_specific_control(value)
        return f"CHANNEL_SPECIFIC_CONTROL of {channel.label} holds {value:#04x}"

    def _i2c_fault(self, words: list[str]) -> str:
        if not words:
            raise CommandError(f"usage: i2c-fault <fault> [value]; faults: {I2C_FAULT_HELP}")
        _, channel = self._channel(reg.TYPE_I2C_CONTROLLER)
        fault, arguments = words[0], words[1:]
        if fault == "scl-low":
            channel.faults.scl_held_low = True
            text = "SCL is held low"
        elif fault == "sda-low":
            channel.faults.sda_stuck = SDA_STUCK_TARGET
            text = "SDA is held low by a target; nine clock pulses (bus recovery) free it"
        elif fault == "sda-stuck":
            channel.faults.sda_stuck = SDA_STUCK_PERMANENT
            text = "SDA is stuck low; a bus recovery fails"
        elif fault == "bus-busy":
            channel.faults.bus_busy = True
            text = "another controller owns the bus"
        elif fault == "nack":
            times = channel.faults.nack_requests = _times(arguments)
            text = f"no target acknowledges the next {_describe(times)} request(s)"
        elif fault == "arbitration":
            times = channel.faults.lost_arbitrations = _times(arguments)
            text = f"arbitration is lost {_describe(times)} time(s)"
        elif fault == "alert":
            _expect(arguments, 1, "i2c-fault alert <address>")
            channel.raise_alert(_number(arguments[0]))
            text = f"the device at {arguments[0]} pulls SMBALERT# low"
        else:
            raise CommandError(f"unknown I2C fault {fault!r}; faults: {I2C_FAULT_HELP}")
        trace.event("fault armed: I2C: %s", text)
        return text

    def _i2c_release(self, words: list[str]) -> str:
        _expect(words, 0, "i2c-release")
        _, channel = self._channel(reg.TYPE_I2C_CONTROLLER)
        channel.release_faults()
        channel.restore_targets()
        trace.event("fault released: every I2C fault; the I2C targets restored")
        return "every I2C fault is released and the targets are back as listed"

    def _i2c_target(self, words: list[str]) -> str:
        if not words:
            raise CommandError(f"usage: i2c-target <action> ...; actions: {I2C_TARGET_HELP}")
        _, channel = self._channel(reg.TYPE_I2C_CONTROLLER)
        action, arguments = words[0], words[1:]
        if action == "add":
            if not arguments:
                raise CommandError("usage: i2c-target add <address> [hex bytes]")
            data = _hex_bytes(arguments[1:])
            channel.add_target(_number(arguments[0]), data)
            text = f"a target answers at {arguments[0]} and holds {len(data)} byte(s) from 0"
        elif action == "remove":
            _expect(arguments, 1, "i2c-target remove <address>")
            channel.remove_target(_number(arguments[0]))
            text = f"the target at {arguments[0]} is taken away"
        elif action == "memory":
            if len(arguments) < 3:
                raise CommandError("usage: i2c-target memory <address> <offset> <hex bytes>")
            data = _hex_bytes(arguments[2:])
            channel.target(_number(arguments[0])).preload(_number(arguments[1]), data)
            text = f"{len(data)} byte(s) are in the target at {arguments[0]} from {arguments[1]}"
        elif action == "answer":
            if len(arguments) < 2:
                raise CommandError("usage: i2c-target answer <address> <command code> <hex bytes>")
            data = _hex_bytes(arguments[2:])
            channel.target(_number(arguments[0])).answer(_number(arguments[1]), data)
            text = (
                f"after a write that starts with {arguments[1]}, the target at {arguments[0]} "
                f"returns {len(data)} byte(s)"
            )
        elif action == "nack-byte":
            _expect(arguments, 2, "i2c-target nack-byte <address> <index|off>")
            index = None if arguments[1] == "off" else _number(arguments[1])
            channel.target(_number(arguments[0])).nack_at = index
            text = (
                f"the target at {arguments[0]} acknowledges every byte"
                if index is None
                else f"the target at {arguments[0]} refuses data byte {index}"
            )
        elif action == "pec":
            _expect(arguments, 2, "i2c-target pec <address> <right|wrong>")
            if arguments[1] not in ("right", "wrong"):
                raise CommandError("the PEC byte is 'right' or 'wrong'")
            channel.target(_number(arguments[0])).wrong_pec = arguments[1] == "wrong"
            text = f"the target at {arguments[0]} sends a {arguments[1]} PEC byte after a block"
        elif action == "restore":
            _expect(arguments, 0, "i2c-target restore")
            channel.restore_targets()
            text = "the targets are back as the device file lists them"
        elif action == "list":
            _expect(arguments, 0, "i2c-target list")
            return ", ".join(
                f"{address:#04x} {target.device.name or target.device.type}"
                for address, target in sorted(channel.targets.items())
            )
        else:
            raise CommandError(f"unknown action {action!r}; actions: {I2C_TARGET_HELP}")
        trace.event("lab: I2C target: %s", text)
        return text

    def _i2c_log(self, words: list[str]) -> str:
        if len(words) > 1:
            raise CommandError("usage: i2c-log [count]")
        count = _number(words[0]) if words else 10
        if count < 1:
            raise CommandError("the count must be at least 1")
        _, channel = self._channel(reg.TYPE_I2C_CONTROLLER)
        lines = [
            f"{t.address:#04x} W[{t.write.hex(' ')}] R[{t.read.hex(' ')}] "
            f"{t.scl_khz}kHz {t.outcome}"
            for t in list(channel.bus_log)[-count:]
        ]
        return " | ".join(lines) if lines else "the bus log is empty"

    def _i2c_log_clear(self, words: list[str]) -> str:
        _expect(words, 0, "i2c-log-clear")
        _, channel = self._channel(reg.TYPE_I2C_CONTROLLER)
        channel.bus_log.clear()
        return "the bus log is empty"

    def _check_channel_types(self, words: list[str]) -> str:
        _expect(words, 0, "check-channel-types")
        listed = {c.type_code for c in self._current().device.channels.values()}
        missing = [name for name, code in CHANNEL_TYPES.items() if code not in listed]
        if missing:
            raise CommandError(f"the device file lists no channel of type: {', '.join(missing)}")
        return "the hub lists an MMIO, a GPIO, a serial and an I2C controller channel"


# =============================================================================================
# 3. The TCP server
# =============================================================================================


class _ControlHandler(socketserver.StreamRequestHandler):
    """One connection: a command line in, a reply line out, until the peer closes."""

    server: ControlServer

    def handle(self) -> None:
        for raw in self.rfile:
            line = raw.decode(errors="replace").strip()
            if line == "quit":
                return
            if line:
                self.wfile.write(self.server.commands.execute(line).encode() + b"\n")
                self.wfile.flush()


class ControlServer(socketserver.ThreadingTCPServer):
    """Serves ``FaultCommands`` on a TCP port.  ``start`` runs it on a background thread.

    It listens on the loopback address unless told otherwise: whoever can reach the port can
    break the Device.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        commands: FaultCommands,
        address: tuple[str, int] = ("127.0.0.1", DEFAULT_CONTROL_PORT),
    ) -> None:
        super().__init__(address, _ControlHandler)
        self.commands = commands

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
        self.shutdown()
        self.server_close()


# =============================================================================================
# 4. The client
# =============================================================================================

Line = Callable[[str], str]  # sends one command line, returns the reply line


class ControlError(Exception):
    """The simulator answered a command with ``error``."""


class SocketLine:
    """Sends command lines to a control server (``simulator.serve --control``)."""

    def __init__(self, host: str, port: int = DEFAULT_CONTROL_PORT, timeout_s: float = 5.0) -> None:
        self.address = (host, port)
        self.timeout_s = timeout_s

    @classmethod
    def parse(cls, text: str) -> SocketLine:
        """``host:port``, or ``host`` for the default port."""
        host, _, port = text.rpartition(":")
        if not host:
            return cls(text)
        return cls(host, int(port))

    def __call__(self, line: str) -> str:
        with socket.create_connection(self.address, timeout=self.timeout_s) as connection:
            connection.sendall(line.encode() + b"\n")
            with connection.makefile("rb") as reply:
                return reply.readline().decode().strip()


class DirectLine:
    """Sends command lines to a ``FaultCommands`` in the same process (``--simulator``)."""

    def __init__(self, commands: FaultCommands) -> None:
        self._commands = commands

    def __call__(self, line: str) -> str:
        return self._commands.execute(line)


class ControlClient:
    """``DeviceSimulator`` (``utils/usb/usb.py``): each method sends one command line."""

    def __init__(self, line: Line) -> None:
        self._line = line

    def command(self, line: str) -> str:
        """Send a command line, return what follows ``ok``; raise ``ControlError`` on ``error``."""
        reply = self._line(line)
        if not reply.startswith("ok"):
            raise ControlError(f"{line!r}: {reply}")
        return reply[2:].strip()

    def answer_with_wrong_size(self, extra_bytes: int) -> None:
        self.command(f"wrong-size {extra_bytes}")

    def stall_bulk_in(self, again: int = 0) -> None:
        self.command(f"stall-bulk-in {again}" if again else "stall-bulk-in")

    def disconnect(self, stay: bool = False) -> None:
        self.command("disconnect stay" if stay else "disconnect")

    def connect(self) -> None:
        self.command("connect")

    def offer_every_channel_type(self) -> None:
        self.command("check-channel-types")

    def report_obmf_version(self, version: int) -> None:
        self.command(f"report-version {version:#06x}")

    def send_request_to_host(self, request: bytes) -> None:
        self.command(f"send-request {request.hex(' ')}")

    def fail_configuration_data_write(self, channel_type: int, write_number: int) -> None:
        self.command(f"fail-config-write {channel_type:#x} {write_number}")

    def clear_faults(self) -> None:
        self.command("clear-faults")

    def set_channel_specific_control(self, channel_type: int, value: int) -> None:
        self.command(f"specific-control {channel_type:#x} {value:#x}")

    def hold_response(self, channel_type: int) -> None:
        self.command(f"hold-response {channel_type:#x}")

    def release_responses(self) -> None:
        self.command("release-responses")

    def delay_channel(self, channel_type: int, seconds: float) -> None:
        self.command(f"delay-channel {channel_type:#x} {seconds}")

    def send_malformed_response(self, kind: str) -> None:
        self.command(f"malformed-response {kind}")
