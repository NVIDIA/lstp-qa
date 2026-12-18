# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``LibusbTransport`` gives back what it took, step by step, even when a step fails.

PyUSB is replaced by a recording stand-in, so no libusb and no Device are needed.  That the real
PyUSB raises these errors in these places is for the bench.
"""

from __future__ import annotations

import errno
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from utils.usb import libusb
from utils.usb.libusb import LibusbTransport
from utils.usb.usb import UsbError, UsbLocation

LOCATION = UsbLocation(bus=1, ports=(2,), sysfs_name="1-2:1.2")


class FakePyUsbError(Exception):
    """Stands in for ``usb.core.USBError``, with the two codes PyUSB fills in."""

    def __init__(
        self, message: str = "", errno: int | None = None, backend_error_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.errno = errno
        self.backend_error_code = backend_error_code


class FakeDevice:
    def __init__(self, calls: list[str] | None = None) -> None:
        self.attached = False  # attach_kernel_driver was called
        self.detached = False  # detach_kernel_driver was called
        self.calls = [] if calls is None else calls
        self.reset_error: FakePyUsbError | None = None  # what reset() raises, if anything

    def is_kernel_driver_active(self, interface: int) -> bool:
        return not self.attached

    def detach_kernel_driver(self, interface: int) -> None:
        self.detached = True

    def attach_kernel_driver(self, interface: int) -> None:
        self.attached = True

    def reset(self) -> None:
        self.calls.append("device_reset")
        if self.reset_error is not None:
            raise self.reset_error


class FakePyUsb:
    """The parts of PyUSB that the transport calls; ``fail`` names the calls that raise.

    ``missing_finds`` is how many searches for the device come back empty before it is found: a
    device that is still enumerating.  ``new_device`` puts a new handle where the device is.
    """

    def __init__(self, fail: tuple[str, ...] = ()) -> None:
        self.fail = fail
        self.calls: list[str] = []
        self.device = FakeDevice(self.calls)
        self.missing_finds = 0
        self.finds = 0
        self.core = SimpleNamespace(
            USBError=FakePyUsbError,
            USBTimeoutError=FakePyUsbError,
            NoBackendError=FakePyUsbError,
            find=self._find,
        )
        self.util = SimpleNamespace(
            claim_interface=self._call("claim_interface"),
            release_interface=self._call("release_interface"),
            dispose_resources=self._call("dispose_resources"),
        )

    def _find(self, **keywords: object) -> list[FakeDevice]:
        self.finds += 1
        if self.missing_finds > 0:
            self.missing_finds -= 1
            return []
        return [self.device]

    def new_device(self) -> FakeDevice:
        """The device enumerated again: a new handle, with the kernel driver bound to it."""
        self.device = FakeDevice(self.calls)
        return self.device

    def _call(self, name: str):
        def call(device: object, *arguments: object) -> None:
            self.calls.append(name)
            if name in self.fail:
                raise FakePyUsbError(f"{name} failed")

        return call


@pytest.fixture
def pyusb(monkeypatch: pytest.MonkeyPatch):
    def install(fail: tuple[str, ...] = ()) -> FakePyUsb:
        fake = FakePyUsb(fail)
        monkeypatch.setattr(libusb, "_import_usb", lambda: fake)
        return fake

    return install


@pytest.mark.parametrize("status, halted", [(b"\x01\x00", True), (b"\x00\x00", False)])
def test_get_status_reads_the_halt_bit_of_the_requested_endpoint(pyusb, status, halted) -> None:
    fake = pyusb()
    fake.device.ctrl_transfer = Mock(return_value=status)
    transport = LibusbTransport(LOCATION)
    transport.open()

    assert transport.endpoint_halted(0x03) is halted
    fake.device.ctrl_transfer.assert_called_once_with(
        0x82, 0, 0, 0x03, 2, libusb._CONTROL_TIMEOUT_MS
    )


def test_a_short_get_status_reply_does_not_count_as_a_clear_endpoint(pyusb) -> None:
    fake = pyusb()
    fake.device.ctrl_transfer = Mock(return_value=b"\x00")
    transport = LibusbTransport(LOCATION)
    transport.open()

    with pytest.raises(UsbError, match="GET_STATUS.*expected 2 bytes"):
        transport.endpoint_halted(0x03)


def test_closing_gives_the_driver_back_even_when_the_interface_was_never_claimed(pyusb) -> None:
    fake = pyusb(fail=("release_interface",))
    transport = LibusbTransport(LOCATION)
    transport.open()  # detaches the driver; the claim itself succeeds

    transport.close()

    assert fake.calls == ["claim_interface", "release_interface", "dispose_resources"]
    assert fake.device.attached is True


def test_a_failed_claim_hands_back_the_driver_and_the_device(pyusb) -> None:
    fake = pyusb(fail=("claim_interface", "release_interface"))
    transport = LibusbTransport(LOCATION)

    with pytest.raises(UsbError, match="cannot claim interface"):
        transport.open()

    assert fake.device.attached is True
    assert transport._device is None


def test_a_failed_claim_leaves_the_driver_detached_when_the_caller_asked_for_that(pyusb) -> None:
    fake = pyusb(fail=("claim_interface",))
    transport = LibusbTransport(LOCATION, reattach_driver=False)

    with pytest.raises(UsbError):
        transport.open()

    assert fake.device.attached is False


# ---- reset and reopen
@pytest.fixture
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Polling for the device does not sleep."""
    monkeypatch.setattr(libusb.time, "sleep", lambda seconds: None)


