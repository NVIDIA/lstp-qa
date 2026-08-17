# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# IPMI miscdevice presence tests.
#
# Board config: ``ipmi`` section in boards/<board>.yaml
#   devices: channel_name -> {}
#
# Usage: --suite ipmi

from __future__ import annotations


class TestIpmi:
    """IPMI miscdevice presence and basic operation vs board YAML."""

    @classmethod
    def get_expected_configs(cls, cfg: dict) -> dict:
        """Return ``ipmi.devices`` as ``{device_name: config}``."""
        return cfg.get("ipmi", {}).get("devices", {})

    # ------------------------- IPMI Tests -------------------------
