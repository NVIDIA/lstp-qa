# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The parts of ``utils/linux/clients.py`` that need no Device: background jobs, calls run at the
same moment, and the permission helpers."""

from __future__ import annotations

import errno
import os
import pwd
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.linux import clients as clients_module
from utils.linux.clients import (
    BackgroundJob,
    ClientResult,
    Clients,
    Interfaces,
    node_mode,
    open_without_privilege,
    run_together,
)
from utils.usb.usb import UsbLocation

TIMEOUT_S = 5.0


def succeeded() -> ClientResult:
    return ClientResult(True, b"ok", 0.0, time.monotonic())


def test_a_job_gives_the_result_of_its_call() -> None:
    assert BackgroundJob(succeeded).wait(TIMEOUT_S).data == b"ok"


def test_a_job_is_blocked_until_its_call_returns() -> None:
    release = threading.Event()
    job = BackgroundJob(lambda: (release.wait(TIMEOUT_S), succeeded())[1])

    blocked_before = job.is_blocked()
    release.set()
    job.wait(TIMEOUT_S)

    assert (blocked_before, job.is_blocked()) == (True, False)


def test_a_call_that_raises_is_a_failed_result_not_a_crash() -> None:
    def fails() -> ClientResult:
        raise OSError("no such device")

    result = BackgroundJob(fails).wait(TIMEOUT_S)

    assert (result.succeeded, "no such device" in result.problem) == (False, True)


def test_waiting_for_a_call_that_never_returns_fails_the_test() -> None:
    release = threading.Event()
    job = BackgroundJob(lambda: (release.wait(TIMEOUT_S), succeeded())[1])

    with pytest.raises(pytest.fail.Exception, match="did not return"):
        job.wait(0.05)
    release.set()


def test_calls_run_together_start_at_the_same_moment() -> None:
    started: list[float] = []

    def call() -> ClientResult:
        started.append(time.monotonic())
        return succeeded()

    results = run_together([call, call, call])

    assert len(results) == 3
    assert max(started) - min(started) < 0.5


def test_the_mode_of_a_node_is_its_permission_bits(tmp_path: Path) -> None:
    node = tmp_path / "node"
    node.write_text("")
    node.chmod(0o640)

    assert node_mode(node) == 0o640


def test_a_node_in_a_private_directory_cannot_be_opened_as_nobody(tmp_path: Path) -> None:
    # Skips (and is reported as skipped) when this run cannot become nobody: no root, and sudo
    # missing or refusing.  Otherwise the only thing that can differ is the answer.
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    node = private / "node"
    node.write_text("")

    errno_of_open = open_without_privilege(node, for_writing=False)

    assert errno_of_open == errno.EACCES  # nobody may not enter a directory of mode 0700


def test_a_run_that_cannot_start_sudo_skips_the_nobody_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_sudo(*arguments: object, **keywords: object) -> None:
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", "sudo")

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(subprocess, "run", no_sudo)

    with pytest.raises(pytest.skip.Exception, match="cannot run sudo"):
        open_without_privilege(tmp_path, for_writing=False)


def test_as_root_the_helper_takes_the_group_of_nobody_and_no_other_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict = {}

    def record(command: list[str], **keywords: object) -> subprocess.CompletedProcess:
        seen.update(keywords)
        return subprocess.CompletedProcess(command, 0, stdout="13\n", stderr="")

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(subprocess, "run", record)
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_gid=4321))

    assert open_without_privilege(tmp_path, for_writing=False) == 13
    assert (seen["user"], seen["group"], seen["extra_groups"]) == ("nobody", 4321, [])


# ---------------------------------------------------------------- Clients, with the tools replaced

LOCATION = UsbLocation(bus=1, ports=(2,), sysfs_name="1-2:1.2")


def test_a_client_that_raises_is_reported_and_not_counted_as_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = Clients(LOCATION)

    def tool_vanished(line: str) -> ClientResult:
        pytest.skip("gpioget is not installed")

    monkeypatch.setattr(clients, "line_for_reads", lambda: "GPIO_A")
    monkeypatch.setattr(clients, "read_gpio_line", tool_vanished)
    monkeypatch.setattr(clients, "read_memory", lambda offset, length: succeeded())
    monkeypatch.setattr(clients, "tty_loopback", lambda data: succeeded())

    problems = clients.soak(0.2)

    assert len(problems) == 1
    assert problems[0].startswith("gpio: Skipped: gpioget is not installed")


def interfaces_with_lines(*names: str) -> Interfaces:
    return Interfaces(gpio_line_names=names, i2c_adapter=None, tty=None)


def test_a_gpioinfo_failure_while_the_chip_appears_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = Clients(LOCATION)
    answers = [pytest.fail.Exception("gpioinfo: no such device"), interfaces_with_lines("GPIO_A")]

    def interfaces_now() -> Interfaces:
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(clients_module, "INTERFACE_POLL_S", 0.01)
    monkeypatch.setattr(clients, "_interfaces_now", interfaces_now)

    assert clients.list_interfaces().gpio_line_names == ("GPIO_A",)


def test_a_gpioinfo_failure_that_lasts_is_raised_when_the_wait_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients = Clients(LOCATION)

    def interfaces_now() -> Interfaces:
        pytest.fail("gpioinfo: no such device")

    monkeypatch.setattr(clients_module, "INTERFACE_WAIT_S", 0.1)
    monkeypatch.setattr(clients_module, "INTERFACE_POLL_S", 0.01)
    monkeypatch.setattr(clients, "_interfaces_now", interfaces_now)

    with pytest.raises(pytest.fail.Exception, match="no such device"):
        clients.list_interfaces()
