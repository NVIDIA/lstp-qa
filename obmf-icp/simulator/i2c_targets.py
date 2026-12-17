# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The targets on the simulated I2C bus: one object per ``devices:`` entry of the YAML, and the
targets a lab adds while a test runs.

Every target is a memory with an address pointer.  The first ``address_bytes`` of a write set the
pointer, the bytes after them are stored from there on, and a read continues from the pointer.

    eeprom / fru   every byte is writable; after a write the target does not answer its address
                   for ``write_cycle_ms`` (acknowledge polling)
    register       only ``rw_register`` is writable, ``fixed_register`` always reads its value,
                   every other register reads 0 and ignores writes

A test can change what a target does (``simulator/i2c.py`` has the calls, the fixture and the
``i2c-target`` command line expose them):

    answers        after a write that starts with command code C, a read returns these bytes
                   instead of the memory (a block: a count byte then data); a read that goes
                   past them returns 0xFF, as an undriven bus does
    wrong_pec      a block read that asks for a PEC byte gets the right one from the target
                   (``utils.smbus``), or its complement when this is set
    nack_at        the target does not acknowledge the data byte at this index of a write (0 is
                   the first byte after the address); the bytes before it are stored
"""

from __future__ import annotations

import time
from collections.abc import Callable

from utils.device_i2c import MAX_REGISTER_OFFSET, I2cDevice
from utils.smbus import pec_of_read

UNDRIVEN = 0xFF  # what a master reads when no target drives SDA


class DataNack(Exception):
    """The target did not acknowledge a data byte.  ``sent`` is what the controller put on the bus,
    up to and including the byte that was refused."""

    def __init__(self, sent: bytes) -> None:
        super().__init__(f"data byte {len(sent) - 1} not acknowledged")
        self.sent = sent


class Target:
    def __init__(self, device: I2cDevice, clock: Callable[[], float] = time.monotonic) -> None:
        self.device = device
        self._clock = clock
        self._busy_until = 0.0
        size = device.size if device.is_eeprom else MAX_REGISTER_OFFSET + 1
        self.memory = bytearray(size)
        if device.fixed_register:
            fixed = device.fixed_register
            self.memory[fixed.offset : fixed.offset + len(fixed.value)] = fixed.value
        self.pointer = 0
        self.answers: dict[int, bytes] = {}  # command code -> bytes a read returns
        self.nack_at: int | None = None  # index of the write byte that is not acknowledged
        self.wrong_pec = False  # send a bad PEC byte after a block
        self._answer: bytes | None = None  # the answer that the current read phase plays
        self._played = 0

    def answers_address(self) -> bool:
        """False while the target is busy with a write cycle: it does not acknowledge."""
        return self._clock() >= self._busy_until

    # ---- what a test sets up
    def preload(self, offset: int, data: bytes) -> None:
        """Put ``data`` into the memory from ``offset``, as if the device held it already."""
        if offset < 0 or offset + len(data) > len(self.memory):
            raise ValueError(
                f"{len(data)} byte(s) at {offset:#04x} do not fit the {len(self.memory)} bytes "
                f"of the target at {self.device.address:#04x}"
            )
        self.memory[offset : offset + len(data)] = data

    def answer(self, command_code: int, data: bytes) -> None:
        """After a write that starts with ``command_code``, a read returns ``data``."""
        if not 0 <= command_code <= 0xFF:
            raise ValueError("a command code is one byte")
        self.answers[command_code] = data

    def block_pec(self, write: bytes, block: bytes) -> int:
        """The PEC byte this target sends after ``block``, the answer to ``write``."""
        pec = pec_of_read(self.device.address, write, block)
        return pec ^ 0xFF if self.wrong_pec else pec

    # ---- the transfer
    def transfer(self, write: bytes, read_length: int) -> bytes:
        """The write phase (if any), then the read phase; returns the bytes read."""
        self.write_phase(write)
        return self.read_phase(read_length)

    def write_phase(self, write: bytes) -> None:
        """What the target does with a write.  Raises ``DataNack`` at the byte it refuses."""
        self._answer, self._played = None, 0
        if not write:
            return
        refused = self.nack_at is not None and self.nack_at < len(write)
        accepted = write[: self.nack_at] if refused else write
        if accepted:
            self._write(accepted)
        if refused:
            raise DataNack(write[: self.nack_at + 1])
        self._answer = self.answers.get(write[0])

    def read_phase(self, length: int) -> bytes:
        """``length`` bytes: the answer a write selected, else the memory from the pointer."""
        if self._answer is None:
            return self._read(length)
        start = self._played
        self._played += length
        chunk = self._answer[start : start + length]
        return chunk + bytes([UNDRIVEN]) * (length - len(chunk))

    def _write(self, write: bytes) -> None:
        width = self.device.address_bytes
        self.pointer = int.from_bytes(write[:width], "big") % len(self.memory)
        data = write[width:]
        for byte in data:
            self._store(byte)
            self.pointer = (self.pointer + 1) % len(self.memory)
        if data and self.device.is_eeprom:
            self._busy_until = self._clock() + self.device.write_cycle_ms / 1000

    def _store(self, byte: int) -> None:
        if self.device.is_eeprom or self.pointer == self.device.rw_register:
            self.memory[self.pointer] = byte

    def _read(self, length: int) -> bytes:
        data = bytearray()
        for _ in range(length):
            data.append(self.memory[self.pointer])
            self.pointer = (self.pointer + 1) % len(self.memory)
        return bytes(data)
