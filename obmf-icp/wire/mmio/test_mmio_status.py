# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, MMIO channel: configuration data, MMIO_STATUS and MMIO_CONTROL.

Test spec: TS-WIRE-MMIO-008, 009, 010, 011, 022.

OBMF-ICP 1.0.0 §5.15.1 Table 66 (MMIO_STATUS: bit 0 WINDOW_READY, bit 1 ACCESS_ERROR, bit 2
WINDOW_SIZE_ERROR; MMIO_CONTROL bit 0 CLEAR_STATUS) and §5.15.2 Table 75 (12 bytes of
configuration data).  Writes to the configuration data are buffered until APPLY_CONFIGURATION, and
the `mmio` fixture applies the original maxima again at teardown.
"""

from __future__ import annotations

import struct

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import ERRATA1_HEADER, read_register, write_register
from utils.obmf.configuration import apply_configuration_and_settle
from utils.obmf.messages import Status
from utils.obmf.mmio import (
    ADDRESS_OUT_OF_RANGE,
    CONFIGURATION,
    STATUS_ACCESS_ERROR,
    STATUS_WINDOW_READY,
    STATUS_WINDOW_SIZE_ERROR,
    MmioChannel,
    Transaction,
    clear_status,
    largest_read,
    largest_write,
    long_write,
    read_configuration,
    read_status,
    short_read,
    short_write,
    write_limits,
)
from utils.obmf.registers import disable_channel, read_channel_status
from utils.usb.usb import WireInterface

REQUIRES_R = ("mmio_channel", "mmio_scratch_region")
MAX_SIZE_FIELD = 0xFFFF  # MAX_MMIO_READ_SIZE is 16 bits


# TS-WIRE-MMIO-008  Window configuration fields are read-only  [Mandatory when present]
# Covers: MMIO-024, MMIO-009
# Needs: usb-host
@pytest.mark.requires("mmio_channel")
def test_window_configuration_fields_are_read_only(
    link: WireInterface, mmio: MmioChannel, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled.
    configuration_data = mmio.base + ERRATA1_HEADER.configuration_data

    # Steps
    # 1. Read CONFIG_SIZE of the MMIO channel and the configuration data (Table 75).
    config_size = struct.unpack(
        "<I", read_register(link, mmio.base + ERRATA1_HEADER.config_size, 4)
    )[0]
    before = read_configuration(link, mmio)

    # 2. Write 0xDEAD0000 to MMIO_WINDOW_BASE_ADDRESS (offset 0x04) and 0x10 to MMIO_WINDOW_SIZE
    #    (offset 0x08).  Set APPLY_CONFIGURATION.
    write_register(link, configuration_data + 4, struct.pack("<II", 0xDEAD0000, 0x10))
    apply_configuration_and_settle(link, mmio)

    # 3. Read the configuration data again.
    after = read_configuration(link, mmio)

    # Checks
    check.equal("MMIO-024", config_size, CONFIGURATION.size, "CONFIG_SIZE of the MMIO channel")
    check.equal("MMIO-009", after.window_base, before.window_base, "MMIO_WINDOW_BASE_ADDRESS after")
    check.equal("MMIO-009", after.window_size, before.window_size, "MMIO_WINDOW_SIZE after")
    check.true("MMIO-009", after.window_size != 0, "MMIO_WINDOW_SIZE is not 0")


# TS-WIRE-MMIO-009  Access error is sticky and clears on request  [Mandatory when present]
# Covers: MMIO-010, MMIO-021
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_access_error_is_sticky_and_clears_on_request(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; MMIO_STATUS is clear (fixture `mmio`).
    outside = mmio.window_end  # B + S

    # Steps
    # 1. Read MMIO_STATUS.  Short Read at B + S (Status 0x40), read MMIO_STATUS.  Long Write at
    #    B + S (Status 0x40), read MMIO_STATUS.
    at_start = read_status(link, mmio)
    failed_read = short_read(link, mmio, outside, 1)
    after_read = read_status(link, mmio)
    failed_write = long_write(link, mmio, outside, b"\x01")
    after_write = read_status(link, mmio)

    # 2. Send a successful Short Read at R and a successful Short Write at R, then read
    #    MMIO_STATUS.
    good_read = short_read(link, mmio, scratch, 1)
    good_write = short_write(link, mmio, scratch, b"\x01")
    after_good = read_status(link, mmio)

    # 3. Write MMIO_CONTROL = 0x01 and read MMIO_STATUS.  Short Read at B + S again, read
    #    MMIO_STATUS.
    clear_status(link, mmio)
    after_clear = read_status(link, mmio)
    short_read(link, mmio, outside, 1)
    after_second_failure = read_status(link, mmio)

    # Checks
    check.equal(
        "MMIO-010",
        [failed_read.status, failed_write.status, good_read.status, good_write.status],
        [ADDRESS_OUT_OF_RANGE, ADDRESS_OUT_OF_RANGE, Status.SUCCESS, Status.SUCCESS],
        "Status of the four requests of steps 1 and 2",
    )
    check.equal("MMIO-010", at_start & STATUS_ACCESS_ERROR, 0, "MMIO_STATUS bit 1 at the start")
    check.equal(
        "MMIO-010", after_read & STATUS_ACCESS_ERROR, STATUS_ACCESS_ERROR, "bit 1 after the read"
    )
    check.equal(
        "MMIO-010", after_write & STATUS_ACCESS_ERROR, STATUS_ACCESS_ERROR, "bit 1 after the write"
    )
    check.equal(
        "MMIO-010", after_good & STATUS_ACCESS_ERROR, STATUS_ACCESS_ERROR, "bit 1 after good ones"
    )
    check.equal("MMIO-021", after_clear & STATUS_ACCESS_ERROR, 0, "bit 1 after CLEAR_STATUS")
    check.equal(
        "MMIO-021",
        after_second_failure & STATUS_ACCESS_ERROR,
        STATUS_ACCESS_ERROR,
        "bit 1 after the second failed access",
    )


# TS-WIRE-MMIO-010  Window ready after apply  [Mandatory when present]
# Covers: MMIO-022
# Needs: usb-host
@pytest.mark.requires("mmio_channel")
def test_window_ready_after_apply(link: WireInterface, mmio: MmioChannel, check: Checks) -> None:
    # Setup
    #   An MMIO channel is present and disabled.  The value of MMIO_WINDOW_READY on a disabled
    #   channel is not specified, so it is not read.
    disable_channel(link, mmio)

    # Steps
    # 1. Set CHANNEL_ENABLE and APPLY_CONFIGURATION of the MMIO channel.
    apply_configuration_and_settle(link, mmio, enable=True)

    # 2. Read CHANNEL_STATUS and MMIO_STATUS.
    channel_status = read_channel_status(link, mmio)
    mmio_status = read_status(link, mmio)

    # Checks
    check.true("MMIO-022", channel_status.configuration_valid, "CHANNEL_STATUS CONFIGURATION_VALID")
    check.equal(
        "MMIO-022", mmio_status & STATUS_WINDOW_READY, STATUS_WINDOW_READY, "MMIO_STATUS bit 0"
    )


# TS-WIRE-MMIO-011  Size limits follow the applied configuration  [Mandatory when present]
# Covers: MMIO-019
# Needs: usb-host
@pytest.mark.requires(*REQUIRES_R)
def test_size_limits_follow_the_applied_configuration(
    link: WireInterface, mmio: MmioChannel, scratch: int, check: Checks
) -> None:
    # Setup
    #   An MMIO channel is enabled; R is a region that can be written.  The device accepts
    #   at least 17 bytes before the limits change.
    new_read_limit, new_write_limit = 16, 8
    if largest_read(mmio) < new_read_limit + 1:
        pytest.skip(f"the Device reads at most {largest_read(mmio)} bytes: no 17 to lower from")
    if largest_write(mmio, Transaction.SHORT_WRITE) < new_write_limit + 1:
        pytest.skip("the Device writes fewer than 9 bytes at once: no limit to lower to 8")

    # Steps
    # 1. Write MAX_MMIO_READ_SIZE = 16 and MAX_MMIO_WRITE_SIZE = 8 (offsets 0x00 and 0x02).
    #    Short Read 17 bytes at R before apply.
    write_limits(link, mmio, new_read_limit, new_write_limit)
    before_apply = short_read(link, mmio, scratch, new_read_limit + 1)

    # 2. Set APPLY_CONFIGURATION.  Read CHANNEL_STATUS and the two fields.
    apply_configuration_and_settle(link, mmio)
    channel_status = read_channel_status(link, mmio)
    applied = read_configuration(link, mmio)

    # 3. Short Read 16 and 17 bytes at R.  Short Write 8 and 9 data bytes at R.
    read_16 = short_read(link, mmio, scratch, new_read_limit)
    read_17 = short_read(link, mmio, scratch, new_read_limit + 1)
    write_8 = short_write(link, mmio, scratch, bytes(new_write_limit))
    write_9 = short_write(link, mmio, scratch, bytes(new_write_limit + 1))

    # Checks
    too_big = Status.REQUEST_SIZE_NOT_SUPPORTED
    check.equal("MMIO-019", before_apply.status, Status.SUCCESS, "Status of the read before apply")
    check.true("MMIO-019", channel_status.configuration_valid, "CONFIGURATION_VALID after apply")
    check.equal(
        "MMIO-019",
        (applied.max_read_size, applied.max_write_size),
        (new_read_limit, new_write_limit),
        "MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE after apply",
    )
    check.equal(
        "MMIO-019",
        [read_16.status, read_17.status, write_8.status, write_9.status],
        [Status.SUCCESS, too_big, Status.SUCCESS, too_big],
        "Status of the reads of 16 and 17 bytes and the writes of 8 and 9 bytes",
    )


# TS-WIRE-MMIO-022  Window size error status  [Recommended]
# Covers: MMIO-023
# Needs: usb-host
@pytest.mark.requires("mmio_channel", "mmio_window_size_error")
def test_window_size_error_status(link: WireInterface, mmio: MmioChannel, check: Checks) -> None:
    # Setup
    #   An MMIO channel is enabled, and its window is smaller than the largest 16-bit maximum.
    if mmio.window_size + 1 > MAX_SIZE_FIELD:
        pytest.skip("the window is so large that no 16-bit MAX_MMIO_READ_SIZE exceeds it")

    # Steps
    # 1. Write MAX_MMIO_READ_SIZE = S + 1, set APPLY_CONFIGURATION, read MMIO_STATUS and
    #    CHANNEL_STATUS.  (CHANNEL_STATUS is read as evidence; the case does not check it.)
    write_limits(link, mmio, mmio.window_size + 1, mmio.max_write_size)
    apply_configuration_and_settle(link, mmio)
    status_with_error = read_status(link, mmio)
    channel_status_with_error = read_channel_status(link, mmio)

    # 2. Write the original limits, apply, write MMIO_CONTROL = 0x01, read MMIO_STATUS.
    write_limits(link, mmio, mmio.max_read_size, mmio.max_write_size)
    apply_configuration_and_settle(link, mmio)
    clear_status(link, mmio)
    status_after_clear = read_status(link, mmio)

    # Checks
    check.equal(
        "MMIO-023",
        status_with_error & STATUS_WINDOW_SIZE_ERROR,
        STATUS_WINDOW_SIZE_ERROR,
        f"MMIO_STATUS bit 2 after step 1 (CHANNEL_STATUS: {channel_status_with_error})",
    )
    check.equal(
        "MMIO-023",
        status_after_clear & STATUS_WINDOW_SIZE_ERROR,
        0,
        "MMIO_STATUS bit 2 after step 2",
    )
