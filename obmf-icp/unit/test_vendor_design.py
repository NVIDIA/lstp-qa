# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The vendor design document questions, and the SPDM recogniser of the whole-payload case."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.obmf.spdm import FINISH, GET_CAPABILITIES, GET_VERSION, KEY_EXCHANGE
from utils.obmf.spdm import session_precedes_first_message
from utils.usb.usb import BulkMessage, Packet
from utils.vendor import VendorDesign

SESSION = (GET_VERSION, GET_CAPABILITIES, KEY_EXCHANGE, FINISH)


def document(tmp_path: Path, text: str) -> VendorDesign:
    path = tmp_path / "vendor.yaml"
    path.write_text(text)
    return VendorDesign(path)


def test_the_security_questions_read_their_keys(tmp_path: Path) -> None:
    design = document(
        tmp_path,
        "channel_prioritisation: round robin\n"
        "firmware_update: {implementation: ROM, path: none}\n"
        "spdm_binding: DSP0287\n"
        "whole_payload_encapsulation: true\n",
    )
    assert design.prioritisation_policy() == "round robin"
    assert design.update_path() == ("rom", "none")
    assert design.spdm_binding() == "DSP0287"
    assert design.whole_payload_encapsulation() is True


def test_a_document_that_says_nothing_answers_none(tmp_path: Path) -> None:
    design = document(tmp_path, "storage_recovery: none\n")
    assert design.prioritisation_policy() is None
    assert design.update_path() is None
    assert design.spdm_binding() is None
    assert design.whole_payload_encapsulation() is False


def test_an_update_path_with_no_path_is_incomplete(tmp_path: Path) -> None:
    assert document(tmp_path, "firmware_update: {implementation: rom}\n").update_path() is None


def capture_of(*messages: bytes) -> SimpleNamespace:
    return SimpleNamespace(
        bulk_out_messages=lambda size: [
            BulkMessage((Packet(data, 0.0),), ended_by_zlp=False) for data in messages
        ]
    )


def spdm(code: int) -> bytes:
    return bytes([0x12, code, 0, 0])


OBMF_READ = bytes([0, 0, 0, 0])  # channel 0, a request


def test_a_session_before_the_first_obmf_message_is_found() -> None:
    capture = capture_of(*(spdm(code) for code in SESSION), OBMF_READ)
    assert session_precedes_first_message(capture)


def test_an_obmf_message_before_the_session_is_complete_fails() -> None:
    capture = capture_of(spdm(GET_VERSION), OBMF_READ, spdm(GET_CAPABILITIES))
    assert not session_precedes_first_message(capture)


def test_a_capture_with_no_obmf_message_fails() -> None:
    assert not session_precedes_first_message(capture_of(*(spdm(code) for code in SESSION)))


@pytest.mark.parametrize("value", ['"false"', '"no"', "1", "[]"])
def test_whole_payload_encapsulation_must_be_a_real_boolean(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValueError, match="whole_payload_encapsulation is true or false"):
        document(tmp_path, f"whole_payload_encapsulation: {value}\n")
