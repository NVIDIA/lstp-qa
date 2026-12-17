# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The libusb transport (through PyUSB) for a real Device.

Not exercised without hardware: it is a thin layer over PyUSB and has no logic of its own beyond
mapping errors, so the behaviour worth testing is in ``WireInterface``.  Needs ``pyusb`` and a
libusb-1.0 shared library, and root (or a udev rule) to claim an interface.
"""

from __future__ import annotations

import contextlib
import errno
import time

from .errors import UsbError, UsbStall, UsbTimeout
from .usb import Speed, UsbLocation

# PyUSB reports the negotiated speed with libusb's numbering.
_SPEEDS = {1: Speed.LOW, 2: Speed.FULL, 3: Speed.HIGH, 4: Speed.SUPER, 5: Speed.SUPER}
_CONTROL_TIMEOUT_MS = 1000
_WRITE_TIMEOUT_MS = 1000
# After a port reset or a power cycle the device leaves the bus and enumerates again; how long to
# wait for it to show up, and how often to look.  Enumeration of a hub takes a few hundred ms.
REENUMERATION_DEADLINE_S = 10.0
REENUMERATION_POLL_S = 0.1
LIBUSB_ERROR_NOT_FOUND = -5


def _import_usb():
    try:
        import usb.core
        import usb.util
    except ImportError as error:  # pragma: no cover - depends on the host
        raise UsbError("pyusb is not installed (pip install pyusb)") from error
    return usb


def _device_is_gone(error: Exception) -> bool:
    """The error is LIBUSB_ERROR_NOT_FOUND (-5): there is no such device (any more)."""
    return (
        getattr(error, "errno", None) == errno.ENODEV
        or getattr(error, "backend_error_code", None) == LIBUSB_ERROR_NOT_FOUND
    )


class LibusbTransport:
    """One claimed interface of one device, found by bus and port path."""

    def __init__(self, location: UsbLocation, *, reattach_driver: bool = True) -> None:
        """``reattach_driver=False`` leaves the kernel driver unbound after ``close``.

        Binding the driver makes it run discovery at once; the next test would then claim the
        interface in the middle of it and read its responses.  The bench binds the driver again
        once, at the end of the session (``restore_driver``).
        """
        self.location = location
        self._reattach_driver = reattach_driver
        self._usb = _import_usb()
        self._device = None
        self._detached = False

    # ---- connection
    def _find_device(self):
        usb = self._usb
        try:
            devices = usb.core.find(
                find_all=True,
                custom_match=lambda d: (
                    d.bus == self.location.bus
                    and tuple(d.port_numbers or ()) == self.location.ports
                ),
            )
            device = next(iter(devices), None)
        except usb.core.NoBackendError as error:
            raise UsbError("no libusb-1.0 library found") from error
        if device is None:
            raise UsbError(f"no USB device at bus {self.location.bus} ports {self.location.ports}")
        return device

    def _wait_for_device(self):
        """``_find_device``, retried until the device has enumerated again."""
        deadline = time.monotonic() + REENUMERATION_DEADLINE_S
        while True:
            try:
                return self._find_device()
            except UsbError as error:
                if time.monotonic() >= deadline:
                    raise UsbError(
                        f"{error} after {REENUMERATION_DEADLINE_S} s: it did not enumerate again"
                    ) from error
            time.sleep(REENUMERATION_POLL_S)

    def open(self) -> None:
        self._device = self._find_device()
        try:
            self._claim()
        except UsbError:
            self.close()  # hand back what a half-done claim took, e.g. the detached driver
            raise

    def _claim(self) -> None:
        usb, device, interface = self._usb, self._device, self.location.interface_number
        try:
            if device.is_kernel_driver_active(interface):
                device.detach_kernel_driver(interface)
                self._detached = True
            usb.util.claim_interface(device, interface)
        except usb.core.USBError as error:
            raise UsbError(f"cannot claim interface {self.location.sysfs_name}: {error}") from error

    def close(self) -> None:
        usb, device, interface = self._usb, self._device, self.location.interface_number
        if device is None:
            return
        # The device may be gone already; there is nothing left to give back then.  Each step is
        # tried on its own: releasing an interface that was never claimed fails, and the kernel
        # driver must still be given back.
        try:
            with contextlib.suppress(usb.core.USBError):
                usb.util.release_interface(device, interface)
            with contextlib.suppress(usb.core.USBError):
                usb.util.dispose_resources(device)
            if self._detached and self._reattach_driver:
                with contextlib.suppress(usb.core.USBError):
                    device.attach_kernel_driver(interface)
        finally:
            self._device = None
            self._detached = False

    def restore_driver(self) -> None:
        """Bind the kernel driver to the interface if nothing is bound to it."""
        usb, interface = self._usb, self.location.interface_number
        with contextlib.suppress(UsbError, usb.core.USBError):
            device = self._find_device()
            if not device.is_kernel_driver_active(interface):
                device.attach_kernel_driver(interface)

    # ---- properties
    @property
    def speed(self) -> Speed:
        try:
            return _SPEEDS[self._device.speed]
        except KeyError as error:
            raise UsbError(f"unknown USB speed {self._device.speed}") from error

    # ---- transfers
    def _translate(self, error: Exception):
        """Turn a PyUSB error into the suite's own; a timeout is not one that stops a test."""
        usb = self._usb
        if isinstance(error, usb.core.USBTimeoutError):
            return UsbTimeout(str(error))
        if getattr(error, "errno", None) == errno.EPIPE:
            return UsbStall(str(error))
        return UsbError(str(error))

    def get_descriptor(self, descriptor_type: int, index: int, lang_id: int, length: int) -> bytes:
        try:
            return bytes(
                self._device.ctrl_transfer(
                    0x80, 0x06, (descriptor_type << 8) | index, lang_id, length, _CONTROL_TIMEOUT_MS
                )
            )
        except self._usb.core.USBError as error:
            raise self._translate(error) from error

    def bulk_out(self, endpoint: int, data: bytes) -> None:
        try:
            self._device.write(endpoint, data, _WRITE_TIMEOUT_MS)
        except self._usb.core.USBError as error:
            raise self._translate(error) from error

    def _read(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        try:
            return bytes(self._device.read(endpoint, length, max(1, int(timeout_s * 1000))))
        except self._usb.core.USBTimeoutError:
            return None
        except self._usb.core.USBError as error:
            raise self._translate(error) from error

    def bulk_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        return self._read(endpoint, length, timeout_s)

    def interrupt_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        return self._read(endpoint, length, timeout_s)

    def interrupt_out(self, endpoint: int, data: bytes) -> None:
        self.bulk_out(endpoint, data)  # pyusb writes to either kind of OUT endpoint

    def endpoint_halted(self, endpoint: int) -> bool:
        """USB 2.0 §9.4.5: GET_STATUS(Endpoint) returns the Halt feature in bit 0."""
        try:
            status = self._device.ctrl_transfer(0x82, 0, 0, endpoint, 2, _CONTROL_TIMEOUT_MS)
        except self._usb.core.USBError as error:
            raise self._translate(error) from error
        if len(status) != 2:
            raise UsbError(
                f"GET_STATUS on endpoint {endpoint:#04x}: expected 2 bytes, got {len(status)}"
            )
        return bool(status[0] & 1)

    def clear_halt(self, endpoint: int) -> None:
        try:
            self._device.clear_halt(endpoint)
        except self._usb.core.USBError as error:
            raise self._translate(error) from error

    def reset(self) -> None:
        usb, device, interface = self._usb, self._device, self.location.interface_number
        try:
            usb.util.release_interface(device, interface)
            device.reset()
        except usb.core.USBError as error:
            # libusb reports "not found" when the reset made the device enumerate again: the
            # handle is invalid then, but that is the reset having worked.
            if not _device_is_gone(error):
                raise self._translate(error) from error
        finally:
            # The handle is of no use after a reset that re-enumerated the device.
            with contextlib.suppress(usb.core.USBError):
                usb.util.dispose_resources(device)
        self._device = self._wait_for_device()
        self._claim()

    def reopen(self) -> None:
        """Find the device again and claim the interface, after a power cycle.

        The kernel driver is not given back in between: it would start its discovery and answer
        the first requests of the test.  If it bound to the new device while the Host was away,
        claiming detaches it again.
        """
        usb, device, interface = self._usb, self._device, self.location.interface_number
        if device is not None:
            with contextlib.suppress(usb.core.USBError):
                usb.util.release_interface(device, interface)
            with contextlib.suppress(usb.core.USBError):
                usb.util.dispose_resources(device)
        self._detached = False
        self._device = self._wait_for_device()
        self._claim()
