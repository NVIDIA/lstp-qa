# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Writes to root-owned files, for a run that is not root.

The driver tests write to a few files that only root may write: the ``bind`` and ``unbind`` files
of the ``obmf`` driver, ``new_device`` of an I2C adapter and
``/dev/kmsg``.  Running the whole suite as root is one way.  The other is a user in a group that
sudoers allows to run exactly ``tee <that file>``, and a write that is refused falls back to
``sudo -n tee``.  As root nothing changes: the file is written directly.

A write that sudo refuses raises ``PermissionError`` that names the sudoers line to add.

Device nodes (``/dev/usbmonN``, ``/dev/bus/usb/...``, gpiochip, i2c, tty) are not written through
sudo; they need a udev rule and groups that give the user access.
"""

from __future__ import annotations

import errno
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

SUDO = ("sudo", "-n")  # -n: fail at once instead of asking for a password
TIMEOUT_S = 30.0
# What sudo says when it refuses, after its own "sudo: " prefix.
_SUDO_REFUSALS = (
    "a password is required",
    "a terminal is required",
    "is not allowed",
    "may not run",
    "no tty present",
)
_ERRNO_OF_TEXT = {os.strerror(number): number for number in sorted(errno.errorcode)}


def write_privileged(path: Path, text: str, sudo: Sequence[str] = SUDO) -> None:
    """Write ``text`` to ``path`` as ``path.write_text(text)`` does; ``sudo tee`` when refused.

    Raises ``PermissionError`` when sudo refuses too, and ``OSError`` (with the errno of the
    kernel's answer, such as ``EBUSY`` or ``ENODEV``) when the write itself fails.
    """
    try:
        path.write_text(text)
    except PermissionError as error:
        if path.name == "authorized":
            raise PermissionError(
                f"cannot write {path}: check the Device's USB ID in setup/install_user_access "
                "and reconnect it to apply the udev rule"
            ) from error
        _write_with_sudo(path, text, sudo)


def _write_with_sudo(path: Path, text: str, sudo: Sequence[str]) -> None:
    try:
        result = subprocess.run(
            [*sudo, "tee", str(path)],
            input=text,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
            env={**os.environ, "LC_ALL": "C"},  # the refusal and the kernel's words are English
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"sudo tee {path} did not finish in {TIMEOUT_S:.0f} s") from error
    if result.returncode == 0:
        return
    stderr = result.stderr.strip()
    if sudo_refused(stderr):
        raise PermissionError(
            f"cannot write {path}: not root, and sudo refuses 'tee {path}' ({stderr}).  Add "
            f"'<you> ALL=(root) NOPASSWD: /usr/bin/tee {path}', or run as root"
        )
    # tee says "tee: <path>: <what the kernel said>"; keep the last part and its errno
    reason = stderr.rsplit(": ", 1)[-1]
    raise OSError(_ERRNO_OF_TEXT.get(reason, errno.EIO), reason or "write failed", str(path))


def sudo_refused(stderr: str) -> bool:
    """True when sudo itself said no, as opposed to the command it ran failing.

    An error of ``tee`` (``tee: <path>: Device or resource busy``) is not a refusal."""
    text = stderr.lower()
    prefixed_refusal = "sudo:" in text and any(refusal in text for refusal in _SUDO_REFUSALS)
    # sudoers prints these two without the prefix, e.g.
    # "Sorry, user bob is not allowed to execute '/usr/bin/tee /x' as root on host."
    policy_denial = "sorry, user " in text and "is not allowed to" in text
    unknown_user = "is not in the sudoers file" in text
    return prefixed_refusal or policy_denial or unknown_user


def unwritable_without_sudo(paths: Sequence[Path], sudo: Sequence[str] = SUDO) -> list[Path]:
    """The files of ``paths`` that this run can neither write nor write through ``sudo tee``."""
    return [
        path
        for path in paths
        if not os.access(path, os.W_OK) and not sudo_allows(["tee", str(path)], sudo)
    ]


def sudo_allows(command: Sequence[str], sudo: Sequence[str] = SUDO) -> bool:
    """True when ``sudo -n`` may run ``command`` (``sudo -l``): nothing is run."""
    try:
        result = subprocess.run(
            [*sudo, "-l", *command], capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False  # no sudo, or no answer: as good as refused
    return result.returncode == 0