def test_reset_disposes_the_old_handle_and_waits_for_the_device_to_enumerate(
    pyusb, no_waiting
) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    fake.calls.clear()
    fake.finds = 0
    fake.missing_finds = 3  # the device is not on the bus for the first three looks

    transport.reset()

    assert fake.calls == [
        "release_interface",
        "device_reset",
        "dispose_resources",
        "claim_interface",
    ]
    assert fake.finds == 4


@pytest.mark.parametrize(
    "not_found",
    [
        FakePyUsbError("No such device", errno=errno.ENODEV),
        FakePyUsbError("Entity not found", backend_error_code=-5),
    ],
    ids=["errno ENODEV", "LIBUSB_ERROR_NOT_FOUND"],
)
def test_reset_that_makes_the_device_enumerate_again_is_not_an_error(
    pyusb, no_waiting, not_found: FakePyUsbError
) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    old = fake.device
    old.reset_error = not_found  # libusb: the handle is invalid, the device is re-enumerating
    new = fake.new_device()
    fake.missing_finds = 2
    fake.calls.clear()
    fake.finds = 0

    transport.reset()

    assert transport._device is new
    assert fake.finds == 3  # it waited for the device to show up
    assert fake.calls == [
        "release_interface",
        "device_reset",
        "dispose_resources",
        "claim_interface",
    ]


def test_any_other_error_from_reset_is_still_raised(pyusb, no_waiting) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    fake.device.reset_error = FakePyUsbError("Input/Output Error", errno=errno.EIO)

    with pytest.raises(UsbError, match="Input/Output Error"):
        transport.reset()


def test_reset_fails_clearly_when_the_device_does_not_come_back(
    pyusb, no_waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    fake.missing_finds = 10**9
    monkeypatch.setattr(libusb, "REENUMERATION_DEADLINE_S", 0.05)

    with pytest.raises(UsbError, match="did not enumerate again"):
        transport.reset()


def test_reopen_claims_the_device_that_enumerated_again_and_leaves_the_driver_unbound(
    pyusb, no_waiting
) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    old = fake.device
    new = fake.new_device()
    fake.missing_finds = 2

    transport.reopen()

    assert transport._device is new
    assert old.attached is False  # the driver was not given back to the old handle ...
    assert (new.detached, new.attached) == (True, False)  # ... and was taken from the new one
    assert fake.calls == [
        "claim_interface",
        "release_interface",
        "dispose_resources",
        "claim_interface",
    ]


def test_a_device_claimed_by_reopen_is_given_back_on_close(pyusb, no_waiting) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    new = fake.new_device()

    transport.reopen()
    transport.close()

    assert new.attached is True


def test_reopen_fails_clearly_when_the_device_does_not_come_back(
    pyusb, no_waiting, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = pyusb()
    transport = LibusbTransport(LOCATION)
    transport.open()
    fake.missing_finds = 10**9
    monkeypatch.setattr(libusb, "REENUMERATION_DEADLINE_S", 0.05)

    with pytest.raises(UsbError, match="did not enumerate again"):
        transport.reopen()
