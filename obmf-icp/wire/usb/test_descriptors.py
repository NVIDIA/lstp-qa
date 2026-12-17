# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: the descriptors the Device reports.

Test spec: TS-WIRE-USB-001, 002, 007, 010, 014, 015, 018, 020.

Reference only (no test checks the topology): what the Device under test looks like.

    Host (BMC / HMC)
      |  USB 2.0, upstream port
      v
    +-------------------------------------------------------------------------------+
    | USB hub                                                                       |
    |   Device descriptor: class 0x09 (hub). Standard hub interface, not OBMF-ICP.  |
    |                                                                               |
    |   downstream ports 1..4  -->  ordinary USB devices                            |
    |                                                                               |
    |   internal port          -->  OBMF-ICP node: a USB device of its own          |
    |                               (the Device under test; bridges GPIO, I2C, UART)|
    +-------------------------------------------------------------------------------+

    In sysfs, with the hub on host port 2 and the node on the hub's internal port 5:

        usb1                    root hub
        +-- 1-2                 the USB hub                      bDeviceClass 0x09
            +-- 1-2.5           the OBMF-ICP node                bDeviceClass 0x00
                +-- 1-2.5:1.0   OBMF-ICP interface, class triple 0xEF / 0x09 / 0x01
                                = the value of --usb-path

    ASSUMPTION, to confirm with the hub owners: the class spec requires bDeviceClass 0x00
    on the device that carries the OBMF-ICP interface (requirement USB-004), and a hub has
    class 0x09, so the node cannot share the hub's device descriptor. The node is therefore
    drawn as a separate (embedded) USB device behind the hub. A hub that has several nodes
    shows one interface per node on that one device (TS-WIRE-USB-018).

    What the node reports (USB class spec §5), as the tests read it:

        Device descriptor            18 bytes   bytes 4-6 = 0x00 0x00 0x00 (composite)
        `-- Configuration descriptor  wTotalLength bytes
            `-- Interface descriptor   9 bytes   class 0xEF, subclass 0x09, protocol 0x01
                |                                 iInterface -> string "OCP OBMF"
                |-- OCP_OBMF_FUNCTIONAL 14 bytes  CS_INTERFACE 0x24, subtype 0x01
                |       3       bMultimessageSupport   0x00
                |       4-5     wMaxWrTransferSize     >= 74
                |       6-7     wMaxRdTransferSize     >= 70
                |       8-9     wMaxWrInterruptSize    0 when no Interrupt OUT
                |       10-11   wMaxRdInterruptSize    0 when no Interrupt IN
                |       12-13   bcdOCPOBMFVersion      0x0100
                |-- Endpoint  Bulk OUT                 mandatory
                |-- Endpoint  Bulk IN                  mandatory
                |-- Endpoint  Interrupt IN             optional outside the server hub profile
                `-- Endpoint  Interrupt OUT            optional outside the server hub profile

    Driver run: see driver/usb/test_descriptors.py.

The cases that need equipment are in ``manual/usb/test_descriptors.py``.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.inventory import NOT_REQUIRED
from utils.obmf.channel0 import OBMF_VER, OBMF_VERSION_1_0, read_channel_list, read_register
from utils.obmf.messages import (
    CHANNEL0_MIN_DATA,
    SHORT_READ_RESPONSE_OVERHEAD,
    SHORT_WRITE_OVERHEAD,
)
from utils.usb.descriptors import (
    ENDPOINT_DESCRIPTOR_LENGTH,
    FUNCTIONAL_DESCRIPTOR_LENGTH,
    FUNCTIONAL_SUBTYPE,
    INTERFACE_DESCRIPTOR_LENGTH,
    OBMF_CLASS_TRIPLE,
    OBMF_INTERFACE_STRING,
    DescriptorType,
    Direction,
    TransferType,
    decode_string_descriptor,
    find_obmf_interface,
    obmf_interfaces,
)
from utils.usb.usb import WireInterface
from utils.vendor import VendorDesign

BULK = TransferType.BULK
INTERRUPT = TransferType.INTERRUPT
IN, OUT = Direction.IN, Direction.OUT


# TS-WIRE-USB-001  OBMF-ICP descriptor structure  [Mandatory]
# Covers: USB-001, 002, 004, 005, 006, 007, 009, 010, 021, 022
# Needs: usb-host
def test_obmf_icp_descriptor_structure(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.

    # Steps
    # 1. GET_DESCRIPTOR(Device). Save the 18 bytes.
    descriptor = link.device_descriptor()

    # 2. GET_DESCRIPTOR(Configuration, index 0), read wTotalLength bytes. Save them.
    configuration = link.configuration_descriptors()[0]

    # 3. Find the interface descriptor that is followed by a CS_INTERFACE descriptor with
    #    bDescriptorSubtype 0x01. Parse the endpoint descriptors that follow it.
    block = find_obmf_interface(configuration)
    interface = block.interface
    functional = block.functional[0]
    bulk_out = block.endpoints(BULK, OUT)
    bulk_in = block.endpoints(BULK, IN)
    interrupt = block.endpoints(INTERRUPT)

    # Checks
    check.equal(
        "USB-004",
        (descriptor.b_device_class, descriptor.b_device_sub_class, descriptor.b_device_protocol),
        (0x00, 0x00, 0x00),
        "device class, subclass, protocol (bytes 4-6)",
    )
    check.at_least("USB-004", descriptor.b_num_configurations, 1, "bNumConfigurations (byte 17)")
    check.equal("USB-001", interface.class_triple, OBMF_CLASS_TRIPLE, "interface class triple")
    check.equal(
        "USB-002",
        (interface.b_length, interface.b_descriptor_type, interface.b_alternate_setting),
        (INTERFACE_DESCRIPTOR_LENGTH, DescriptorType.INTERFACE, 0),
        "interface descriptor bLength, bDescriptorType, bAlternateSetting",
    )
    check.one_of("USB-005", interface.b_num_endpoints, (2, 3, 4), "bNumEndpoints (byte 4)")
    check.equal(
        "USB-005",
        interface.b_num_endpoints,
        len(block.endpoints()),
        "bNumEndpoints equals the endpoint descriptors that follow",
    )
    check.equal(
        "USB-022", (len(bulk_out), len(bulk_in)), (1, 1), "number of Bulk OUT and Bulk IN endpoints"
    )
    check.true(
        "USB-022",
        all(endpoint.number != 0 for endpoint in bulk_out + bulk_in),
        "no bulk endpoint uses endpoint number 0",
    )
    check.equal(
        "USB-006",
        [
            (e.b_length, e.b_descriptor_type, e.bm_attributes, e.b_interval)
            for e in bulk_out + bulk_in
        ],
        [(ENDPOINT_DESCRIPTOR_LENGTH, DescriptorType.ENDPOINT, BULK, 0)] * 2,
        "bulk endpoint bLength, bDescriptorType, bmAttributes, bInterval",
    )
    check.equal(
        "USB-007",
        len(interrupt),
        interface.b_num_endpoints - 2,
        "interrupt endpoints are bNumEndpoints minus the 2 bulk endpoints",
    )
    if len(interrupt) == 2:
        check.equal(
            "USB-007",
            {endpoint.direction for endpoint in interrupt},
            {IN, OUT},
            "two interrupt endpoints are one IN and one OUT",
        )
    check.equal(
        "USB-009",
        (functional.b_length, functional.b_descriptor_type, functional.b_descriptor_subtype),
        (FUNCTIONAL_DESCRIPTOR_LENGTH, DescriptorType.CS_INTERFACE, FUNCTIONAL_SUBTYPE),
        "functional descriptor length, type, subtype",
    )
    check.equal("USB-021", len(block.functional), 1, "functional descriptors after the interface")
    check.equal("USB-010", functional.b_multimessage_support, 0x00, "bMultimessageSupport (byte 3)")


# TS-WIRE-USB-002  Transfer size fields and version  [Mandatory]
# Covers: USB-011, 012, 013
# Needs: usb-host
def test_transfer_size_fields_and_version(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.

    # Steps
    # 1. GET_DESCRIPTOR(Configuration, index 0). Save the functional descriptor and the
    #    endpoint list.
    block = link.obmf_interface()
    functional = block.functional[0]
    interrupt_out = block.endpoints(INTERRUPT, OUT)
    interrupt_in = block.endpoints(INTERRUPT, IN)

    # 2. Send a Short Read of 2 bytes at Channel 0 address 0x00 (OBMF_VER). Save the response.
    #    The bytes are kept as well, so that a failure shows them in the order they were sent
    #    (OBMF_VER byte 0 is the minor version, byte 1 the major version: Core Table 64).
    obmf_ver_bytes = read_register(link, OBMF_VER, 2)
    obmf_ver = int.from_bytes(obmf_ver_bytes, "little")
    descriptor_bytes = functional.raw[12:14]

    # Checks
    # Short Write and Short Read response overhead plus the 64 data bytes Channel 0 must take.
    check.at_least(
        "USB-011",
        functional.w_max_wr_transfer_size,
        SHORT_WRITE_OVERHEAD + CHANNEL0_MIN_DATA,
        "wMaxWrTransferSize (bytes 4-5), expected 74",
    )
    check.at_least(
        "USB-011",
        functional.w_max_rd_transfer_size,
        SHORT_READ_RESPONSE_OVERHEAD + CHANNEL0_MIN_DATA,
        "wMaxRdTransferSize (bytes 6-7), expected 70",
    )
    if not interrupt_out:
        check.equal(
            "USB-012",
            functional.w_max_wr_interrupt_size,
            0,
            "wMaxWrInterruptSize without Interrupt OUT",
        )
    if not interrupt_in:
        check.equal(
            "USB-012",
            functional.w_max_rd_interrupt_size,
            0,
            "wMaxRdInterruptSize without Interrupt IN",
        )
    check.equal(
        "USB-013",
        functional.bcd_ocp_obmf_version,
        obmf_ver,
        f"bcdOCPOBMFVersion (bytes {descriptor_bytes.hex(' ')}) equals OBMF_VER "
        f"(bytes {obmf_ver_bytes.hex(' ')})",
    )
    check.equal(
        "USB-013",
        obmf_ver,
        OBMF_VERSION_1_0,
        f"OBMF_VER of OBMF-ICP 1.0 (bytes {obmf_ver_bytes.hex(' ')}, expected 00 01)",
    )


# TS-WIRE-USB-020  Server hub endpoint set  [Mandatory when present]
# Covers: USB-040
# Needs: usb-host
# Gate: USB Hub for Servers profile.
def test_server_hub_endpoint_set(link: WireInterface, device: DeviceConfig, check: Checks) -> None:
    # Setup
    if not device.usb_hub:
        pytest.skip(f"{NOT_REQUIRED}: the Device is outside the USB Hub for Servers profile")

    # Steps
    # 1. GET_DESCRIPTOR(Configuration, index 0). Read the OBMF-ICP interface and its descriptors.
    block = link.obmf_interface()
    functional = block.functional[0]
    endpoints = sorted(
        f"{endpoint.transfer_type.name} {endpoint.direction.name}" for endpoint in block.endpoints()
    )

    # Checks
    check.equal("USB-040", block.interface.b_num_endpoints, 2, "bNumEndpoints")
    check.equal("USB-040", endpoints, ["BULK IN", "BULK OUT"], "server hub endpoints")
    check.equal("USB-040", functional.w_max_wr_interrupt_size, 0, "wMaxWrInterruptSize")
    check.equal("USB-040", functional.w_max_rd_interrupt_size, 0, "wMaxRdInterruptSize")


# TS-WIRE-USB-007  One interface for one node  [Mandatory when present]
# Covers: USB-003
# Needs: usb-host
# Gate: the Device implements one OBMF-ICP node.
@pytest.mark.requires("one_node")
def test_one_interface_for_one_node(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   The Device implements one OBMF-ICP node (gate `one_node`).

    # Steps
    # 1. GET_DESCRIPTOR(Configuration) for every configuration the Device reports.
    configurations = link.configuration_descriptors()

    # 2. Count the interface descriptors with the class triple 0xEF, 0x09, 0x01.
    counts = [len(obmf_interfaces(configuration)) for configuration in configurations]

    # Checks
    check.equal(
        "USB-003", counts, [1] * len(configurations), "OBMF-ICP interfaces in each configuration"
    )


# TS-WIRE-USB-018  One interface for each node  [Mandatory when present]
# Covers: USB-039
# Needs: usb-host, vendor-doc (the node count is kept in the device config, fixture `device`)
# Gate: the Device implements several OBMF-ICP nodes.
@pytest.mark.requires("several_nodes")
def test_one_interface_for_each_node(
    link: WireInterface, device: DeviceConfig, check: Checks
) -> None:
    # Setup
    #   A Device that implements more than one OBMF-ICP node (gate `several_nodes`).

    # Steps
    # 1. GET_DESCRIPTOR(Configuration, index 0).
    configuration = link.configuration_descriptors()[0]

    # 2. Count the interface descriptors with the class triple 0xEF, 0x09, 0x01.
    #    Count the bulk endpoints of each.
    blocks = obmf_interfaces(configuration)
    bulk_endpoints = [block.endpoints(BULK) for block in blocks]

    # Checks
    check.equal("USB-039", len(blocks), device.nodes, "OBMF-ICP interfaces against nodes")
    check.true(
        "USB-039",
        all(len(endpoints) == 2 for endpoints in bulk_endpoints),
        "each interface has one Bulk IN and one Bulk OUT endpoint",
    )
    addresses = [e.b_endpoint_address for endpoints in bulk_endpoints for e in endpoints]
    check.equal("USB-039", len(set(addresses)), len(addresses), "no endpoint is shared")


# TS-WIRE-USB-010  Interrupt endpoints are justified in the design  [Mandatory when present]
# Covers: USB-008
# Needs: usb-host, vendor-doc
# Gate: the Device has an interrupt endpoint.
# Inspection of the vendor design document.
@pytest.mark.requires("interrupt_endpoint")
def test_interrupt_endpoints_are_justified_in_the_design(
    link: WireInterface, vendor_design: VendorDesign, check: Checks
) -> None:
    # Setup
    #   The vendor design document and the Channel 0 channel list are available.

    # Steps
    # 1. Dump the descriptors and read the Channel 0 channel list.
    block = link.obmf_interface()
    channel_names = {channel.name for channel in read_channel_list(link)}

    # 2. Find each interrupt endpoint in the vendor design document.
    entries = {
        endpoint.b_endpoint_address: vendor_design.interrupt_endpoint_entry(
            endpoint.b_endpoint_address
        )
        for endpoint in block.endpoints(INTERRUPT)
    }

    # Checks
    for address, entry in entries.items():
        check.true("USB-008", entry is not None, f"endpoint {address:#04x} has an entry")
        if entry is not None:
            check.true(
                "USB-008",
                entry.channel_name in channel_names and bool(entry.message),
                f"endpoint {address:#04x} names its channel and message",
            )


# TS-WIRE-USB-014  Interrupt packet size recommendation  [Recommended]
# Covers: USB-026
# Needs: usb-host
# Gate: the Device has an interrupt endpoint.
@pytest.mark.requires("interrupt_endpoint")
def test_interrupt_packet_size_recommendation(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.
    #   The Device has at least one interrupt endpoint (gate `interrupt_endpoint`).

    # Steps
    # 1. GET_DESCRIPTOR(Configuration, index 0). Read bytes 4-5 of each interrupt endpoint.
    endpoints = link.obmf_interface().endpoints(INTERRUPT)

    # Checks
    for endpoint in endpoints:
        check.at_most(
            "USB-026",
            endpoint.w_max_packet_size,
            64,
            f"wMaxPacketSize of endpoint {endpoint.b_endpoint_address:#04x}",
        )


# TS-WIRE-USB-015  Interface string  [Recommended]
# Covers: USB-020
# Needs: usb-host
def test_interface_string(link: WireInterface, check: Checks) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   No OBMF-ICP request is sent.

    # Steps
    # 1. Read byte 8 (iInterface) of the interface descriptor.
    index = link.obmf_interface().interface.i_interface

    # 2. GET_DESCRIPTOR(String, that index, LANGID 0x0409).
    raw = link.string_descriptor(index, lang_id=0x0409)

    # Checks
    check.true("USB-020", index != 0, "iInterface is not 0")
    check.equal("USB-020", len(raw), 2 + 2 * len(OBMF_INTERFACE_STRING), "string descriptor length")
    check.equal(
        "USB-020", decode_string_descriptor(raw), OBMF_INTERFACE_STRING, "interface string text"
    )
