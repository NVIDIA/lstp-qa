# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading the vendor design document, for the inspection checks.

The document is a small YAML file that someone fills in from the vendor's design (a person does
the inspection; the file is what the test reads).  Only the questions below are asked:

    interrupt_endpoints:
      0x83: {channel: HUB_GPIO, message: GPIO Interrupt Notify}
    storage_recovery: "how a corrupted manufacturing configuration is recovered"
    serial_line_timeout: "the condition that makes the UART answer a transmit with status 0x40"
    channel_prioritisation: "round robin over the channels, one request each"
    firmware_update: {implementation: rom, path: none}   # or firmware, and the path
    spdm_binding: "DSP0287 over USB"
    whole_payload_encapsulation: true
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class InterruptEndpointEntry:
    """What the design document says about one interrupt endpoint."""

    channel_name: str  # for example "HUB_GPIO"
    message: str  # for example "GPIO Interrupt Notify"


class VendorDesign:
    def __init__(self, path: Path) -> None:
        data = yaml.safe_load(Path(path).read_text()) or {}
        self._interrupt_endpoints = {
            int(address, 0) if isinstance(address, str) else address: InterruptEndpointEntry(
                channel_name=str(entry["channel"]), message=str(entry["message"])
            )
            for address, entry in (data.get("interrupt_endpoints") or {}).items()
        }
        self._storage_recovery = data.get("storage_recovery")
        self._serial_line_timeout = data.get("serial_line_timeout")
        self._channel_prioritisation = data.get("channel_prioritisation")
        self._firmware_update = data.get("firmware_update")
        self._spdm_binding = data.get("spdm_binding")
        encapsulation = data.get("whole_payload_encapsulation", False)
        if not isinstance(encapsulation, bool):
            # bool("false") is True: a quoted value would switch the TS-WIRE-SEC-009 gate on
            raise ValueError(
                f"{path}: whole_payload_encapsulation is true or false, not {encapsulation!r}"
            )
        self._whole_payload_encapsulation = encapsulation

    def interrupt_endpoint_entry(self, endpoint_address: int) -> InterruptEndpointEntry | None:
        """The entry for one interrupt endpoint, or ``None`` when the document has none."""
        return self._interrupt_endpoints.get(endpoint_address)

    def storage_recovery_method(self) -> str | None:
        """How the vendor recovers the flash that holds the manufacturing configuration.

        The text names a method, or states that no flash is used.  ``None`` when the document
        says nothing, which fails CFG-020.
        """
        text = self._storage_recovery
        return str(text).strip() or None if text is not None else None

    def serial_line_timeout_condition(self) -> str | None:
        """The condition under which the Serial channel answers a transmit with status 0x40.

        For example "flow control holds the transmitter for more than the transmit timeout".
        ``None`` when the document says nothing, which fails SER-010.
        """
        text = self._serial_line_timeout
        return str(text).strip() or None if text is not None else None

    def prioritisation_policy(self) -> str | None:
        """The channel prioritisation policy the document states, or the statement that the
        Device has none.  ``None`` when the document says nothing (fails MLTI-006).  Key
        ``channel_prioritisation``."""
        return _text(self._channel_prioritisation)

    def update_path(self) -> tuple[str, str] | None:
        """``("rom" or "firmware", the production update path or "none")``, or ``None`` when the
        document says nothing (SEC-006).  Key ``firmware_update``, with ``implementation`` and
        ``path``."""
        entry = self._firmware_update
        if not isinstance(entry, dict):
            return None
        implementation, path = _text(entry.get("implementation")), _text(entry.get("path"))
        if implementation is None or path is None:
            return None
        return implementation.lower(), path

    def spdm_binding(self) -> str | None:
        """The SPDM binding specification used for whole-payload encapsulation, or ``None``
        (SEC-013).  Key ``spdm_binding``."""
        return _text(self._spdm_binding)

    def whole_payload_encapsulation(self) -> bool:
        """The document says the Device protects the whole OBMF-ICP payload (SPDM secured
        messages).  Key ``whole_payload_encapsulation``; ``False`` when it is absent
        (TS-WIRE-SEC-009 gate)."""
        return self._whole_payload_encapsulation


def _text(value: object) -> str | None:
    """The stripped text of a document entry, or ``None`` when it is absent or blank."""
    return str(value).strip() or None if value is not None else None
