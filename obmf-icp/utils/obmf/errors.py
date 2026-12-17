# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Distinguish a failed OBMF-ICP operation from one the Device or bench cannot support."""

from __future__ import annotations


class ObmfError(Exception):
    """An operation failed or the configuration is invalid."""


class ObmfUnavailable(Exception):
    """The Device or bench lacks a prerequisite for this operation."""
