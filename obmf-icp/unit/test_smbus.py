# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The SMBus PEC helpers that tests use to build a right and a wrong PEC byte."""

from __future__ import annotations

from utils.smbus import pec, pec_of_read, pec_of_write


def test_the_crc_of_the_standard_check_string() -> None:
    assert pec(b"123456789") == 0xF4  # CRC-8, polynomial 0x07, start 0: the catalogue value


def test_a_frame_followed_by_its_own_pec_checks_to_zero() -> None:
    frame = bytes([0xA0, 0x50, 0x02, 0xCA, 0xFE])
    assert pec(frame + bytes([pec(frame)])) == 0


def test_the_write_pec_covers_the_address_byte_with_w() -> None:
    assert pec_of_write(0x50, bytes([0x50, 0x02, 0xCA, 0xFE])) == pec(
        bytes([0xA0, 0x50, 0x02, 0xCA, 0xFE])
    )


def test_the_read_pec_covers_both_address_bytes() -> None:
    frame = bytes([0xA0, 0x60, 0xA1, 0x03, 0xA1, 0xB2, 0xC3])
    assert pec_of_read(0x50, bytes([0x60]), bytes([0x03, 0xA1, 0xB2, 0xC3])) == pec(frame) == 0xCC
