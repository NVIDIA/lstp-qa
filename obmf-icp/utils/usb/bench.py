# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The bench: what the tests are connected to, and what equipment it offers.

* ``HardwareBench``: a real Device, reached through libusb at one ``UsbLocation``.  It has no
  speed-limiting port and no pin driver; a test that needs one is skipped.  With ``--analyser``
  it has the logic analyser of the device config (``utils/analyser/``): pad monitor, I2C
  analyser and line analyser.  The kernel driver is
  unbound for the whole session and bound again at its end, so that the driver's discovery never
  runs between two tests.
* ``SimulatorBench`` (``simulator/bench.py``): the simulated USB hub.
"""

from __future__ import annotations

from typing import Protocol

from utils.analyser.equipment import build_i2c_analyser, build_line_analyser, build_pad_monitor
from utils.device_config import AnalyserSettings

from utils.stimulus import (
    I2cAnalyser,
    I2cInjector,
    I2cFixture,
    LineAnalyser,
    PadMonitor,
    PinDriver,
    PowerSwitch,
    UartPeer,
)

from .libusb import LibusbTransport
from .usb import (
    DeviceSimulator,
    Speed,
    SpeedControl,
    UsbError,
    UsbLocation,
    WireInterface,
    sysfs_bound_driver,
)


class Bench(Protocol):
    location: UsbLocation

    def open(self, speed: Speed | None = None) -> WireInterface:
        """A new connection, used as ``with bench.open() as link``.  ``speed=None``: the fastest."""
        ...

    def restore_driver(self) -> None:
        """Bind the kernel driver again, if the bench unbound it.  Called once, at the end."""
        ...

    def speed_control(self) -> SpeedControl | None:
        """The port that limits the link speed; ``None`` when the bench has none."""
        ...

    def pin_driver(self) -> PinDriver | None:
        """Equipment that drives the Device's input pins; ``None`` when the bench has none."""
        ...

    def pad_monitor(self) -> PadMonitor | None:
        """Reads the Device's output pads; ``None`` when the bench has none."""
        ...

    def uart_peer(self) -> UartPeer | None:
        """A UART peer on the Device's serial pins; ``None`` when the bench has none."""
        ...

    def line_analyser(self) -> LineAnalyser | None:
        """A logic analyser on the UART's TX line; ``None`` when the bench has none."""
        ...

    def i2c_fixture(self) -> I2cFixture | None:
        """An I2C bus the test can block; ``None`` when the bench has none."""
        ...

    def i2c_analyser(self) -> I2cAnalyser | None:
        """A logic analyser on SDA and SCL; ``None`` when the bench has none."""
        ...

    def i2c_injector(self) -> I2cInjector | None:
        """Equipment that puts spikes on the I2C lines and sends Host Notify; ``None`` if none."""
        ...

    def power_switch(self) -> PowerSwitch | None:
        """Switch for the Device's power; ``None`` when the bench has none."""
        ...

    def device_simulator(self) -> DeviceSimulator | None:
        """A Device that can be told to misbehave; ``None`` for a real Device."""
        ...


class HardwareBench:
    def __init__(self, location: UsbLocation, analyser: AnalyserSettings | None = None) -> None:
        self.location = location
        self._analyser = analyser  # the logic analyser, when the run asked for one (--analyser)
        self._driver_was_bound = sysfs_bound_driver(location) is not None

    def open(self, speed: Speed | None = None) -> WireInterface:
        if speed is not None:
            raise UsbError("this bench has no port that limits the link speed")
        # The kernel driver was bound until now, so its responses may still be coming in on
        # Bulk IN; the interface drops them when it is claimed.
        transport = LibusbTransport(self.location, reattach_driver=False)
        return WireInterface(transport, self.location, discard_stale=True)

    def restore_driver(self) -> None:
        """Bind the driver again if it was bound when the session started."""
        if self._driver_was_bound and sysfs_bound_driver(self.location) is None:
            LibusbTransport(self.location).restore_driver()

    def speed_control(self) -> SpeedControl | None:
        return None

    def pin_driver(self) -> PinDriver | None:
        return None

    def pad_monitor(self) -> PadMonitor | None:
        return build_pad_monitor(self._analyser) if self._analyser else None

    def uart_peer(self) -> UartPeer | None:
        return None

    def line_analyser(self) -> LineAnalyser | None:
        return build_line_analyser(self._analyser) if self._analyser else None

    def i2c_fixture(self) -> I2cFixture | None:
        return None

    def i2c_analyser(self) -> I2cAnalyser | None:
        return build_i2c_analyser(self._analyser) if self._analyser else None

    def i2c_injector(self) -> I2cInjector | None:
        return None

    def power_switch(self) -> PowerSwitch | None:
        return None

    def device_simulator(self) -> DeviceSimulator | None:
        return None
