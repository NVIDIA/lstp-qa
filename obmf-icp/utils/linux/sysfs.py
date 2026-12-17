# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""sysfs as the OBMF-ICP Linux driver (``obmf``) lays it out.

The driver binds to the USB interface and creates one auxiliary device for each channel it
exposes, named ``obmf.<kind>.<id>``, below the interface::

    /sys/bus/usb/devices/1-2:1.2/obmf.gpio.0       -> gpiochipN   (/sys/bus/gpio/devices)
    /sys/bus/usb/devices/1-2:1.2/obmf.i2c.0        -> i2c-N       (/sys/bus/i2c/devices)
    /sys/bus/usb/devices/1-2:1.2/obmf.serial.0     -> ttyOBMFn    (<aux dir>/tty)
    /sys/bus/usb/devices/1-2:1.2/obmf.mmio.0       -> obmf-mmioN  (<aux dir>/misc/obmf-mmioN)

so a function device belongs to an interface when the interface name is one of the parents of the
device's real path.  That is how this module finds them: by following the links, never by
guessing a number.

``Sysfs`` takes the root of the tree (``/sys``), so that the unit tests can lay out a small fake
tree in a temporary directory and the same code reads it.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from utils.linux.privileged import write_privileged
from utils.usb.usb import UsbLocation

SYSFS_ROOT = Path("/sys")
DRIVER_NAME = "obmf"
FUNCTION_KINDS = ("gpio", "i2c", "serial", "mmio")
BIND_WAIT_S = 10.0
POLL_S = 0.05

_FUNCTION_NAME = re.compile(r"obmf\.(?P<kind>[a-z0-9]+)\.(?P<id>\d+)")


@dataclass(frozen=True)
class FunctionDevice:
    """One auxiliary device the driver created for a channel."""

    kind: str  # "gpio", "i2c", "serial" or "mmio"
    name: str  # "obmf.gpio.0"
    path: Path  # its real directory
    channel: int | None  # the channel number, from its ``channel`` attribute when it has one


def wait_until(
    condition: Callable[[], bool], timeout_s: float = BIND_WAIT_S, poll_s: float = POLL_S
) -> bool:
    """Poll ``condition`` every ``poll_s`` until it is true or ``timeout_s`` has passed; say
    which."""
    deadline = time.monotonic() + timeout_s
    while True:
        if condition():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)


