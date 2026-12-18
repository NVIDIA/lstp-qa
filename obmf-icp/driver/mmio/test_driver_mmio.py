# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, MMIO channel: what the Linux driver does with a channel that carries a window.

Test spec: TS-DRV-MMIO-001, 002, 003, covering MMIO-034, 035 and 036 (Host driver rows, program
proposals of 2026-12-03).

OBMF-ICP 1.0.0 §5.3.  ``obmf_mmio.ko`` exposes the window of the MMIO channel as
``/dev/obmf-mmioN``.  The first case checks that the driver sends the channel nothing until
someone reads or writes the window; the other two check that every access to the window is one
Short Read or Short Write on the wire, and nothing else.
"""

from __future__ import annotations

import struct

import pytest
from utils.checks import Checks
from utils.device_config import MmioSettings
from utils.driver import channel_layout, host_requests, rebind_driver
from utils.linux.mmio_window import MmioWindow
from utils.obmf.channel0 import ChannelType
from utils.obmf.messages import Message
from utils.obmf.mmio import MMIO_HEADER_SIZE, Transaction, known_bytes
from utils.usb.usb import UsbCapture, UsbLocation

SHORT_READ_BODY = struct.Struct("<IH")  # address, Read Length
SHORT_ADDRESS_SIZE = 4


def requests_to(capture: UsbCapture, channel_number: int) -> list[Message]:
    """The requests the Host sent to the channel, in order."""
    return [m for m in host_requests(capture) if m.channel == channel_number]


# TS-DRV-MMIO-001  Host leaves an MMIO channel alone at bind  [Mandatory when present]
# Covers: MMIO-034
# Needs: linux-driver, usb-capture
# Gate: Host driver: MMIO channel.
@pytest.mark.usefixtures("mmio_enabled")
def test_driver_leaves_an_mmio_channel_alone(
    bound_location: UsbLocation, usb_capture: UsbCapture, mmio_config: MmioSettings, check: Checks
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface (fixture `bound_location`).
    #   The device config lists an MMIO channel, and it is enabled (fixture `mmio_enabled`):
    #   a Device that boots with it disabled shows the driver no MMIO channel to leave alone.

    with usb_capture as capture:
        # Steps
        # 1. Unbind the driver and bind it again, so that it runs discovery afresh.
        rebind_driver(bound_location)

    # 2. From the capture, find the MMIO channel in the channel list the driver read, and list
    #    every request the Host sent to it.
    mmio_channels = [c for c in channel_layout(capture) if c.type == ChannelType.MMIO]
    assert mmio_channels, "the driver's discovery did not list an MMIO channel"
    sent_to_window = requests_to(capture, mmio_channels[0].number)

    # Checks
    check.equal(
        "MMIO-034",
        len(sent_to_window),
        0,
        "requests the driver sent to the MMIO channel itself (its registers are read through "
        "Channel 0; a request to the channel is an access to the window)",
    )


# TS-DRV-MMIO-002  Linux read of the window is one Short Read  [Recommended]
# Covers: MMIO-035
# Needs: linux-driver, usb-capture
# Gate: Host driver: MMIO channel.
def test_linux_read_of_the_window_is_one_short_read(
    bound_location: UsbLocation,
    usb_capture: UsbCapture,
    mmio_window: MmioWindow,
    mmio_channel_number: int,
    mmio_config: MmioSettings,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface and has registered the MMIO window
    #   (fixture `mmio_window`).  The number of the MMIO channel is the one the driver gives its
    #   function device (sysfs attribute `channel`).
    length, offset = 16, 8

    with usb_capture as capture:
        # Steps
        # 1. Through the driver, read 16 bytes at offset 8 of the window.
        data = mmio_window.read(offset, length)

    # 2. From the capture, list every request the Host sent to the MMIO channel.
    sent = requests_to(capture, mmio_channel_number)
    assert sent, f"the read put no request on the wire for channel {mmio_channel_number}"
    address, read_length = SHORT_READ_BODY.unpack_from(sent[0].payload, MMIO_HEADER_SIZE)

    # Checks
    check.equal("MMIO-035", len(data), length, "bytes the read returned")
    check.equal("MMIO-035", len(sent), 1, "requests the Host sent for one read")
    check.equal("MMIO-035", sent[0].payload[0] & 0x07, Transaction.SHORT_READ, "transaction")
    check.equal("MMIO-035", address, mmio_config.window_base + offset, "address of the read")
    check.equal("MMIO-035", read_length, length, "Read Length of the read")


# TS-DRV-MMIO-003  Linux write of the window is one Short Write  [Recommended]
# Covers: MMIO-036
# Needs: linux-driver, usb-capture
# Gate: Host driver: MMIO channel.
def test_linux_write_of_the_window_is_one_short_write(
    bound_location: UsbLocation,
    usb_capture: UsbCapture,
    mmio_window: MmioWindow,
    mmio_channel_number: int,
    mmio_config: MmioSettings,
    check: Checks,
) -> None:
    # Setup
    #   The OBMF-ICP driver is bound to the interface and has registered the MMIO window.  The
    #   number of the MMIO channel is the one the driver gives its function device.
    #   R is a region that can be written: the device config lists one, or the window is flat.
    scratch = mmio_config.scratch_address
    if scratch is None:
        pytest.skip("no read/write region of at least 512 bytes in the device config")
    offset, data = scratch - mmio_config.window_base + 4, known_bytes(12)

    with usb_capture as capture:
        # Steps
        # 1. Through the driver, write 12 known bytes at offset R - B + 4 of the window.
        mmio_window.write(offset, data)

    # 2. From the capture, list every request the Host sent to the MMIO channel.
    sent = requests_to(capture, mmio_channel_number)
    assert sent, f"the write put no request on the wire for channel {mmio_channel_number}"
    first = sent[0]
    (address,) = struct.unpack_from("<I", first.payload, MMIO_HEADER_SIZE)
    written = first.payload[MMIO_HEADER_SIZE + SHORT_ADDRESS_SIZE :]

    # 3. Through the driver, read the same 12 bytes back.
    read_back = mmio_window.read(offset, len(data))

    # Checks
    check.equal("MMIO-036", len(sent), 1, "requests the Host sent for one write")
    check.equal("MMIO-036", first.payload[0] & 0x07, Transaction.SHORT_WRITE, "transaction")
    check.equal("MMIO-036", address, mmio_config.window_base + offset, "address of the write")
    check.equal("MMIO-036", written, data, "data bytes of the write (Size - 6 of them)")
    check.equal("MMIO-036", read_back, data, "bytes read back through the driver")
