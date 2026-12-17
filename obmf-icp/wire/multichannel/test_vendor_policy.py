# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, multi-channel: what the vendor says about channel priority (an inspection).

Test spec: TS-WIRE-MLTI-010.
"""

from __future__ import annotations

from utils.checks import Checks
from utils.vendor import VendorDesign


# TS-WIRE-MLTI-010  Channel prioritisation policy  [Recommended]
# Covers: MLTI-006
# Needs: vendor-doc
def test_channel_prioritisation_policy_is_stated(vendor_design: VendorDesign, check: Checks):
    # Setup
    #   The vendor datasheet and integration guide are filled into the vendor design document.

    # Steps
    # 1. Search the vendor design document for the channel prioritisation policy.
    policy = vendor_design.prioritisation_policy()

    # Checks
    check.true(
        "MLTI-006",
        policy is not None and bool(policy.strip()),
        "the document names a policy or states that the Device has none",
    )
