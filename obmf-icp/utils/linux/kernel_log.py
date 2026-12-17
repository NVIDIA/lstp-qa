# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The kernel log, as ``dmesg`` prints it, cut at a mark.

A test that looks at what the driver logged must not read what an earlier test caused.  ``mark``
writes a unique line to ``/dev/kmsg``; ``since`` returns the lines after it.  Writing to
``/dev/kmsg`` and running ``dmesg`` need root (or ``kernel.dmesg_restrict=0``); a run that is not
root goes through ``sudo -n tee /dev/kmsg`` and ``sudo -n dmesg``.

The driver prefixes every line with ``obmf <interface>: `` (``dev_info`` of the USB interface);
``driver_lines`` keeps those lines of one interface and drops the prefix.
"""

from __future__ import annotations

import itertools
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from utils.linux.privileged import SUDO, sudo_refused, write_privileged

KMSG = Path("/dev/kmsg")
DMESG = ("dmesg", "--notime")
DMESG_TIMEOUT_S = 10.0
MARK_PREFIX = "obmf-qa mark"
_counter = itertools.count(1)


class KernelLogError(Exception):
    """The log could not be read or written (no root, no dmesg)."""


class KernelLog:
    """``mark`` and ``since`` over ``dmesg``.  ``run`` and ``kmsg`` are replaceable for tests."""

    def __init__(self, dmesg: Sequence[str] = DMESG, kmsg: Path = KMSG) -> None:
        self._dmesg = tuple(dmesg)
        self._kmsg = kmsg

    def lines(self) -> list[str]:
        """Every line of the log, oldest first."""
        result = self._run(self._dmesg)
        if result.returncode != 0 and "permitted" in result.stderr:
            result = self._run((*SUDO, *self._dmesg))  # kernel.dmesg_restrict=1 and not root
        if result.returncode != 0:
            raise KernelLogError(
                f"{' '.join(result.args)} exited {result.returncode}: {result.stderr.strip()}"
                + (
                    "  (run setup/install_user_access, or add /usr/bin/dmesg to sudoers)"
                    if sudo_refused(result.stderr)
                    else ""
                )
            )
        return result.stdout.splitlines()

    def _run(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=DMESG_TIMEOUT_S,
                check=False,
                # The retry with sudo and the sudoers hint look for English words in stderr.
                env={**os.environ, "LC_ALL": "C"},
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise KernelLogError(f"cannot run {' '.join(command)}: {error}") from error

    def mark(self) -> str:
        """Put a unique line in the log and return its text."""
        text = f"{MARK_PREFIX} {next(_counter)} {id(self):x}"
        try:
            write_privileged(self._kmsg, text + "\n")
        except OSError as error:
            raise KernelLogError(f"cannot write {self._kmsg}: {error}") from error
        return text

    def since(self, mark: str) -> list[str]:
        """The lines after the line ``mark`` returned.

        Raises ``KernelLogError`` when the mark is not in the log (the ring buffer wrapped, or the
        write to ``/dev/kmsg`` did not arrive): returning every line instead would let a test find
        a line that an earlier test or an earlier bind caused, which is what the mark prevents.
        """
        lines = self.lines()
        if not any(mark in line for line in lines):
            raise KernelLogError(
                f"the mark {mark!r} is not in the kernel log, so the lines since it are unknown "
                "(the ring buffer wrapped, or the write to /dev/kmsg did not arrive)"
            )
        return lines_after(lines, mark)


def lines_after(lines: Sequence[str], mark: str) -> list[str]:
    """The lines after the last one that contains ``mark``; all of ``lines`` when none does."""
    for position in range(len(lines) - 1, -1, -1):
        if mark in lines[position]:
            return list(lines[position + 1 :])
    return list(lines)


def usb_resets(lines: Sequence[str], device: str) -> list[str]:
    """The lines that say the USB core reset ``device`` (``1-2``, the part of the interface name
    before the colon): ``usb 1-2: reset high-speed USB device number 5 using xhci_hcd``."""
    return [line for line in lines if f"usb {device}: reset " in line and "USB device" in line]


def driver_lines(lines: Sequence[str], interface: str) -> list[str]:
    """The driver's lines for ``interface`` (``1-2:1.2``), without the ``obmf <interface>: ``."""
    prefix = f"obmf {interface}: "
    return [line.split(prefix, 1)[1] for line in lines if prefix in line]
