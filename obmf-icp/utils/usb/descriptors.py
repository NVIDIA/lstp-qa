# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""USB descriptor model and parser for OBMF-ICP (USB class spec 1.0.0, section 5).

The parser works on bytes, so the same code reads the descriptors from libusb (wire runs),
from sysfs ``descriptors`` (driver runs) or from a saved hex dump (inspection runs).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

# Class triple of the OBMF-ICP interface (USB §5.1, offsets 5-7).
OBMF_CLASS = 0xEF
OBMF_SUBCLASS = 0x09
OBMF_PROTOCOL = 0x01
OBMF_CLASS_TRIPLE = (OBMF_CLASS, OBMF_SUBCLASS, OBMF_PROTOCOL)

# Interface string the class asks for (USB §5.1, offset 8).
OBMF_INTERFACE_STRING = "OCP OBMF"


class DescriptorType(IntEnum):
    DEVICE = 0x01
    CONFIGURATION = 0x02
    STRING = 0x03
    INTERFACE = 0x04
    ENDPOINT = 0x05
    CS_INTERFACE = 0x24  # class-specific interface descriptor


# bDescriptorSubtype of the OCP_OBMF_FUNCTIONAL descriptor (USB §5.2).
FUNCTIONAL_SUBTYPE = 0x01

# Descriptor lengths in bytes (USB §5.1 to §5.3).
INTERFACE_DESCRIPTOR_LENGTH = 9
ENDPOINT_DESCRIPTOR_LENGTH = 7
FUNCTIONAL_DESCRIPTOR_LENGTH = 14


class TransferType(IntEnum):
    """bmAttributes bits 1:0 of an endpoint descriptor."""

    CONTROL = 0
    ISOCHRONOUS = 1
    BULK = 2
    INTERRUPT = 3


class Direction(IntEnum):
    """bEndpointAddress bit 7."""

    OUT = 0
    IN = 1


@dataclass(frozen=True)
class DeviceDescriptor:
    b_length: int  # byte 0
    b_descriptor_type: int  # byte 1
    bcd_usb: int  # bytes 2-3
    b_device_class: int  # byte 4
    b_device_sub_class: int  # byte 5
    b_device_protocol: int  # byte 6
    b_num_configurations: int  # byte 17
    raw: bytes


@dataclass(frozen=True)
class InterfaceDescriptor:
    b_length: int  # byte 0
    b_descriptor_type: int  # byte 1
    b_interface_number: int  # byte 2
    b_alternate_setting: int  # byte 3
    b_num_endpoints: int  # byte 4
    b_interface_class: int  # byte 5
    b_interface_sub_class: int  # byte 6
    b_interface_protocol: int  # byte 7
    i_interface: int  # byte 8
    raw: bytes

    @property
    def class_triple(self) -> tuple[int, int, int]:
        """(class, subclass, protocol), bytes 5 to 7."""
        return (self.b_interface_class, self.b_interface_sub_class, self.b_interface_protocol)


@dataclass(frozen=True)
class EndpointDescriptor:
    b_length: int  # byte 0
    b_descriptor_type: int  # byte 1
    b_endpoint_address: int  # byte 2
    bm_attributes: int  # byte 3
    w_max_packet_size: int  # bytes 4-5
    b_interval: int  # byte 6
    raw: bytes

    @property
    def number(self) -> int:
        """bEndpointAddress bits 3:0."""
        return self.b_endpoint_address & 0x0F

    @property
    def direction(self) -> Direction:
        """bEndpointAddress bit 7."""
        return Direction(self.b_endpoint_address >> 7)

    @property
    def transfer_type(self) -> TransferType:
        """bmAttributes bits 1:0."""
        return TransferType(self.bm_attributes & 0x03)


@dataclass(frozen=True)
class FunctionalDescriptor:
    """OCP_OBMF_FUNCTIONAL descriptor (USB §5.2, 14 bytes)."""

    b_length: int  # byte 0
    b_descriptor_type: int  # byte 1
    b_descriptor_subtype: int  # byte 2
    b_multimessage_support: int  # byte 3
    w_max_wr_transfer_size: int  # bytes 4-5
    w_max_rd_transfer_size: int  # bytes 6-7
    w_max_wr_interrupt_size: int  # bytes 8-9
    w_max_rd_interrupt_size: int  # bytes 10-11
    bcd_ocp_obmf_version: int  # bytes 12-13
    raw: bytes


@dataclass(frozen=True)
class InterfaceBlock:
    """One interface descriptor and everything that follows it up to the next interface."""

    interface: InterfaceDescriptor
    all_endpoints: tuple[EndpointDescriptor, ...]
    # every 14-byte CS_INTERFACE descriptor with subtype 0x01 after the interface descriptor,
    # whatever the interface's class triple
    functional: tuple[FunctionalDescriptor, ...]

    def endpoints(
        self, transfer_type: TransferType | None = None, direction: Direction | None = None
    ) -> list[EndpointDescriptor]:
        """Endpoints of this interface; only one kind and/or direction when given."""
        return [
            endpoint
            for endpoint in self.all_endpoints
            if (transfer_type is None or endpoint.transfer_type == transfer_type)
            and (direction is None or endpoint.direction == direction)
        ]


@dataclass(frozen=True)
class ConfigurationDescriptor:
    w_total_length: int
    interfaces: tuple[InterfaceBlock, ...]
    raw: bytes


DEVICE_DESCRIPTOR_LENGTH = 18
CONFIGURATION_HEADER_LENGTH = 9


