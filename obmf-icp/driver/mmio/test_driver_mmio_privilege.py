# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, MMIO channel: the window node is for privileged users.

Test spec: TS-DRV-SEC-004 (Host driver: MMIO channel, requirement SEC-018).

The MMIO window reaches registers of the Device that a hub operator may not want every local user
to touch (OBMF-ICP 1.0.0 section 5.3), so the node must not be open to others.  The Setup is the
MMIO one: see ``conftest.py``.
"""

from __future__ import annotations

import errno
from pathlib import Path

from utils.checks import Checks
from utils.linux.clients import node_mode, open_without_privilege
from utils.linux.mmio_window import MmioWindow

OTHERS_BITS = 0o007
EACCES = errno.EACCES


# TS-DRV-SEC-004  MMIO window is for privileged users  [Recommended]
# Covers: SEC-018
# Needs: linux-driver
# Gate: Host driver: MMIO channel.
def test_mmio_window_is_for_privileged_users(mmio_window: MmioWindow, check: Checks):
    # Setup
    #   The obmf-mmio driver is bound and has created the window node. A user without privilege
    #   is available to the test.
    node = Path(mmio_window.path)

    # Steps
    # 1. Read the mode, owner and group of the window node.
    mode = node_mode(node)

    # 2. As the user without privilege, open the node for reading, then for writing.
    opened_for_reading = open_without_privilege(node, for_writing=False)
    opened_for_writing = open_without_privilege(node, for_writing=True)

    # Checks
    check.equal("SEC-018", mode & OTHERS_BITS, 0, "the mode of the node, bits for others")
    check.equal(
        "SEC-018",
        (opened_for_reading, opened_for_writing),
        (EACCES, EACCES),
        "(errno of the read open, errno of the write open)",
    )
