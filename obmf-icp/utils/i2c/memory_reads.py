# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading the memory target through ``i2ctransfer``, for the driver cases that look at data.

``read_from_pointer_0`` reads in pieces that fit one response and stops at the first read that
fails or returns nothing, so a Device that stops answering gives a short result (which the
case's check reports) and not an endless loop.
"""

from __future__ import annotations

from utils.obmf.i2c_memory import MEMORY_ADDRESS

from .tools import i2ctransfer, read_message, write_message

READ_CHUNK = 64  # bytes per i2ctransfer read, so that one response carries them
MAX_ONE_BYTE_POINTER = 256  # the memory pointer is one byte: offsets 0 to 255


def read_from_pointer_0(adapter: int, length: int, address: int = MEMORY_ADDRESS) -> bytes:
    """Up to ``length`` bytes of the memory target (0x50 unless ``address``), from pointer 0.

    Each piece is a write of the pointer and a read, in one ``i2ctransfer``.  The result is
    shorter than ``length`` when a read fails or returns no data.  ``length`` is at most 256,
    since the pointer is one byte.
    """
    if not 0 <= length <= MAX_ONE_BYTE_POINTER:
        raise ValueError(f"cannot read {length} byte(s): the memory pointer is one byte")
    held = b""
    while len(held) < length:
        chunk = min(READ_CHUNK, length - len(held))
        offset = len(held).to_bytes(1, "big")
        result = i2ctransfer(adapter, write_message(address, offset), read_message(address, chunk))
        if not result.succeeded or not result.data:
            break
        held += result.data
    return held
