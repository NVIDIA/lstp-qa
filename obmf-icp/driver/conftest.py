# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: the Linux OBMF-ICP driver stays bound.  Observation through sysfs and usbmon.

Fixtures:

    bound_location    the interface under test, with the ``obmf`` driver bound to it
    usb_capture       a usbmon capture of the interface (``with usb_capture as capture:``)
    device_simulator  from the root conftest, with a teardown that undoes a version change

A driver run needs Linux, access to the files the tests use (README.md, "Run the
driver tests"), the ``obmf`` module and, for the cases that read the wire, libusb.  Run it with
``pytest driver --device <stem> [--analyser]``; see README.md.  The wire fixtures of
``HardwareBench`` detach the driver while they hold the interface, so a test that needs the driver
bound asks for ``bound_location``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace

import pytest
from driver.eeprom import EepromClients
from utils.driver import enable_client_channels, ensure_driver_bound, rebind_driver
from utils.gpio.driver_loopback import DriverPinDriver, host_gpio
from utils.gpio.lines import DriverPins, driver_pins
from utils.i2c.adapter import I2cLimits, wire_i2c_limits
from utils.device_config import DeviceConfig
from utils.linux.clients import Clients
from utils.linux.kernel_log import KMSG, KernelLog, KernelLogError
from utils.linux.privileged import unwritable_without_sudo
from utils.linux.sysfs import DRIVER_NAME, SYSFS_ROOT, Sysfs, wait_until
from utils.linux.usbmon import UsbmonCapture
from utils.stimulus import LabPinStimulus, PinDriver
from utils.usb.bench import Bench
from utils.usb.usb import DeviceSimulator, UsbLocation

DEFAULT_OBMF_VERSION = 0x0100  # OBMF-ICP 1.0.0 as Channel 0 reports it
DEVICE_RETURN_WAIT_S = 10.0  # how long a Device that left the bus is waited for


@pytest.fixture(scope="session", autouse=True)
def _privileges() -> None:
    """Stop the run at once, with the fix, when this user cannot do what the tests do as root.

    The run is either root, or a user that sudoers lets write ``bind``, ``unbind`` and
    ``/dev/kmsg`` through ``sudo -n tee`` and read the log with ``sudo -n dmesg``.  Without
    either every test fails on its own "Permission denied".  The device nodes (usbmon, libusb,
    gpio, i2c, tty) are not checked here: they need a udev rule and groups that give the user
    access.
    """
    driver_dir = SYSFS_ROOT / "bus/usb/drivers" / DRIVER_NAME
    refused = unwritable_without_sudo([driver_dir / "bind", driver_dir / "unbind", KMSG])
    try:
        KernelLog().lines()
    except KernelLogError as error:
        refused.append(error)
    if refused:
        pytest.exit(
            "the driver tests need access to: "
            + ", ".join(str(item) for item in refused)
            + ". Check the installed sudoers and udev rules and your group membership.",
            returncode=2,
        )


@pytest.fixture(scope="session", autouse=True)
def _obmf_module_is_loaded(_privileges: None) -> None:
    """Stop the run at once, with the fix, when the kernel has no ``obmf`` driver.

    Without it every test fails on writing to ``/sys/bus/usb/drivers/obmf/bind``.
    """
    if not Sysfs().driver_is_loaded():
        pytest.exit(
            "the obmf kernel module is not loaded (no /sys/bus/usb/drivers/obmf).  Load it "
            "(the driver's bring-up notes): sudo insmod obmf.ko, then the same for i2c-obmf.ko, "
            "obmf_tty.ko, gpio-obmf.ko and obmf_mmio.ko.  Check with: lsmod | grep obmf",
            returncode=2,
        )


@pytest.fixture
def bound_location(location: UsbLocation) -> UsbLocation:
    """The interface under test, after checking that the OBMF-ICP driver is bound to it.

    Binds the driver and waits for discovery when a test before this one left it unbound.
    """
    ensure_driver_bound(location)
    return location


@pytest.fixture(scope="session")
def pins(location: UsbLocation, device: DeviceConfig) -> DriverPins:
    """Discover pins before the clients look up device numbers: the wire read rebinds them."""
    wiring = device.gpio_wiring
    if not wiring or not set("ABCD").issubset(wiring.test_pins):
        pytest.skip("the driver tests require test pins A, B, C and D in the device config")
    ensure_driver_bound(location)
    pins = driver_pins(location, device)
    # The drive-mode case may need a third output. Only use declared loopback drivers.
    allowed = {pins.a.index, pins.b.index, *(output for output, _ in wiring.loopback)}
    outputs = tuple(pin for pin in pins.outputs if pin.index in allowed)
    for pin in (*outputs, pins.c, pins.d):
        if not pin.name or pin.name != device.gpio_pin_names.get(pin.index):
            pytest.fail(f"GPIO {pin.index} name {pin.name!r} does not match the device config")
    return replace(pins, outputs=outputs)


@pytest.fixture
def pin_driver(
    bench: Bench, device: DeviceConfig, bound_location: UsbLocation, pins: DriverPins
) -> Iterator[PinDriver]:
    """Drive GPIO inputs for both GPIO and mixed-channel tests, including over USB/IP."""
    lab = bench.pin_driver()
    if lab is not None:
        with closing(LabPinStimulus(lab)) as stimulus:
            yield stimulus
    elif device.gpio_wiring and device.gpio_wiring.loopback:
        wired = DriverPinDriver(host_gpio(bound_location), pins, device.gpio_wiring)
        try:
            yield wired
        finally:
            wired.close()  # a gpioset keeps its line until it is stopped
    else:
        pytest.skip("this bench has no pin driver, and the device config lists no loopback wires")


@pytest.fixture
def clients(bound_location: UsbLocation, device: DeviceConfig) -> Clients:
    """The Linux clients (libgpiod, i2c-tools, the tty) of the bound interface.  The simulator
    boots with its I2C Controller and UART disabled, so the fixture enables them first."""
    enable_client_channels(bound_location)
    return Clients(bound_location, device)


@pytest.fixture
def eeprom_clients(bound_location: UsbLocation, device: DeviceConfig) -> EepromClients:
    """Clients that check each read against the bytes written to the scratch EEPROM."""
    enable_client_channels(bound_location)
    return EepromClients(bound_location, device)


@pytest.fixture(scope="session")
def i2c_limits(location: UsbLocation) -> I2cLimits:
    """The largest request and read of the I2C Controller channel, read on the wire once.

    Reading them unbinds the driver, which changes the numbers of its devices, so it is done
    before any test has looked one up.  Skips when the Device has no I2C Controller channel.
    """
    ensure_driver_bound(location)
    return wire_i2c_limits(location)


@pytest.fixture
def usb_capture(location: UsbLocation) -> Iterator[UsbmonCapture]:
    """A usbmon capture of the interface's endpoints, used as a context manager.

    At teardown it says what it recorded; pytest shows that with a failing test, so an empty
    capture can be told from a capture that the test's filter emptied.
    """
    capture = UsbmonCapture(location)
    yield capture
    print(capture.describe())


@pytest.fixture
def device_simulator(
    device_simulator: DeviceSimulator, location: UsbLocation
) -> Iterator[DeviceSimulator]:
    """The root fixture, and at teardown the version Channel 0 reports is the real one again and
    the faults that did not fire are forgotten, ``set_channel_specific_control`` included.

    ``report_obmf_version`` outlives the test, and a driver that was refused would stay unbound
    and expose nothing to the next test.  A fault that a test armed and the driver never reached
    (``fail_configuration_data_write`` when the driver writes no configuration) would otherwise
    fail the first write of the next test that uses that register.  A preloaded
    CHANNEL_SPECIFIC_CONTROL (TS-DRV-CFG-002 holds SCL low) would answer every later I2C request
    with bus busy.
    """
    yield device_simulator
    device_simulator.clear_faults()
    device_simulator.report_obmf_version(DEFAULT_OBMF_VERSION)
    sysfs = Sysfs()
    if not wait_until(lambda: sysfs.interface_dir(location).exists(), DEVICE_RETURN_WAIT_S):
        pytest.fail(
            f"{location.sysfs_name} is gone after the test: attach the simulator again "
            "(usbip attach), then run the rest"
        )
    rebind_driver(location)
