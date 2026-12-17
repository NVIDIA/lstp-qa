# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Channel 0: distinguish a failed MMIO operation from a rejected request."""

from __future__ import annotations

import pytest
from unit.fake_device import FakeTransport
from utils.checks import Checks
from utils.obmf.defects import (
    long_read_request,
    reserved_mmio_request,
    short_write_without_data,
    truncated_short_read,
    truncated_short_write,
    with_status_bits,
)
from utils.obmf.messages import Status, send_request, short_read, short_write
from utils.obmf.mmio import ADDRESS_OUT_OF_RANGE
from utils.usb.usb import WireInterface
from wire.disc import test_channel0_access


@pytest.mark.parametrize(
    "message, status, header",
    [
        (short_read(0xFFFFFFF0, 16), ADDRESS_OUT_OF_RANGE, b"\x00\x00"),
        (short_write(0xFFFFFFF0, b"A"), ADDRESS_OUT_OF_RANGE, b"\x01\x00"),
        (short_read(0, 0), Status.REQUEST_SIZE_NOT_SUPPORTED, b"\x00\x00"),
        (short_read(0, 0xFFFF), Status.REQUEST_SIZE_NOT_SUPPORTED, b"\x00\x00"),
        (short_write_without_data(0), Status.REQUEST_SIZE_NOT_SUPPORTED, b"\x01\x00"),
    ],
)
def test_failed_short_transaction_returns_only_its_mmio_header(
    link: WireInterface, message: bytes, status: int, header: bytes
) -> None:
    reply = send_request(link, message)
    assert (reply.status, reply.size, reply.payload) == (status, 2, header)


@pytest.mark.parametrize(
    "message, status",
    [
        (with_status_bits(short_read(0, 2), 1), Status.INVALID),
        (reserved_mmio_request(), Status.INVALID),
        (long_read_request(), Status.INVALID),
        (truncated_short_read(), Status.REQUEST_SIZE_NOT_SUPPORTED),
        (truncated_short_write(), Status.REQUEST_SIZE_NOT_SUPPORTED),
    ],
)
def test_generic_refusal_has_no_mmio_header(
    link: WireInterface, message: bytes, status: int
) -> None:
    reply = send_request(link, message)
    assert (reply.status, reply.size, reply.payload) == (status, 0, b"")


@pytest.mark.parametrize(
    "read_reply",
    [
        b"\x00\xc0\x00\x00",  # missing MMIO header
        b"\x00\xc0\x01\x00\x00",  # incomplete header
        b"\x00\xc0\x02\x00\x01\x00",  # Short Write instead of Short Read
        b"\x00\xc0\x02\x00\x00\x01",  # reserved byte set
        b"\x00\xc0\x00\x00\x00\x00",  # Size excludes the header
        b"\x00\xc0\x03\x00\x00\x00A",  # failed read returned data
    ],
)
def test_out_of_range_case_rejects_malformed_error_replies(read_reply: bytes) -> None:
    transport = FakeTransport(mps=64)
    write_reply = b"\x00\xc0\x02\x00\x01\x00"
    version_reply = b"\x00\x80\x04\x00\x00\x00\x00\x01"
    transport.in_packets.extend([read_reply, write_reply, version_reply])
    check = Checks()
    with WireInterface(transport) as link:
        test_channel0_access.test_out_of_range_access(link, check)

    assert len(check.failures()) == 1
    assert "DISC-026" in check.failures()[0]
