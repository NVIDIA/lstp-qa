# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: what the vendor documents say about the configuration storage.

Test spec: TS-WIRE-CFG-038 (requirement CFG-020).  An inspection: a person fills in the vendor
design document (``--vendor-doc``, see ``utils/vendor.py``); the test reads it.  Skips when no
document is given.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.vendor import VendorDesign


# TS-WIRE-CFG-038  Storage recovery method  [Mandatory when present]
# Covers: CFG-020
# Needs: vendor-doc
# Gate: the Device has manufacturing mode.
# Inspection of the vendor design document. Flash means any flash, external SPI or on-chip.
@pytest.mark.requires("manufacturing_mode")
def test_storage_recovery_method(vendor_design: VendorDesign, check: Checks) -> None:
    # Setup
    #   The vendor design document and the datasheet of the part are available.

    # Steps
    # 1. Find where the Device stores its manufacturing configuration.
    # 2. Find the recovery method for that storage in the vendor documents.
    method = vendor_design.storage_recovery_method()

    # Checks
    check.true(
        "CFG-020",
        method is not None,
        "the vendor document names a recovery method for the flash that holds the "
        "manufacturing configuration, or states that no flash is used",
    )
