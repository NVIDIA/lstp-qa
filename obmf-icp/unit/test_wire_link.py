# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``wire_link`` unbinds the driver only when it can claim the interface afterwards."""

from __future__ import annotations

import pytest
from utils import driver
from utils.usb.usb import UsbError, UsbLocation

LOCATION = UsbLocation(bus=1, ports=(2,), sysfs_name="1-2:1.2")


class RecordingSysfs:
    def __init__(self) -> None:
        self.events: list[str] = []

    def bound_driver(self, location: UsbLocation) -> str:
        return "obmf"

    def unbind(self, location: UsbLocation) -> None:
        self.events.append("unbind")

    def bind(self, location: UsbLocation) -> None:
        self.events.append("bind")


def test_a_transport_that_cannot_be_built_leaves_the_driver_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def pyusb_is_missing(location: UsbLocation, **keywords: object) -> None:
        raise UsbError("pyusb is not installed (pip install pyusb)")

    monkeypatch.setattr(driver, "LibusbTransport", pyusb_is_missing)
    sysfs = RecordingSysfs()

    with pytest.raises(UsbError, match="pyusb is not installed"):
        with driver.wire_link(LOCATION, sysfs):  # type: ignore[arg-type]
            pytest.fail("the block must not run without a transport")

    assert sysfs.events == []  # never unbound, so nothing to bind again
