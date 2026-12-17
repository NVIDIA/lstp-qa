# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``write_privileged``: a write that the file refuses goes through ``sudo -n tee``.

A stand-in ``sudo`` (a script that records what it was asked and answers as the test says)
replaces the real one, and a read-only file stands in for a root-owned sysfs file.  Nothing here
needs root, so the file tests skip when the suite runs as root (a root run can write the file).
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest
from utils.linux.privileged import (
    sudo_allows,
    sudo_refused,
    unwritable_without_sudo,
    write_privileged,
)

needs_non_root = pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")


def stand_in_sudo(directory: Path, answer: str, exit_code: int) -> tuple[str, ...]:
    """A ``sudo`` that logs its arguments and its input, prints ``answer`` and exits."""
    script = directory / "sudo"
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{directory}/arguments"\n'  # not echo: it eats a leading -n
        f'cat > "{directory}/input"\n'
        f'echo "{answer}" >&2\n'
        f"exit {exit_code}\n"
    )
    script.chmod(0o755)
    return (str(script), "-n")


def read_only_file(directory: Path) -> Path:
    path = directory / "unbind"
    path.write_text("")
    path.chmod(stat.S_IRUSR)
    return path


def test_a_writable_file_is_written_directly(tmp_path: Path) -> None:
    path = tmp_path / "bind"
    sudo = stand_in_sudo(tmp_path, "", 1)  # would fail if it were used

    write_privileged(path, "1-2:1.2", sudo)

    assert path.read_text() == "1-2:1.2"
    assert not (tmp_path / "arguments").exists()


@needs_non_root
def test_a_refused_write_goes_through_sudo_tee(tmp_path: Path) -> None:
    path = read_only_file(tmp_path)
    sudo = stand_in_sudo(tmp_path, "", 0)

    write_privileged(path, "1-2:1.2", sudo)

    assert (tmp_path / "arguments").read_text().split() == ["-n", "tee", str(path)]
    assert (tmp_path / "input").read_text() == "1-2:1.2"


@needs_non_root
def test_usb_authorization_needs_a_matching_udev_rule(tmp_path: Path) -> None:
    path = read_only_file(tmp_path).rename(tmp_path / "authorized")
    sudo = stand_in_sudo(tmp_path, "", 0)

    with pytest.raises(PermissionError, match="USB ID"):
        write_privileged(path, "0", sudo)

    assert not (tmp_path / "arguments").exists()


@needs_non_root
def test_sudo_refusing_says_which_line_to_add(tmp_path: Path) -> None:
    path = read_only_file(tmp_path)
    sudo = stand_in_sudo(tmp_path, "sudo: a password is required", 1)

    with pytest.raises(PermissionError, match=f"NOPASSWD: /usr/bin/tee {path}"):
        write_privileged(path, "x", sudo)


@needs_non_root
def test_a_failing_write_keeps_the_kernels_errno(tmp_path: Path) -> None:
    path = read_only_file(tmp_path)
    busy = os.strerror(errno.EBUSY)  # the words differ between systems
    sudo = stand_in_sudo(tmp_path, f"tee: {path}: {busy}", 1)

    with pytest.raises(OSError) as raised:
        write_privileged(path, "x", sudo)

    assert raised.value.errno == errno.EBUSY


@needs_non_root
def test_files_that_neither_the_user_nor_sudo_can_write_are_listed(tmp_path: Path) -> None:
    path = read_only_file(tmp_path)
    (tmp_path / "allowing").mkdir()
    (tmp_path / "refusing").mkdir()
    allowed = stand_in_sudo(tmp_path / "allowing", "", 0)
    refused = stand_in_sudo(tmp_path / "refusing", "Sorry, user may not run sudo", 1)

    assert unwritable_without_sudo([path], allowed) == []
    assert unwritable_without_sudo([path], refused) == [path]


def test_a_missing_sudo_is_a_refusal(tmp_path: Path) -> None:
    assert not sudo_allows(["tee", "/x"], (str(tmp_path / "no-such-sudo"), "-n"))


@pytest.mark.parametrize(
    "stderr",
    [
        "sudo: a password is required",
        "sudo: a terminal is required to read the password",
        "Sorry, user bob is not allowed to execute '/usr/bin/tee /dev/kmsg' as root on host.",
        "bob is not in the sudoers file.",
    ],
)
def test_what_sudo_says_when_it_refuses_is_a_refusal(stderr: str) -> None:
    assert sudo_refused(stderr)


@pytest.mark.parametrize(
    "stderr",
    [
        "",
        "tee: /sys/bus/usb/drivers/obmf/bind: Device or resource busy",
        "tee: /dev/kmsg: Operation not permitted",
    ],
)
def test_an_error_of_tee_is_not_a_refusal_of_sudo(stderr: str) -> None:
    assert not sudo_refused(stderr)


@needs_non_root
def test_a_sudoers_denial_without_the_sudo_prefix_names_the_line_to_add(tmp_path: Path) -> None:
    path = read_only_file(tmp_path)
    sudo = stand_in_sudo(tmp_path, f"Sorry, user bob is not allowed to execute 'tee {path}'", 1)

    with pytest.raises(PermissionError, match=f"NOPASSWD: /usr/bin/tee {path}"):
        write_privileged(path, "x", sudo)
