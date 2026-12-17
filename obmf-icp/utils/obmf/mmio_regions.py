# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Where a span of the MMIO window may be read, by the regions of the device config."""

from __future__ import annotations

from collections.abc import Iterable

from utils.device_config import MmioRegion


def inside_one_region(regions: Iterable[MmioRegion], address: int, length: int) -> bool:
    """True when the ``length`` bytes at ``address`` lie within a single one of ``regions``.

    Pass ``MmioSettings.readable_regions`` to ask whether a span can be read back and compared:
    a write-only, volatile or privileged region is not in that list.
    """
    return any(
        region.address <= address and address + length <= region.address + region.size
        for region in regions
    )
