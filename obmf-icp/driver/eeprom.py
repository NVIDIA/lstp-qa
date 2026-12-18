# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Linux client loops that read known data from the scratch EEPROM."""

from __future__ import annotations

from dataclasses import replace

import pytest
from utils.device_config import DeviceConfig
from utils.i2c.adapter import find_i2c_adapter
from utils.i2c.memory_reads import read_from_pointer_0
from utils.i2c.tools import wait_for_write_cycle
from utils.linux.clients import ClientResult, Clients, scratch_eeprom
from utils.obmf.i2c_memory import pattern_of
from utils.usb.usb import UsbLocation


class EepromClients(Clients):
    """The parallel loops and rate measurements both read ``len(self._pattern)`` bytes."""

    def __init__(self, location: UsbLocation, device: DeviceConfig) -> None:
        super().__init__(location, device)
        self.memory = scratch_eeprom(device)

    def image(self) -> bytes:
        """Read all bytes, including those beyond the cell used in the loop."""
        adapter = find_i2c_adapter(self._location)
        image = read_from_pointer_0(adapter, self.memory.size)
        if len(image) != self.memory.size:
            pytest.fail(f"read {len(image)} of {self.memory.size} EEPROM bytes")
        return image

    def write_nvmem_pattern(self, pattern: bytes) -> None:
        """Release at24 and wait for its last write before the i2ctransfer loop."""
        if len(pattern) > self.memory.size:
            pytest.fail(f"{len(pattern)} bytes do not fit the {self.memory.size}-byte EEPROM")
        written = self.write_memory(0, pattern)
        if not written.succeeded:
            pytest.fail(written.problem)
        wait_for_write_cycle(find_i2c_adapter(self._location), self.memory.address)
        self._pattern = pattern

    def prepare_rate_reads(self, length: int) -> None:
        """Seed just the bytes needed. A sequential read wraps at the end of the EEPROM."""
        if length <= 0:
            pytest.fail(f"the I2C channel advertises no room for read data ({length} bytes)")
        pattern = pattern_of(min(length, self.memory.size))
        self.memory_pattern_written(pattern)
        repeats, rest = divmod(length, len(pattern))
        self._pattern = pattern * repeats + pattern[:rest]

    def read_memory(self, offset: int, length: int) -> ClientResult:
        """A correct length alone is not a successful operation in a rate measurement."""
        result = super().read_memory(offset, length)
        if result.succeeded and result.data != self._pattern[offset : offset + length]:
            return replace(result, succeeded=False, problem="EEPROM read differs from the pattern")
        return result
