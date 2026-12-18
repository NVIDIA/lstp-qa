# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A scripted USB transport, for testing the utilities without a Device or a simulator."""

from __future__ import annotations

import struct
from collections import deque

from utils.usb.descriptors import DescriptorType
from utils.usb.usb import Speed

BULK_OUT, BULK_IN, INTERRUPT_IN = 0x01, 0x81, 0x83


def device_descriptor(bcd_usb: int = 0x0200) -> bytes:
    return struct.pack("<BBHBBBBHHHBBBB", 18, 1, bcd_usb, 0, 0, 0, 64, 0x1209, 1, 0x100, 1, 2, 3, 1)


def configuration_descriptor(
    mps: int = 8, interrupt: bool = False, *, out_mps: int | None = None
) -> bytes:
    """Interface, functional descriptor, then the endpoints (the order the simulator uses)."""
    endpoints = [(BULK_OUT, 2, out_mps or mps, 0), (BULK_IN, 2, mps, 0)]
    if interrupt:
        endpoints.append((INTERRUPT_IN, 3, 64, 10))
    body = struct.pack("<9B", 9, 4, 0, 0, len(endpoints), 0xEF, 0x09, 0x01, 4)
    body += struct.pack("<4B5H", 14, 0x24, 1, 0, 1024, 1024, 0, 64 if interrupt else 0, 0x0100)
    for address, kind, size, interval in endpoints:
        body += struct.pack("<4BHB", 7, 5, address, kind, size, interval)
    return struct.pack("<BBHBBBBB", 9, 2, 9 + len(body), 1, 1, 0, 0x80, 50) + body


class FakeTransport:
    """Records Bulk OUT packets and replays queued Bulk IN packets."""

    def __init__(
        self,
        mps: int = 8,
        speed: Speed = Speed.HIGH,
        interrupt: bool = False,
        *,
        out_mps: int | None = None,
    ) -> None:
        self.speed = speed
        self.opened = False
        self.reopened = 0
        self.out_packets: list[bytes] = []
        self.in_packets: deque[bytes] = deque()
        self.halts_cleared: list[int] = []
        self._config = configuration_descriptor(mps, interrupt, out_mps=out_mps)
        self._strings = {1: b"\x12\x03" + "OCP OBMF".encode("utf-16-le")}

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        self.opened = False

    def reopen(self) -> None:
        self.reopened += 1

    def get_descriptor(self, descriptor_type: int, index: int, lang_id: int, length: int) -> bytes:
        if descriptor_type == DescriptorType.DEVICE:
            return device_descriptor()[:length]
        if descriptor_type == DescriptorType.CONFIGURATION:
            return self._config[:length]
        return self._strings[index][:length]

    def bulk_out(self, endpoint: int, data: bytes) -> None:
        self.out_packets.append(data)

    def bulk_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        return self.in_packets.popleft() if self.in_packets else None

    def interrupt_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        return None

    def endpoint_halted(self, endpoint: int) -> bool:
        return False

    def clear_halt(self, endpoint: int) -> None:
        self.halts_cleared.append(endpoint)

    def reset(self) -> None:
        pass
