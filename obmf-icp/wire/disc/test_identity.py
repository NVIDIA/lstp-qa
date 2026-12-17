# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: what Channel 0 says the Device is (vendor, device, name, vendor region).

Test spec: TS-WIRE-DISC-005, 006, 007, 008, 009, 010, 037, 043.

The expected values come from the product definition, which is the device config of the run
(`--device`, `devices/<name>.yaml`): `name`, `pci_sig_vendor_id`, `vendor_region`.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.channel0 import read_register, vendor_offset_for_write, write_register
from utils.obmf.discovery import (
    DEVICE_NAME_SIZE,
    apply_channel0_configuration,
    nul_padded_utf8_problem,
    pad_device_name,
    power_cycle,
    read_device_id,
    read_device_name,
    read_vendor_id,
    text_of,
    vendor_region_offset,
    write_device_name,
)
from utils.obmf.messages import byte_pattern
from utils.obmf.reset_kinds import skip_when_power_cycle_was_left_out
from utils.stimulus import PowerSwitch
from utils.usb.usb import WireInterface

WRITTEN_NAME = b"OBMF-QA-NAME"
ALL_A = b"A" * DEVICE_NAME_SIZE  # 32 bytes without a terminator
VENDOR_REGION_TEST_BYTES = 64


# TS-WIRE-DISC-005  VENDOR_ID and DEVICE_ID are stable  [Mandatory]
# Covers: DISC-005
# Needs: usb-host, power-cycle (for step 3; steps 1 and 2 run without it)
def test_vendor_and_device_id_are_stable(
    link: WireInterface, optional_power_switch: PowerSwitch | None, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Read VENDOR_ID and DEVICE_ID. Save both.
    ids = {"at start": (read_vendor_id(link), read_device_id(link))}

    # 2. Reset the USB port, wait for enumeration and read both again.
    link.reset_port()
    ids["after a USB bus reset"] = (read_vendor_id(link), read_device_id(link))

    # 3. Power-cycle the Device, wait for enumeration and read both again.  A bench with no power
    #    switch leaves this step out; the test is skipped after its checks.
    if optional_power_switch is not None:
        power_cycle(link, optional_power_switch)
        ids["after a power cycle"] = (read_vendor_id(link), read_device_id(link))

    # Checks
    vendor_ids = {when: vendor for when, (vendor, _) in ids.items()}
    device_ids = {when: device for when, (_, device) in ids.items()}
    check.equal("DISC-005", len(set(vendor_ids.values())), 1, f"VENDOR_ID reads {vendor_ids}")
    check.equal("DISC-005", len(set(device_ids.values())), 1, f"DEVICE_ID reads {device_ids}")
    skip_when_power_cycle_was_left_out(optional_power_switch)


# TS-WIRE-DISC-006  VENDOR_ID matches the product definition  [Mandatory]
# Covers: DISC-027
# Needs: usb-host
@pytest.mark.requires("pci_sig_vendor_id")
def test_vendor_id_matches_the_product_definition(
    link: WireInterface, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   The device config states pci_sig_vendor_id: the vendor's PCI-SIG Vendor ID, or 0xFFFF
    #   when the vendor has none (the gate fixture skips the test when it does not).

    # Steps
    # 1. Send Channel 0 Short Read at address 0x02, Read Length 2. Save the response.
    vendor_id = read_vendor_id(link)

    # Checks
    check.equal(
        "DISC-027",
        f"{vendor_id:#06x}",
        f"{device.pci_sig_vendor_id:#06x}",
        "VENDOR_ID against pci_sig_vendor_id of the device config",
    )


# TS-WIRE-DISC-007  Device name is NUL-padded UTF-8  [Mandatory]
# Covers: DISC-006
# Needs: usb-host
def test_device_name_is_nul_padded_utf8(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).

    # Steps
    # 1. Send Channel 0 Short Read at address 0x06, Read Length 32. Save the response.
    name = read_device_name(link)

    # Checks
    check.equal("DISC-006", len(name), DEVICE_NAME_SIZE, "length of OBMF_DEVICE_NAME")
    check.equal("DISC-006", nul_padded_utf8_problem(name), "", "format of OBMF_DEVICE_NAME")
    check.equal("DISC-006", name[-1], 0x00, "byte 31 (address 0x25)")


# TS-WIRE-DISC-008  Device name matches the product definition  [Mandatory]
# Covers: DISC-028
# Needs: usb-host, power-cycle
def test_device_name_matches_the_product_definition(
    link: WireInterface, power_switch: PowerSwitch, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   The device config states name. No write to OBMF_DEVICE_NAME is made in this test.

    # Steps
    # 1. Power-cycle the Device and wait for enumeration.
    power_cycle(link, power_switch)

    # 2. Send Channel 0 Short Read at address 0x06, Read Length 32. Save the response.
    name = read_device_name(link)

    # Checks
    # Since Errata 1 issue 7 the name is writable, so it is only meaningful after power-up.
    check.equal("DISC-028", text_of(name), device.name, "OBMF_DEVICE_NAME after power-up")


# TS-WIRE-DISC-009  Device name write and read-back  [Mandatory]
# Covers: DISC-029, 030
# Needs: usb-host
def test_device_name_write_and_read_back(link: WireInterface, check: Checks) -> None:
    # Setup
    #   MANUF_PERSIST_ON_APPLY is 0. The original 32 bytes are saved and written back at the end.
    original = read_device_name(link)

    try:
        # Steps
        # 1. Write OBMF-QA-NAME, padded with 0x00 to 32 bytes, at 0x06. Apply it (CONFIG_CONTROL
        #    bit 2 = 1, which reads 0 at once, then a short wait). Read 32 bytes at 0x06.
        write_device_name(link, pad_device_name(WRITTEN_NAME))
        apply_channel0_configuration(link)
        read_back = read_device_name(link)

        # 2. Write 32 bytes of 0x41 at 0x06. Apply it. Read 32 bytes at 0x06.
        write_device_name(link, ALL_A)
        apply_channel0_configuration(link)
        read_back_without_terminator = read_device_name(link)
    finally:
        write_device_name(link, original)
        apply_channel0_configuration(link)

    # Checks
    check.equal(
        "DISC-029", read_back, pad_device_name(WRITTEN_NAME), "name read back after the apply"
    )
    # A name of 32 non-zero bytes is cut to 31 and terminated (Table 64).
    check.equal("DISC-030", read_back_without_terminator, ALL_A[:-1] + b"\0", "32 bytes of 0x41")


# TS-WIRE-DISC-010  Device name after power cycle  [Mandatory]
# Covers: DISC-031
# Needs: usb-host, power-cycle
def test_device_name_after_power_cycle(
    link: WireInterface, power_switch: PowerSwitch, check: Checks
) -> None:
    # Setup
    #   MANUF_PERSIST_ON_APPLY is 0.

    # Steps
    # 1. Read 32 bytes at 0x06 and keep them.
    name_before = read_device_name(link)

    # 2. Write OBMF-QA-NAME at 0x06 and apply it.
    write_device_name(link, pad_device_name(WRITTEN_NAME))
    apply_channel0_configuration(link)

    # 3. Power-cycle the Device, wait for enumeration and read 32 bytes at 0x06.
    power_cycle(link, power_switch)
    name_after = read_device_name(link)

    # Checks
    # An applied name that was not persisted is gone after the power cycle.
    check.equal("DISC-031", name_after, name_before, "OBMF_DEVICE_NAME after the power cycle")


# TS-WIRE-DISC-037  Vendor configuration offset  [Mandatory when present]
# Covers: DISC-042
# Needs: usb-host
@pytest.mark.requires("no_vendor_region")
def test_vendor_configuration_offset(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The device config says the Device has no vendor-defined configuration region.

    # Steps
    # 1. Read VENDOR_CONFIGURATION_OFFSET (4 bytes).
    offset = vendor_region_offset(link)

    # Checks
    check.equal("DISC-042", offset, 0, "VENDOR_CONFIGURATION_OFFSET")


# TS-WIRE-DISC-043  Vendor configuration region holds what is written  [Recommended]
# Covers: DISC-060
# Needs: usb-host
# Gate: the device config says the Device has a vendor-defined configuration region.
@pytest.mark.requires("vendor_region")
def test_vendor_configuration_region_holds_what_is_written(
    link: WireInterface, check: Checks
) -> None:
    # Setup
    #   The device config says the Device has a vendor region, so the offset is not 0.
    #   The test treats the start of the region as a generic register and puts it back.
    offset = vendor_offset_for_write(link, VENDOR_REGION_TEST_BYTES)
    check.true("DISC-060", offset != 0, "VENDOR_CONFIGURATION_OFFSET is not 0")
    if offset == 0:
        return  # address 0 is not the vendor region; there is nothing to write

    # Steps
    # 1. Read 64 bytes at the vendor region. Keep them as V0.
    original = read_register(link, offset, VENDOR_REGION_TEST_BYTES)

    # 2. Write a 64-byte pattern there. Read the 64 bytes back.
    pattern = byte_pattern(VENDOR_REGION_TEST_BYTES)
    try:
        write_register(link, offset, pattern)
        read_back = read_register(link, offset, VENDOR_REGION_TEST_BYTES)

    # 3. Write V0 back. Read the 64 bytes again.
    finally:
        write_register(link, offset, original)
    after_restore = read_register(link, offset, VENDOR_REGION_TEST_BYTES)

    # Checks
    check.equal("DISC-060", read_back, pattern, "vendor region read back after the write")
    check.equal("DISC-060", after_restore, original, "vendor region after V0 is written back")
