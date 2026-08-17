# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Narrow sudo wrappers used by the QA suite when pytest runs as a non-root
# user. Every command must be permitted by the test host sudoers allowlist.
# When pytest is invoked as root, ``sudo -n <cmd>`` is a transparent no-op.

from __future__ import annotations

import errno
import subprocess

DEFAULT_TIMEOUT_S = 30


def _is_sudo_refusal(stderr: str) -> bool:
    """True when sudo itself rejected the command (vs the command running and failing)."""
    s = stderr.lower()
    return "sudo:" in s and any(
        m in s for m in ("password is required", "is not allowed", "may not run", "no tty present")
    )


def sudo_run(
    cmd: list[str], check: bool = True, timeout: float = DEFAULT_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    """Run *cmd* under ``sudo -n``.

    Raises :class:`PermissionError` on sudoers refusal, :class:`TimeoutError`
    if *timeout* seconds elapse, else ``subprocess.run(..., check=check)``.
    """
    try:
        result = subprocess.run(
            ["sudo", "-n", *cmd], capture_output=True, text=True, check=False, timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"sudo command timed out after {timeout}s: {' '.join(cmd)!r}") from e
    except OSError:
        raise
    if _is_sudo_refusal(result.stderr or ""):
        raise PermissionError(
            f"sudo refused {' '.join(cmd)!r}: {(result.stderr or '').strip()}\n"
            "Add the matching entry to the test host sudoers allowlist."
        ) from None
    if check and result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr
        )
    return result


def sysfs_write(path: str, value: str, timeout: float = DEFAULT_TIMEOUT_S) -> None:
    """Write *value* into the root-owned sysfs file at *path* via ``sudo tee``.

    *value* is written verbatim; the caller controls the trailing newline.
    Raises :class:`PermissionError` on sudoers refusal, :class:`TimeoutError`
    if *timeout* seconds elapse, :class:`OSError` otherwise.
    The OSError uses standard attributes: ``e.strerror`` is the bare errno
    text (e.g. ``"Operation not supported"``) and ``e.filename`` is *path*.
    """
    try:
        subprocess.run(
            ["sudo", "-n", "tee", path],
            input=value,
            text=True,
            check=True,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise TimeoutError(f"sysfs_write timed out after {timeout}s: tee {path!r}") from e
    except subprocess.CalledProcessError as e:
        stderr = (e.stderr or "").strip()
        if _is_sudo_refusal(stderr):
            raise PermissionError(
                f"sudo refused 'tee {path}': {stderr}\n"
                "Add the matching entry to the test host sudoers allowlist."
            ) from e
        # tee's stderr is "tee: <path>: <strerror>"; keep only <strerror>.
        prefix = f"tee: {path}: "
        strerror = stderr[len(prefix) :] if stderr.startswith(prefix) else stderr
        raise OSError(errno.EIO, strerror or "I/O error writing to sysfs", path) from e
