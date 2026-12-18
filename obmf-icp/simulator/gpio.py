# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""GPIO channel, OBMF-ICP 1.0.0 §5.4 (Tables 76 and 77, status 0x40-0x43) with Errata 1.

Requests:  command byte, then one 16-bit word per pin: GPIO_INDEX in bits 11:0, level or
           interrupt mode in bits 15:12.
Commands:  0 Get Values, 1 Set Values, 2 Get Interrupt Config, 3 Set Interrupt Config.
Notify:    4 Interrupt Notify (device to host, the host acknowledges it) lists the pins that fired.
           5 Interrupt Notify Datagram is the same without an acknowledgement.  The channel sends
           command 5 instead of command 4 when ``datagram_notify`` is set in the device yaml.

Board wires (``loopback`` in the device yaml): the pad of an output is connected to the pad of
an input.  The input follows the output, and raises the interrupts that follow from its mode.  An
output that does not drive its pad (Hi-Z, a Disabled pin, or the undriven half of an open-drain or
open-source output) leaves the input to its bias: pull-up reads 1, anything else reads 0.

The hub has a fixed pad count.  Pads that the I2C controller or the UART use while enabled are
not GPIOs for that time: a request naming one gets GPIO_INDEX_NOT_SUPPORTED.

Errata 1 issue 2: a pin can be Disabled, and any operation on it gets 0x42.  The default
level can be Hi-Z.  If only some words of a request can be executed, the channel executes
those and answers 0x43.  The Errata does not say what the 0x43 response carries; the
simulator answers the command byte followed by the words that were executed.  A request in which
no word can be executed gets the status of the first word that failed, and a malformed word
(``Status.INVALID``) refuses the whole request.
"""

from __future__ import annotations

import struct
from typing import NamedTuple
from dataclasses import dataclass

from utils.stimulus import PadLevel

from . import registers as reg
from . import trace
from .channel import Channel, Rejection
from .messages import HEADER, Message, Status

# Table 77 (Errata 1): index, name, direction, default, drive, persist, bias, a reserved byte
# at 0x27 that keeps the 2-byte fields even, then strength, drive strength, slew, debounce, and
# two reserved bytes.
ENTRY = struct.Struct("<H32sBBBBBBHHHH2s")
assert ENTRY.size == 50


class GpioEntry(NamedTuple):
    """One entry of the configuration table (Table 77, Errata 1 issue 2)."""

    index: int
    name: bytes
    direction: int
    level: int
    drive: int
    persist: int
    bias: int
    reserved: bytes  # every reserved byte of the entry, which must read and be written 0


OUTPUT, INPUT, DISABLED = 0, 1, 2  # GPIO_DIRECTION
PUSH_PULL, OPEN_DRAIN, OPEN_SOURCE = 0, 1, 2  # GPIO_OUTPUT_DRIVE_CONFIG
BIAS_PULL_UP = 1  # GPIO_BIAS_PULL_CONFIG
HIGH_Z = 2  # GPIO_DEFAULT_OUTPUT: 0 low, 1 high, 2 Hi-Z (Pin.level holds the same values)
GET_VALUES, SET_VALUES, GET_INTERRUPT_CONFIG, SET_INTERRUPT_CONFIG = range(4)
INTERRUPT_NOTIFY, INTERRUPT_NOTIFY_DATAGRAM = 4, 5
INTERRUPT_DISABLED, LEVEL_LOW, LEVEL_HIGH, RISING, FALLING, BOTH = range(6)

# status codes, Table 17
INDEX_NOT_SUPPORTED = 0x40
INTERRUPT_NOT_SUPPORTED = 0x41
INVALID_OPERATION = 0x42
SOME_FAILED = 0x43  # Errata 1 issue 2

# CHANNEL_SPECIFIC_STATUS / _CONTROL
STATUS_INDEX_ERROR = 1 << 0  # sticky: a configuration named a pin that does not exist
STATUS_INTERRUPT_PENDING = 1 << 1  # an interrupt fired and the host has not read the pin yet
STATUS_OUTPUT_PERSIST_ACTIVE = 1 << 2  # a persistent output holds a level set by Set Values
CONTROL_CLEAR_STATUS = 1 << 0

COMMAND_NAMES = {
    GET_VALUES: "Get Values", SET_VALUES: "Set Values",
    GET_INTERRUPT_CONFIG: "Get Interrupt Config", SET_INTERRUPT_CONFIG: "Set Interrupt Config",
    INTERRUPT_NOTIFY: "Interrupt Notify", INTERRUPT_NOTIFY_DATAGRAM: "Interrupt Notify Datagram",
}  # fmt: skip
INTERRUPT_MODE_NAMES = ("disabled", "level low", "level high", "rising", "falling", "both edges")


@dataclass
class Pin:
    index: int
    name: str
    direction: int
    level: int  # what Get Values returns (input) or the output drives
    persist: bool = False  # GPIO_OUTPUT_PERSIST_STATE: Set Values survives a reset
    drive: int = PUSH_PULL  # GPIO_OUTPUT_DRIVE_CONFIG
    bias: int = 0  # GPIO_BIAS_PULL_CONFIG


class GpioChannel(Channel):
    type_code = reg.TYPE_GPIO
    sends_notifications = True  # its requests of its own are the ones is_notification accepts
    CONTROL_VALUE_BITS = 0  # CLEAR_STATUS is a command: it reads back 0
    CLEAR_STATUS_BIT = CONTROL_CLEAR_STATUS
    STATUS_NAMES = {
        INDEX_NOT_SUPPORTED: "INDEX_NOT_SUPPORTED",
        INTERRUPT_NOT_SUPPORTED: "INTERRUPT_NOT_SUPPORTED",
        INVALID_OPERATION: "INVALID_OPERATION",
        SOME_FAILED: "SOME_FAILED",
    }

    def __init__(
        self,
        number: int,
        name: str,
        pin_count: int,
        outputs: tuple[int, ...],
        index_limit: int = 0,
        datagram_notify: bool = False,
        wires: dict[int, int] | None = None,
        no_interrupts: tuple[int, ...] = (),
        pin_names: dict[int, str] | None = None,
    ) -> None:
        names = pin_names or {}
        entries = [
            ENTRY.pack(
                index, names.get(index, f"GPIO{index}").encode(),
                OUTPUT if index in outputs else INPUT,
                0, 0, 0, 0, 0, 0, 0, 0, 0, bytes(2),
            )
            for index in range(pin_count)
        ]  # fmt: skip
        # GPIO_INDEX values the Device accepts in a configuration.  A limit above the pin count
        # leaves valid indexes that no entry uses, which a test needs to move an entry to.
        self.index_limit = max(index_limit, pin_count)
        self.datagram_notify = datagram_notify
        self.interrupt_message_limit = 0  # wMaxRdInterruptSize: 0 when there is no Interrupt IN
        # Levels that Set Values gave to persistent outputs.  Kept through a channel reset and a
        # device reset (Errata 1 issue 2); the default level is driven only where there is none.
        self._kept: dict[int, int] = {}
        self.shared_with: list[Channel] = []  # channels that can take pads away; set by the Device
        self.external: dict[int, int] = {}  # what the outside world drives on each input
        self.wires = wires or {}  # output pin -> the input pin its pad is wired to
        self.no_interrupts = frozenset(no_interrupts)  # inputs that cannot raise interrupts
        # What each pad showed, oldest first, a level that repeats counted once.  Kept through a
        # reset, so that a test can see whether a pad moved while the Device reset.
        self.pad_history: dict[int, list[PadLevel]] = {}
        self._interrupt_mode: dict[int, int] = {}
        self._pending: set[int] = set()
        super().__init__(number, name, struct.pack("<H", pin_count) + b"".join(entries))

    # ---- configuration (Tables 76, 77)
    def config_byte_writable(self, index: int) -> bool:
        return index >= 2  # GPIO_COUNT

    def _entries(self, config: bytes) -> list[GpioEntry]:
        count = struct.unpack_from("<H", config)[0]
        entries = []
        for n in range(count):
            fields = ENTRY.unpack_from(config, 2 + n * ENTRY.size)
            index, name, direction, level, drive, persist, bias = fields[:7]
            reserved = bytes([fields[7]]) + fields[-1]  # byte at 0x27 and two at the end
            entries.append(GpioEntry(index, name, direction, level, drive, persist, bias, reserved))
        return entries

    def validate(self, config: bytes) -> Rejection | None:
        seen: set[int] = set()
        for n, entry in enumerate(self._entries(config)):
            if entry.index >= self.index_limit or entry.index in seen:
                return Rejection(f"entry {n}: GPIO_INDEX {entry.index}", STATUS_INDEX_ERROR)
            seen.add(entry.index)
            if (
                entry.direction > DISABLED
                or entry.level > HIGH_Z
                or entry.drive > 2
                or entry.persist > 1
                or entry.bias > 2
            ):
                return Rejection(f"entry {n}: a field is out of range")
            if any(entry.reserved):
                return Rejection(f"entry {n}: reserved bytes are not zero")
        return None

    def on_applied(self) -> None:
        self.pins: dict[int, Pin] = {}
        for entry in self._entries(self.applied):
            index, level = entry.index, entry.level
            persistent = entry.direction == OUTPUT and entry.persist == 1
            if entry.direction == INPUT:
                level = self.external.get(index, level & 1)  # an input is never Hi-Z
            elif persistent and index in self._kept:
                level = self._kept[index]
            self.pins[index] = Pin(
                index, entry.name.rstrip(b"\0").decode(), entry.direction, level, persistent,
                entry.drive, entry.bias,
            )  # fmt: skip
        # A pin that is no longer a persistent output has nothing to keep.
        self._kept = {
            index: level
            for index, level in self._kept.items()
            if index in self.pins and self.pins[index].persist
        }
        self._interrupt_mode = {i: m for i, m in self._interrupt_mode.items() if i in self.pins}
        self._pending &= set(self.pins)
        self._settle()

    def reset(self) -> None:
        self._interrupt_mode = {}
        self._pending = set()
        super().reset()

    def live_status(self) -> int:
        status = STATUS_INTERRUPT_PENDING if self._pending else 0
        if self._kept:
            status |= STATUS_OUTPUT_PERSIST_ACTIVE
        return status

    def needs_answer(self, payload: bytes) -> bool:
        return not payload or payload[0] != INTERRUPT_NOTIFY_DATAGRAM

    def is_notification(self, payload: bytes) -> bool:
        return bool(payload) and payload[0] in (INTERRUPT_NOTIFY, INTERRUPT_NOTIFY_DATAGRAM)

    # ---- pads shared with other channels
    def owner_of(self, index: int) -> Channel | None:
        """The ready channel that has this pad right now, if any."""
        return next((c for c in self.shared_with if c.ready and index in c.uses_gpio), None)

    # ---- the trace
    def describe_request(self, payload: bytes) -> str:
        carries_data = bool(payload) and payload[0] in (SET_VALUES, SET_INTERRUPT_CONFIG)
        return self._describe(payload, levels=carries_data)

    def describe_response(self, payload: bytes) -> str:
        return self._describe(payload, levels=True)

    @staticmethod
    def _describe(payload: bytes, levels: bool) -> str:
        """``Get Values GPIO 3, GPIO 5`` or ``Set Values GPIO 3=1`` (``levels``: show the data)."""
        if not payload:
            return "empty request"
        command, words = payload[0], payload[1:]
        name = COMMAND_NAMES.get(command, f"command {command}")
        if len(words) % 2:
            return f"{name}, malformed: {trace.hex_bytes(words)}"
        pins = []
        for (word,) in struct.iter_unpack("<H", words):
            index, data = word & 0x0FFF, word >> 12
            if not levels or command in (INTERRUPT_NOTIFY, INTERRUPT_NOTIFY_DATAGRAM):
                pins.append(f"GPIO{index}")
            elif command in (GET_INTERRUPT_CONFIG, SET_INTERRUPT_CONFIG):
                mode = INTERRUPT_MODE_NAMES[data] if data < len(INTERRUPT_MODE_NAMES) else data
                pins.append(f"GPIO{index}={mode}")
            else:
                pins.append(f"GPIO{index}={data}")
        return f"{name} {', '.join(pins)}" if pins else name

    # ---- requests
    def handle(self, payload: bytes) -> tuple[int, bytes]:
        if not payload:
            return Status.INVALID, b""
        command, entries = payload[0], payload[1:]
        if command > SET_INTERRUPT_CONFIG or len(entries) % 2:
            return Status.INVALID, b""
        words = [word for (word,) in struct.iter_unpack("<H", entries)]
        refusals = [self._refusal(command, word & 0x0FFF, word >> 12) for word in words]
        if Status.INVALID in refusals:  # a malformed word: nothing is executed
            return Status.INVALID, b""
        failed = [refusal for refusal in refusals if refusal is not None]
        if failed and len(failed) == len(words):
            return failed[0], b""
        executed = [word for word, refusal in zip(words, refusals) if refusal is None]
        for word in executed:
            self._apply_word(command, word & 0x0FFF, word >> 12)
        status = SOME_FAILED if failed else Status.SUCCESS
        if command == SET_VALUES:
            self._settle()
        if command in (SET_VALUES, SET_INTERRUPT_CONFIG):
            return status, bytes([command])
        answers = b"".join(self._read_word(command, word) for word in executed)
        return status, bytes([command]) + answers

    def _refusal(self, command: int, index: int, data: int) -> int | None:
        """Status that refuses this word, or ``None`` if it is fine."""
        pin = self.pins.get(index)
        if pin is None or self.owner_of(index) is not None:
            return INDEX_NOT_SUPPORTED
        if pin.direction == DISABLED:  # Errata 1 issue 2: any operation on a disabled pin
            return INVALID_OPERATION
        if command == GET_VALUES:
            if data:
                return Status.INVALID
            return INVALID_OPERATION if pin.direction == OUTPUT else None
        if command == SET_VALUES:
            if data > 1:
                return Status.INVALID
            return INVALID_OPERATION if pin.direction == INPUT else None
        if pin.direction == OUTPUT or index in self.no_interrupts:  # only some inputs can
            return INTERRUPT_NOT_SUPPORTED
        if command == GET_INTERRUPT_CONFIG and data:
            return Status.INVALID
        if command == SET_INTERRUPT_CONFIG and data > BOTH:
            return Status.INVALID
        return None

    def _apply_word(self, command: int, index: int, data: int) -> None:
        if command == SET_VALUES:
            pin = self.pins[index]
            pin.level = data
            if pin.persist:
                self._kept[index] = data
        elif command == SET_INTERRUPT_CONFIG:
            self._interrupt_mode[index] = data
            self._pending.discard(index)
        elif command == GET_VALUES:
            self._pending.discard(index)  # reading the pin services its interrupt

    def _read_word(self, command: int, word: int) -> bytes:
        index = word & 0x0FFF
        value = (
            self.pins[index].level
            if command == GET_VALUES
            else self._interrupt_mode.get(index, INTERRUPT_DISABLED)
        )
        return struct.pack("<H", index | value << 12)

    # ---- the pads
    def pad_level(self, index: int) -> PadLevel:
        """What the pad of pin ``index`` shows right now, as a logic analyser would see it."""
        pin = self.pins[index]
        if pin.direction == INPUT:
            return PadLevel(pin.level)  # whatever the outside world drives
        if pin.direction == DISABLED or pin.level == HIGH_Z:
            return PadLevel.UNDRIVEN
        low_drives = pin.drive in (PUSH_PULL, OPEN_DRAIN)  # open source cannot pull down
        high_drives = pin.drive in (PUSH_PULL, OPEN_SOURCE)  # open drain cannot pull up
        if pin.level == 0:
            return PadLevel.LOW if low_drives else PadLevel.UNDRIVEN
        return PadLevel.HIGH if high_drives else PadLevel.UNDRIVEN

    def _note_pads(self) -> None:
        """Add every pad that moved to its history."""
        for index in self.pins:
            level = self.pad_level(index)
            history = self.pad_history.setdefault(index, [])
            if not history or history[-1] != level:
                history.append(level)

    def _bias_level(self, pin: Pin) -> int:
        """The level an input reads when nothing drives its pad."""
        return 1 if pin.bias == BIAS_PULL_UP else 0

    def _settle(self) -> None:
        """Carry every output pad over its wire to the input it is wired to.

        Inputs that go through an edge their interrupt mode asks for share one notification.
        """
        fired = []
        for source, target in self.wires.items():
            destination = self.pins.get(target)
            if destination is None or destination.direction != INPUT:
                continue
            driver = self.pins.get(source)
            drives = driver is not None and driver.direction == OUTPUT  # an input has no say
            pad = self.pad_level(source) if drives else PadLevel.UNDRIVEN
            level = self._bias_level(destination) if pad == PadLevel.UNDRIVEN else pad.value
            if self._drive(target, level):
                fired.append(target)
        self._note_pads()
        self._notify(fired)

    def _notify(self, fired: list[int]) -> None:
        """Interrupt Notify for the pins that fired, in one message."""
        if not fired or not self.ready:
            return
        self._pending.update(fired)
        command = INTERRUPT_NOTIFY_DATAGRAM if self.datagram_notify else INTERRUPT_NOTIFY
        for pins in self._notified_in_messages(fired):
            words = b"".join(struct.pack("<H", index) for index in pins)
            self.post(Message(self.number, 0, False, bytes([command]) + words))

    def _notified_in_messages(self, fired: list[int]) -> list[list[int]]:
        """One message fits one Interrupt IN transfer: header, command and two bytes a pin."""
        if not self.interrupt_message_limit:
            return [fired]
        pins_per_message = (self.interrupt_message_limit - HEADER.size - 1) // 2
        return [fired[start : start + pins_per_message]
                for start in range(0, len(fired), pins_per_message)]  # fmt: skip

    # ---- the outside world, for the tests (``simulator.bench.SimulatedPinDriver``)
    def pin_level(self, index: int) -> int:
        return self.pins[index].level

    def drive_pins(self, levels: list[tuple[int, int]]) -> None:
        """Drive several inputs at once.  The interrupts they raise share one notification."""
        fired = [index for index, level in levels if self._drive(index, level)]
        trace.event(
            "lab: %s driven to %s; interrupt raised by %s",
            ", ".join(f"GPIO{i}" for i, _ in levels), ", ".join(str(v) for _, v in levels),
            ", ".join(f"GPIO{i}" for i in fired) or "no pin",
        )  # fmt: skip
        self._note_pads()
        self._notify(fired)

    def release_pins(self, pins: list[int]) -> None:
        """Stop driving inputs: each one reads its bias level."""
        fired = []
        for index in pins:
            if self._drive(index, self._bias_level(self.pins[index])):
                fired.append(index)
            self.external.pop(index, None)  # nothing drives it now
        trace.event("lab: %s released", ", ".join(f"GPIO{i}" for i in pins))
        self._note_pads()
        self._notify(fired)

    def _drive(self, index: int, level: int) -> bool:
        """Set the level of input ``index``.  True if that raises an interrupt."""
        pin = self.pins[index]
        if pin.direction != INPUT:
            raise ValueError(f"GPIO {index} is not an input")
        old, pin.level = pin.level, level
        self.external[index] = level
        mode = self._interrupt_mode.get(index, INTERRUPT_DISABLED)
        if self.owner_of(index) is not None or old == level:
            return False
        return (
            mode == BOTH
            or (mode in (RISING, LEVEL_HIGH) and level == 1)
            or (mode in (FALLING, LEVEL_LOW) and level == 0)
        )
