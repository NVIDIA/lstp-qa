# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, MMIO channel: the Setup that every MMIO test case shares.

The test cases start from one Setup: "An MMIO channel is enabled with a valid applied
configuration.  B, S, MAX_MMIO_READ_SIZE and MAX_MMIO_WRITE_SIZE are read from its configuration
data (Table 75).  R is the start of the first read/write region listed in the device config, at
least 512 bytes long."  Three fixtures give a test that:

    mmio_config   what the device config says about the window: its regions, whether the part
                  implements MMIO_WINDOW_SIZE_ERROR, and the trigger of a Device-initiated
                  request (``MmioSettings``)
    mmio          the enabled MMIO channel with B, S and the two maxima as the Device reports them
                  (``MmioChannel``); MMIO_STATUS is cleared, and at teardown the maxima are
                  applied again as they were and the status cleared
    scratch       R, an address that the test may write and read back

A case that writes is marked ``@pytest.mark.requires("mmio_scratch_region")``; it skips when the
device config lists regions and none of them is read/write.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from utils.device_config import DeviceConfig, MmioSettings
from utils.obmf.configuration import apply_configuration_and_settle, request_error_clear
from utils.obmf.mmio import MmioChannel, clear_status, find_mmio_channel, write_limits
from utils.usb.usb import WireInterface


@pytest.fixture
def mmio_config(device: DeviceConfig) -> MmioSettings:
    """What the device config says about the MMIO window.  Skips when it has no MMIO channel."""
    if device.mmio is None:
        pytest.skip("the device config lists no MMIO channel")
    return device.mmio


@pytest.fixture
def mmio(
    link: WireInterface, default_configuration: None, mmio_config: MmioSettings
) -> Iterator[MmioChannel]:
    """The MMIO channel, enabled, with MMIO_STATUS clear (see Setup).

    At teardown the two maxima are written and applied as they were, and the status and the error
    flag are cleared: a test that lowered the limits, or that ended on a failed access, must not
    leave that for the next one.
    """
    try:
        channel = find_mmio_channel(link)
    except LookupError:
        pytest.skip("the Device lists no MMIO channel")
    clear_status(link, channel)
    yield channel
    write_limits(link, channel, channel.max_read_size, channel.max_write_size)
    apply_configuration_and_settle(link, channel)
    request_error_clear(link, channel)
    clear_status(link, channel)


@pytest.fixture
def scratch(mmio_config: MmioSettings) -> int:
    """R: the start of the first read/write region of at least 512 bytes (the window base when
    the device config lists no regions).  Tests that use it carry the ``mmio_scratch_region``
    requirement, which skips them when there is none."""
    assert mmio_config.scratch_address is not None, "mark the test mmio_scratch_region"
    return mmio_config.scratch_address


@pytest.fixture
def readable_address(mmio_config: MmioSettings) -> int:
    """The start of the first stable readable region: where a case that only reads may read.
    It is R on a flat window.  Tests that use it carry the ``mmio_readable_region`` requirement."""
    assert mmio_config.readable_regions, "mark the test mmio_readable_region"
    return mmio_config.readable_regions[0].address