def _require(raw: bytes, length: int, what: str) -> None:
    if len(raw) < length:
        raise ValueError(f"{what} needs {length} bytes, got {len(raw)}")


def parse_device_descriptor(raw: bytes) -> DeviceDescriptor:
    """Parse the 18-byte device descriptor."""
    _require(raw, DEVICE_DESCRIPTOR_LENGTH, "device descriptor")
    b_length, b_type, bcd_usb, dev_class, dev_sub_class, dev_protocol = struct.unpack_from(
        "<BBHBBB", raw
    )
    return DeviceDescriptor(
        b_length=b_length,
        b_descriptor_type=b_type,
        bcd_usb=bcd_usb,
        b_device_class=dev_class,
        b_device_sub_class=dev_sub_class,
        b_device_protocol=dev_protocol,
        b_num_configurations=raw[17],
        raw=bytes(raw[:DEVICE_DESCRIPTOR_LENGTH]),
    )


def _parse_interface(raw: bytes) -> InterfaceDescriptor:
    _require(raw, INTERFACE_DESCRIPTOR_LENGTH, "interface descriptor")
    return InterfaceDescriptor(*struct.unpack_from("<9B", raw), raw=bytes(raw))


def _parse_endpoint(raw: bytes) -> EndpointDescriptor:
    _require(raw, ENDPOINT_DESCRIPTOR_LENGTH, "endpoint descriptor")
    length, d_type, address, attributes, max_packet, interval = struct.unpack_from("<4BHB", raw)
    return EndpointDescriptor(length, d_type, address, attributes, max_packet, interval, bytes(raw))


def _walk(raw: bytes, start: int, end: int):
    """Yield ``(type, subtype, bytes)`` for each descriptor in ``raw[start:end]``."""
    offset = start
    while offset + 2 <= end:
        length = raw[offset]
        if length < 2 or offset + length > end:
            raise ValueError(f"bad descriptor length {length} at offset {offset}")
        subtype = raw[offset + 2] if length > 2 else -1
        yield raw[offset + 1], subtype, raw[offset : offset + length]
        offset += length


def _is_functional_descriptor(d_type: int, subtype: int, body: bytes) -> bool:
    """Whether a descriptor has the shape of OCP_OBMF_FUNCTIONAL (USB §5.2).

    The shape is what counts, not the class triple of the interface before it: an interface with
    a wrong triple must still be found, so that the requirement on the triple (USB-001) fails
    instead of every test failing to find the interface.  Subtype 0x01 means something else in
    other classes; CDC call management has it too, with 5 bytes, so the length tells them apart.
    """
    return (
        d_type == DescriptorType.CS_INTERFACE
        and subtype == FUNCTIONAL_SUBTYPE
        and len(body) == FUNCTIONAL_DESCRIPTOR_LENGTH
    )


def parse_configuration(raw: bytes) -> ConfigurationDescriptor:
    """Parse a whole configuration descriptor (wTotalLength bytes) into interface blocks."""
    _require(raw, CONFIGURATION_HEADER_LENGTH, "configuration descriptor")
    total = struct.unpack_from("<H", raw, 2)[0]
    _require(raw, total, "configuration descriptor (wTotalLength)")
    blocks: list[tuple[InterfaceDescriptor, list[EndpointDescriptor], list[FunctionalDescriptor]]]
    blocks = []
    for d_type, subtype, body in _walk(raw, raw[0], total):
        if d_type == DescriptorType.INTERFACE:
            blocks.append((_parse_interface(body), [], []))
        elif not blocks:
            continue  # class-specific descriptors before the first interface belong to nobody
        elif d_type == DescriptorType.ENDPOINT:
            blocks[-1][1].append(_parse_endpoint(body))
        elif _is_functional_descriptor(d_type, subtype, body):
            blocks[-1][2].append(parse_functional_descriptor(body))
    return ConfigurationDescriptor(
        w_total_length=total,
        interfaces=tuple(
            InterfaceBlock(interface, tuple(endpoints), tuple(functional))
            for interface, endpoints, functional in blocks
        ),
        raw=bytes(raw[:total]),
    )


def parse_functional_descriptor(raw: bytes) -> FunctionalDescriptor:
    """Parse one 14-byte OCP_OBMF_FUNCTIONAL descriptor."""
    _require(raw, FUNCTIONAL_DESCRIPTOR_LENGTH, "OCP_OBMF_FUNCTIONAL descriptor")
    return FunctionalDescriptor(*struct.unpack_from("<4B5H", raw), raw=bytes(raw))


def decode_string_descriptor(raw: bytes) -> str:
    """Decode a USB string descriptor (UTF-16LE after the 2-byte header)."""
    _require(raw, 2, "string descriptor")
    return raw[2 : raw[0]].decode("utf-16-le")


def obmf_interfaces(config: ConfigurationDescriptor) -> list[InterfaceBlock]:
    """Interface blocks whose class triple is 0xEF / 0x09 / 0x01."""
    return [
        block for block in config.interfaces if block.interface.class_triple == OBMF_CLASS_TRIPLE
    ]


def find_obmf_interface(config: ConfigurationDescriptor) -> InterfaceBlock:
    """The OBMF-ICP interface descriptor that is followed by an OCP_OBMF_FUNCTIONAL descriptor."""
    for block in config.interfaces:
        if block.functional:
            return block
    raise LookupError("no interface descriptor is followed by an OCP_OBMF_FUNCTIONAL descriptor")
