# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""SMBus packet error checking (PEC): the CRC-8 that ends a frame when PEC is on.

The hub does not own the PEC.  A write carries the PEC byte the Host appended, a read returns the
PEC byte the target sent, and the Device passes both through unchanged (I2CC-007, I2CC-046).  A
test builds the byte with these helpers, so it can send a right one and a wrong one.  The
simulated targets use the same helper to compute the PEC byte they send after a block.
"""

from __future__ import annotations

PEC_POLYNOMIAL = 0x07  # x^8 + x^2 + x + 1, start value 0


def pec(frame: bytes) -> int:
    """The CRC-8 of ``frame``."""
    crc = 0
    for byte in frame:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ PEC_POLYNOMIAL) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def pec_of_write(address: int, write: bytes) -> int:
    """The PEC of a write frame: the address byte with W, then the bytes written."""
    return pec(bytes([address << 1]) + write)


def pec_of_read(address: int, write: bytes, read: bytes) -> int:
    """The PEC of a read that follows a write (a block read, a process call).

    The frame is the address with W, the bytes written, the address with R, then the bytes read.
    """
    return pec(bytes([address << 1]) + write + bytes([address << 1 | 1]) + read)
