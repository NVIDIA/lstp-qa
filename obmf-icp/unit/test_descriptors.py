# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""USB descriptor parsing and the server hub endpoint policy."""

from __future__ import annotations

import struct

import pytest
from simulator.bench import SimulatorBench
from unit.fake_device import configuration_descriptor, device_descriptor
from utils.checks import Checks
from utils.device_config import SIMULATORS_DIR, load_device_config
from utils.inventory import NOT_REQUIRED
from utils.usb.descriptors import (
    OBMF_CLASS_TRIPLE,
    Direction,
    TransferType,
    decode_string_descriptor,
    find_obmf_interface,
    obmf_interfaces,
    parse_configuration,
    parse_device_descriptor,
)
from utils.usb.usb import Speed, claimed_speeds
from wire.usb import test_descriptors as descriptors


def test_device_descriptor_fields() -> None:
    device = parse_device_descriptor(device_descriptor(0x0200))
    assert (device.bcd_usb, device.b_device_class, device.b_num_configurations) == (0x0200, 0, 1)


def test_configuration_groups_functional_and_endpoints_under_the_interface() -> None:
    block = find_obmf_interface(parse_configuration(configuration_descriptor(mps=8)))
    assert block.interface.class_triple == OBMF_CLASS_TRIPLE
    assert len(block.functional) == 1
    assert block.functional[0].w_max_wr_transfer_size == 1024
    assert [e.b_endpoint_address for e in block.endpoints(TransferType.BULK)] == [0x01, 0x81]
    assert block.endpoints(TransferType.BULK, Direction.IN)[0].w_max_packet_size == 8
    assert block.endpoints(TransferType.INTERRUPT) == []


def test_interrupt_endpoint_is_found_by_type_and_direction() -> None:
    block = find_obmf_interface(parse_configuration(configuration_descriptor(interrupt=True)))
    (endpoint,) = block.endpoints(TransferType.INTERRUPT, Direction.IN)
    assert (endpoint.number, endpoint.b_interval, endpoint.direction) == (3, 10, Direction.IN)
    assert block.endpoints(TransferType.INTERRUPT, Direction.OUT) == []


def test_interrupt_in_meets_the_usb_class_but_not_the_server_hub_policy() -> None:
    path = SIMULATORS_DIR / "simulator_interrupt_in.yaml"
    hub = load_device_config(SIMULATORS_DIR / "simulator_usb_hub.yaml")
    check = Checks()
    with SimulatorBench(path).open() as link:
        descriptors.test_obmf_icp_descriptor_structure(link, check)
        descriptors.test_transfer_size_fields_and_version(link, check)
        check.assert_all()

        descriptors.test_server_hub_endpoint_set(link, hub, check)

    failures = [result for result in check.results if not result.ok]
    assert {result.req for result in failures} == {"USB-040"}
    assert {result.what for result in failures} >= {"bNumEndpoints", "wMaxRdInterruptSize"}


def test_non_hub_does_not_earn_a_pass_for_the_server_hub_policy() -> None:
    path = SIMULATORS_DIR / "simulator_interrupt_in.yaml"
    device = load_device_config(path)
    check = Checks()
    with SimulatorBench(path).open() as link:
        with pytest.raises(pytest.skip.Exception, match=f"^{NOT_REQUIRED}"):
            descriptors.test_server_hub_endpoint_set(link, device, check)
    assert not check.results


def test_other_interfaces_are_not_obmf_interfaces() -> None:
    raw = bytearray(configuration_descriptor())
    raw[9 + 5] = 0x03  # bInterfaceClass of the only interface: HID
    configuration = parse_configuration(bytes(raw))
    assert obmf_interfaces(configuration) == []


def _cdc_function() -> bytes:
    """Two CDC interfaces; the call management descriptor is CS_INTERFACE subtype 0x01, 5 bytes."""
    communication = struct.pack("<9B", 9, 4, 0, 0, 0, 0x02, 0x02, 0x00, 0)
    call_management = struct.pack("<5B", 5, 0x24, 0x01, 0x00, 1)
    data = struct.pack("<9B", 9, 4, 1, 0, 0, 0x0A, 0x00, 0x00, 0)
    return communication + call_management + data


def test_a_class_specific_descriptor_of_another_class_is_not_a_functional_descriptor() -> None:
    # A composite Device with a CDC function ahead of the OBMF-ICP interface.
    obmf = configuration_descriptor()[9:]
    obmf = obmf.replace(bytes([9, 4, 0, 0]), bytes([9, 4, 2, 0]), 1)  # interface number 2
    body = _cdc_function() + obmf
    raw = struct.pack("<BBHBBBBB", 9, 2, 9 + len(body), 3, 1, 0, 0x80, 50) + body

    configuration = parse_configuration(raw)

    cdc, _, obmf_block = configuration.interfaces
    assert cdc.functional == ()
    assert find_obmf_interface(configuration) is obmf_block
    assert obmf_block.functional[0].w_max_wr_transfer_size == 1024


def test_an_interface_with_a_wrong_class_triple_is_found_by_its_functional_descriptor() -> None:
    # USB-001 checks the triple: the lookup must return the block so that it can fail there.
    raw = bytearray(configuration_descriptor())
    raw[9 + 5 : 9 + 8] = bytes([0xFF, 0x00, 0x00])  # class triple of the only interface

    configuration = parse_configuration(bytes(raw))

    block = find_obmf_interface(configuration)
    assert block.interface.class_triple == (0xFF, 0x00, 0x00)
    assert block.functional[0].w_max_wr_transfer_size == 1024
    assert obmf_interfaces(configuration) == []


def test_other_class_specific_descriptors_are_ignored_not_parsed() -> None:
    # Subtype 0x01 with another length, and other subtypes, are not OCP_OBMF_FUNCTIONAL.
    other = struct.pack("<5B", 5, 0x24, 0x02, 0, 0) + struct.pack("<3B", 3, 0x24, 0x01)
    raw = bytearray(configuration_descriptor())
    raw[9 + 9 : 9 + 9] = other  # right after the interface descriptor
    raw[2:4] = struct.pack("<H", len(raw))

    block = find_obmf_interface(parse_configuration(bytes(raw)))

    assert len(block.functional) == 1


def test_truncated_configuration_is_refused() -> None:
    with pytest.raises(ValueError, match="wTotalLength"):
        parse_configuration(configuration_descriptor()[:-3])


def test_zero_length_descriptor_is_refused_not_looped_on() -> None:
    raw = bytearray(configuration_descriptor())
    raw[9] = 0
    with pytest.raises(ValueError, match="bad descriptor length"):
        parse_configuration(bytes(raw))


def test_string_descriptor_is_decoded() -> None:
    assert decode_string_descriptor(b"\x12\x03" + "OCP OBMF".encode("utf-16-le")) == "OCP OBMF"


@pytest.mark.parametrize(
    ("bcd_usb", "speeds"),
    [
        (0x0110, [Speed.FULL]),
        (0x0200, [Speed.FULL, Speed.HIGH]),
        (0x0320, [Speed.HIGH, Speed.SUPER]),
    ],
)
def test_claimed_speeds_follow_bcd_usb(bcd_usb: int, speeds: list[Speed]) -> None:
    assert claimed_speeds(parse_device_descriptor(device_descriptor(bcd_usb))) == speeds
