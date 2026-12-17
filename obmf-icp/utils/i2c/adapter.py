# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: the I2C adapter that the driver registers for the I2C Controller channel, and the
``at24`` EEPROM driver on top of it.

The tools of ``tools.py`` take an adapter number, and the EEPROM cases go through the nvmem file
that the at24 driver creates.  The adapter number is not fixed, so it comes from sysfs.

The adapter is found by following the links from the interface (``utils/linux/sysfs.py``), never
by number.  The limits of the channel are read on the wire (a tool cannot ask for them), with the
driver unbound for the read.  ``bind_at24`` and ``unbind_at24`` need root.
"""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from utils.driver import wire_link
from utils.linux.privileged import write_privileged
from utils.linux.sysfs import Sysfs, wait_until
from utils.obmf.channel0 import ChannelType, ERRATA1_HEADER, read_channel_list, read_register
from utils.obmf.i2c import REQUEST_HEADER_SIZE, RESPONSE_HEADER_SIZE, find_i2c_controller_channel
from utils.obmf.i2c_registers import configure_i2c, read_i2c_configuration
from utils.usb.usb import UsbLocation

I2C_DEVICES = Path("/sys/bus/i2c/devices")
AT24_WAIT_S = 5.0
MODPROBE_TIMEOUT_S = 10.0
AT24_MODULE_DIR = Path("/sys/module/at24")  # there when the module is loaded or built in

EEPROM_MODEL = "24c02"  # 256 bytes, 8-byte pages: what at24 binds to the memory target


@dataclass(frozen=True)
class I2cLimits:
    """The largest request the Device accepts on the I2C Controller channel."""

    max_write_length: int  # MAX_REQUEST_PAYLOAD_SIZE less the 4-byte request header
    max_read_length: int  # MAX_RESPONSE_PAYLOAD_SIZE less the 4-byte response header


def find_i2c_adapter(location: UsbLocation, sysfs: Sysfs | None = None) -> int:
    """Number N of ``/dev/i2c-N`` for the adapter the driver registered for the interface's
    I2C Controller channel.  Fails the test when there is none, or more than one."""
    adapters = (sysfs or Sysfs()).i2c_adapters(location)
    if len(adapters) != 1:
        pytest.fail(
            f"the driver registered {len(adapters)} I2C adapter(s) for {location.sysfs_name}: "
            f"{adapters}; the I2C tests need exactly one"
        )
    return adapters[0]


def wire_i2c_limits(location: UsbLocation) -> I2cLimits:
    """MAX_REQUEST_PAYLOAD_SIZE and MAX_RESPONSE_PAYLOAD_SIZE of the channel, read on the wire.

    The driver is unbound for the read and bound again afterwards.
    """
    with wire_link(location) as link:
        info = next(
            (c for c in read_channel_list(link) if c.type == ChannelType.I2C_CONTROLLER), None
        )
        if info is None:
            pytest.skip("the Device lists no I2C Controller channel")
        header = ERRATA1_HEADER
        request = int.from_bytes(
            read_register(link, info.base + header.max_request_payload_size, 2), "little"
        )
        response = int.from_bytes(
            read_register(link, info.base + header.max_response_payload_size, 2), "little"
        )
    return I2cLimits(request - REQUEST_HEADER_SIZE, response - RESPONSE_HEADER_SIZE)


def find_i2c_channel_number(location: UsbLocation, sysfs: Sysfs | None = None) -> int:
    """The channel number of the I2C Controller channel, as the driver uses it in its messages."""
    devices = (sysfs or Sysfs()).function_devices(location, "i2c")
    numbers = [device.channel for device in devices if device.channel is not None]
    if len(numbers) != 1:
        pytest.fail(f"the driver exposes {len(numbers)} I2C channel(s): {numbers}")
    return numbers[0]


def _device_name(adapter: int, address: int) -> str:
    return f"{adapter}-{address:04x}"


def _load_at24(module_dir: Path = AT24_MODULE_DIR) -> None:
    """Load the at24 module unless it is there (loaded, or built into the kernel).  A host
    where ``modprobe`` is missing or not allowed is not an error here: the wait for the nvmem
    file in ``bind_at24`` says whether the driver is there."""
    if module_dir.is_dir():
        return
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            ["modprobe", "at24"], check=False, capture_output=True, timeout=MODPROBE_TIMEOUT_S
        )


def bind_at24(adapter: int, address: int, devices: Path = I2C_DEVICES) -> Path:
    """Bind the at24 driver to the EEPROM at ``address`` (``new_device 24c02 0x50``) and return
    the path of its nvmem file.  Needs root, or ``sudo tee`` for ``new_device``; the nvmem file
    itself is root-only."""
    _load_at24()
    write_privileged(devices / f"i2c-{adapter}" / "new_device", f"{EEPROM_MODEL} {address:#x}")
    eeprom = devices / _device_name(adapter, address) / "eeprom"
    if not wait_until(eeprom.exists, AT24_WAIT_S):
        # new_device made the client even though the probe failed; take it away again, or the
        # next bind of this address fails with EEXIST and hides why this one did.
        with contextlib.suppress(OSError):
            unbind_at24(adapter, address, devices)
        pytest.fail(
            f"the at24 driver did not bind to {address:#04x} on i2c-{adapter} (its one-byte test "
            "read failed: see the kernel log)"
        )
    return eeprom


def unbind_at24(adapter: int, address: int, devices: Path = I2C_DEVICES) -> None:
    """Remove the at24 device again (``delete_device``)."""
    write_privileged(devices / f"i2c-{adapter}" / "delete_device", f"{address:#x}")


def nvmem_write(path: Path, offset: int, data: bytes) -> int:
    """Write ``data`` to the nvmem file at ``offset`` and return the number of bytes written."""
    with path.open("r+b", buffering=0) as nvmem:
        nvmem.seek(offset)
        return nvmem.write(data)


def nvmem_read(path: Path, offset: int, length: int) -> bytes:
    """Read ``length`` bytes from the nvmem file at ``offset``."""
    with path.open("rb", buffering=0) as nvmem:
        nvmem.seek(offset)
        return nvmem.read(length)


@contextmanager
def i2c_configuration_changed(location: UsbLocation, **changes: int) -> Iterator[None]:
    """Run the ``with`` block with the I2C Controller channel configured as ``changes`` says.

    ``changes`` are field names of ``I2cConfiguration`` (``scl_timeout_ms``, ``sda_timeout_ms``,
    ``arbitration_retries``).  No tool writes them, so they are written over the wire with the
    driver unbound; the driver is bound again, finds the new configuration and registers the
    adapter, and the shipped values are written back when the block ends.  The adapter number
    changes with every rebind: find it again inside the block.
    """
    shipped = None  # set once the shipped values are read: only then is there anything to restore
    try:
        # The restore is armed before the first write: a Device that rejects one value halfway
        # through ``configure_i2c``, or a rebind that fails on leaving ``wire_link``, must not
        # leave the changed values for the tests after this one.
        with wire_link(location) as link:
            i2c = find_i2c_controller_channel(link)
            shipped = read_i2c_configuration(link, i2c)
            configure_i2c(link, i2c, **changes)
        yield
    finally:
        if shipped is not None:
            with wire_link(location) as link:
                i2c = find_i2c_controller_channel(link)
                configure_i2c(
                    link,
                    i2c,
                    scl_timeout_ms=shipped.scl_timeout_ms,
                    sda_timeout_ms=shipped.sda_timeout_ms,
                    arbitration_retries=shipped.arbitration_retries,
                )
