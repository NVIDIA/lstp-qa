# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, security: what the vendor design document says about security (inspections).

Test spec: TS-WIRE-SEC-009, 010.

OBMF-ICP 1.0.0 section 6 does not say how a Device secures itself. These cases check the
documented update path and SPDM binding. Session establishment requires a separate inspection
of a vendor-specific capture from power-on. The security stack declaration, device
attestation, TPM protection and post-quantum rows were withdrawn on 2026-12-08: they are about a
general device, not about OBMF-ICP compliance.  The cases are run for a release or a vendor trial,
not on every merge.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.vendor import VendorDesign


# TS-WIRE-SEC-009  SPDM session for whole-payload protection  [Mandatory when present]
# Covers: SEC-013
# Needs: vendor-doc, usb-capture
# Run: bench
# Gate: Option: Whole-payload encapsulation (the vendor design document says the Device offers it).
def test_spdm_session_for_whole_payload_protection(
    vendor_design: VendorDesign, check: Checks
) -> None:
    # Setup
    #   The Device claims whole-payload encapsulation.
    if not vendor_design.whole_payload_encapsulation():
        pytest.skip("the vendor design document does not claim whole-payload encapsulation")

    # Steps
    # 1. Search the vendor design document for the SPDM binding specification.
    binding = vendor_design.spdm_binding()

    # Checks
    if not binding:
        check.true("SEC-013", False, "the document names the binding specification")
        return

    # The wire host cannot establish a vendor-specific session. A plain OBMF_VER read or
    # seeing SPDM request codes on Bulk OUT cannot prove that a session was established.
    pytest.skip(
        f"SEC-013: inspect a power-on capture with an SPDM host for {binding}; verify successful "
        "session establishment before the first OBMF-ICP message"
    )


# TS-WIRE-SEC-010  Firmware update path  [Recommended]
# Covers: SEC-006
# Needs: vendor-doc
# Run: bench
def test_firmware_update_path_is_stated(vendor_design: VendorDesign, check: Checks):
    # Setup
    #   The vendor datasheet and manufacturing guide are available as the vendor design document.

    # Steps
    # 1. Search the vendor design document for the implementation type and the production update
    #    path.
    statement = vendor_design.update_path()

    # Checks
    # ``("rom" or "firmware", the path or "none")``: ROM-only with no path is a complete answer.
    implementation, path = statement if statement else ("", "")
    check.one_of(
        "SEC-006",
        implementation,
        ("rom", "firmware"),
        "the document states the implementation type",
    )
    check.true("SEC-006", bool(path), "the document names the update path, or states there is none")
