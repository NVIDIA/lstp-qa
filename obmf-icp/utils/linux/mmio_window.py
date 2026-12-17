# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The MMIO window as a Linux user reaches it through the driver.

``obmf_mmio.ko`` registers one character device for each MMIO channel, ``/dev/obmf-mmioN``, a
child of the function device ``obmf.mmio.<id>`` below the interface.  The file is the window:
the file offset is the offset from MMIO_WINDOW_BASE_ADDRESS, and the file ends where the window
does.  ``read(2)`` and ``write(2)`` become Short Read and Short Write transactions of at most
MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE, so an access that fits in one is exactly one
transaction on the wire.  The driver sends nothing when it binds.

    window = find_mmio_window(location)         # None when the driver registered none
    window.read(offset, length) -> bytes
    window.write(offset, data) -> None
    find_mmio_channel(location)                 # the channel number the driver gave the window
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from utils.linux.sysfs import Sysfs
from utils.usb.usb import UsbLocation


@dataclass(frozen=True)
class MmioWindow:
    """A view of the window: reads and writes go through the driver to the Device."""

    path: str

    def read(self, offset: int, length: int) -> bytes:
        """``length`` bytes at ``offset`` bytes from the start of the window, in one ``read(2)``.

        Fewer bytes come back when the window ends first.  Raises ``OSError`` with the driver's
        errno when the Device refuses the access.
        """
        with open(self.path, "rb", buffering=0) as window:
            window.seek(offset)
            return window.read(length)

    def write(self, offset: int, data: bytes) -> None:
        """Write ``data`` at ``offset`` bytes from the start of the window, in one ``write(2)``.

        Raises ``OSError`` with the driver's errno when the Device refuses the access, and when
        the window ends before the data does.
        """
        # Not open(path, "wb"): that would create a plain file if the node had gone away
        descriptor = os.open(self.path, os.O_WRONLY)
        with os.fdopen(descriptor, "wb", buffering=0) as window:
            window.seek(offset)
            written = window.write(data)
        if written != len(data):
            raise OSError(f"{self.path}: wrote {written} of {len(data)} bytes at offset {offset}")


def find_mmio_window(location: UsbLocation, sysfs: Sysfs | None = None) -> MmioWindow | None:
    """The window of the MMIO channel that the driver registered for ``location``; ``None`` when
    it registered none (no MMIO channel, the channel disabled, or ``obmf_mmio.ko`` not loaded)."""
    nodes = (sysfs or Sysfs()).mmio_nodes(location)
    return MmioWindow(nodes[0]) if nodes else None


def find_mmio_channel(location: UsbLocation, sysfs: Sysfs | None = None) -> int | None:
    """The number of the MMIO channel, as the driver says it: the ``channel`` attribute of the
    function device ``obmf.mmio.<id>``.  ``None`` when the driver made no such device."""
    for device in (sysfs or Sysfs()).function_devices(location, "mmio"):
        if device.channel is not None:
            return device.channel
    return None
