# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which MMIO regions a Host at its normal privilege may use: the readable ones and R."""

from __future__ import annotations

from utils.device_config import MmioRegion, MmioSettings

WINDOW = 0x2000


def settings(*regions: MmioRegion) -> MmioSettings:
    return MmioSettings(window_base=WINDOW, window_size=0x4000, regions=regions)


def test_a_privileged_region_is_not_the_scratch_address() -> None:
    privileged = MmioRegion("fuses", WINDOW, 4096, "rw", privileged=True)
    ordinary = MmioRegion("scratch", WINDOW + 0x1000, 1024, "rw")

    assert settings(privileged, ordinary).scratch_address == WINDOW + 0x1000


def test_a_region_that_changes_by_itself_is_not_the_scratch_address() -> None:
    volatile = MmioRegion("counters", WINDOW, 4096, "rw", stable=False)
    ordinary = MmioRegion("scratch", WINDOW + 0x1000, 1024, "rw")

    assert settings(volatile, ordinary).scratch_address == WINDOW + 0x1000


def test_with_only_privileged_read_write_regions_there_is_no_scratch_address() -> None:
    privileged = MmioRegion("fuses", WINDOW, 4096, "rw", privileged=True)

    assert settings(privileged).scratch_address is None


def test_a_privileged_region_is_not_readable_at_normal_privilege() -> None:
    privileged = MmioRegion("fuses", WINDOW, 16, "r", privileged=True)
    ordinary = MmioRegion("otp", WINDOW + 0x1000, 64, "r")

    assert [region.name for region in settings(privileged, ordinary).readable_regions] == ["otp"]
