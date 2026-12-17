# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Running one of the runner's installed scripts as root, with a time limit.

The module scripts (unload, reload) are the only commands the sudoers fragment lets the user run
this way (``setup/sudoers.obmf-user``).  A script that blocks, for example on a busy module, must
not hold a nightly run until the job limit, so the call is bounded and a timeout is a result, not
an exception.
"""

from __future__ import annotations

import subprocess

from .privileged import SUDO

SCRIPT_TIMEOUT_S = 120.0
TIMED_OUT_EXIT_STATUS = 124  # the exit status of ``timeout(1)``


def run_as_root(
    script: str, timeout_s: float = SCRIPT_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    """Run ``sudo -n <script>``.  After ``timeout_s`` the script is stopped and the result has
    exit status 124 and a ``stderr`` that says so."""
    try:
        return subprocess.run(
            [*SUDO, script], capture_output=True, text=True, check=False, timeout=timeout_s
        )
    except subprocess.TimeoutExpired as expired:
        return subprocess.CompletedProcess(
            expired.cmd, TIMED_OUT_EXIT_STATUS, "", f"{script} timed out after {timeout_s:g} s"
        )