class Sysfs:
    """The part of sysfs the driver runs look at, for one interface at a time."""

    def __init__(self, root: Path = SYSFS_ROOT) -> None:
        self.root = root

    # ---- the interface
    def interface_dir(self, location: UsbLocation) -> Path:
        return self.root / "bus/usb/devices" / location.sysfs_name

    def bound_driver(self, location: UsbLocation) -> str | None:
        """Name of the kernel driver bound to the interface, or ``None``."""
        link = self.interface_dir(location) / "driver"
        return link.resolve().name if link.exists() else None

    def driver_is_loaded(self) -> bool:
        """True when the ``obmf`` module is loaded: the kernel has a USB driver of that name."""
        return (self.root / "bus/usb/drivers" / DRIVER_NAME).is_dir()

    def driver_is_bound(self, location: UsbLocation) -> bool:
        return self.bound_driver(location) == DRIVER_NAME

    def unbind(self, location: UsbLocation) -> None:
        """Take the interface away from the driver.  Needs root, or ``sudo tee`` (see
        ``utils/linux/privileged.py``)."""
        write_privileged(self._driver_file("unbind"), location.sysfs_name)

    def bind(self, location: UsbLocation) -> None:
        """Give the interface to the driver; it runs discovery at once.  Needs root, or ``sudo
        tee`` (see ``utils/linux/privileged.py``)."""
        write_privileged(self._driver_file("bind"), location.sysfs_name)

    def _driver_file(self, name: str) -> Path:
        return self.root / "bus/usb/drivers" / DRIVER_NAME / name

    def bulk_packet_size(self, location: UsbLocation, direction: str) -> int:
        """wMaxPacketSize of the interface's Bulk ``direction`` ("in" or "out") endpoint, as the
        kernel has it for the speed the link runs at now.  Raises ``LookupError`` if none."""
        for endpoint in sorted(self.interface_dir(location).glob("ep_*")):
            try:
                kind = (endpoint / "type").read_text().strip()
                way = (endpoint / "direction").read_text().strip()
                size = int((endpoint / "wMaxPacketSize").read_text().strip(), 16)
            except (OSError, ValueError):
                continue
            if kind == "Bulk" and way == direction:
                return size
        raise LookupError(f"{location.sysfs_name} has no Bulk {direction.upper()} endpoint")

    # ---- the function devices
    def function_devices(
        self, location: UsbLocation, kind: str | None = None
    ) -> list[FunctionDevice]:
        """Every auxiliary device the driver created below the interface, by name.

        ``kind`` keeps one kind (``"gpio"``, ``"i2c"``, ``"serial"`` or ``"mmio"``).
        """
        found = []
        for entry in sorted((self.root / "bus/auxiliary/devices").glob("obmf.*")):
            match = _FUNCTION_NAME.fullmatch(entry.name)
            real = entry.resolve()
            if match is None or location.sysfs_name not in real.parts:
                continue
            if kind is not None and match["kind"] != kind:
                continue
            found.append(FunctionDevice(match["kind"], entry.name, real, _channel_of(real)))
        return found

    def exposed_channels(self, location: UsbLocation) -> list[int]:
        """Numbers of the channels the driver exposes, sorted.

        A function device that names no channel is left out: the driver's own list is what it
        exposes, and a device the test cannot attribute to a channel is not evidence of one.
        """
        return sorted(
            {
                device.channel
                for device in self.function_devices(location)
                if device.channel is not None
            }
        )

    def wait_for_functions(self, location: UsbLocation, timeout_s: float = BIND_WAIT_S) -> bool:
        """Wait until the driver is bound and has created at least one function device."""
        return wait_until(
            lambda: self.driver_is_bound(location) and bool(self.function_devices(location)),
            timeout_s,
        )

    # ---- what each kind of function device became
    def gpiochips(self, location: UsbLocation) -> list[str]:
        """``gpiochipN`` for every chip the driver registered for the interface."""
        chips = []
        for device in self.function_devices(location, "gpio"):
            chips += sorted(path.name for path in device.path.glob("gpiochip*"))
        return chips

    def i2c_adapters(self, location: UsbLocation) -> list[int]:
        """N of ``/dev/i2c-N`` for every adapter the driver registered for the interface."""
        numbers = []
        for device in self.function_devices(location, "i2c"):
            numbers += sorted(
                int(path.name.removeprefix("i2c-"))
                for path in device.path.glob("i2c-*")
                if path.name.removeprefix("i2c-").isdigit()
            )
        return numbers

    def ttys(self, location: UsbLocation) -> list[str]:
        """``/dev/<name>`` for every tty the driver registered for the interface."""
        names = []
        for device in self.function_devices(location, "serial"):
            names += sorted(f"/dev/{path.name}" for path in (device.path / "tty").glob("*"))
        return names

    def mmio_nodes(self, location: UsbLocation) -> list[str]:
        """``/dev/obmf-mmioN`` for every MMIO window the driver registered for the interface."""
        names = []
        for device in self.function_devices(location, "mmio"):
            # A misc device registered with a parent sits in the class directory "misc" below
            # it, the way a tty sits in "tty".
            names += sorted(
                f"/dev/{path.name}" for path in (device.path / "misc").glob("obmf-mmio*")
            )
        return names


def _channel_of(device_dir: Path) -> int | None:
    try:
        return int((device_dir / "channel").read_text().strip(), 0)
    except (OSError, ValueError):
        return None
