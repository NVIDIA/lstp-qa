# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""``simulator/scripts/sim_attach``, run for real against stand-ins for what it calls.

The script starts the simulator and drives ``usbip``, ``modprobe``, ``sudo`` and ``ss``.  Here the
four are small scripts that log what they were asked and answer as a test says, and the
"simulator" is a shell loop whose command line contains ``simulator.serve``, so the script's own
process handling (pid file, start time, signals) runs unmodified.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "simulator" / "scripts" / "sim_attach"
URL = "usbip://127.0.0.1:3240/1-1"


def can_read_process_start_times() -> bool:
    """The script tells a process by its start time; a sandbox may forbid ``ps``."""
    if shutil.which("bash") is None:
        return False
    try:
        ps = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True, text=True
        )
    except OSError:
        return False
    return ps.returncode == 0 and bool(ps.stdout.strip())


pytestmark = pytest.mark.skipif(
    not can_read_process_start_times(), reason="needs bash and a permitted ps"
)

STUBS = {
    "sudo": 'exec "$@"\n',
    "modprobe": 'echo "modprobe $*" >>"$STUB_STATE/commands.log"\n',
    "usbip": """
echo "usbip $*" >>"$STUB_STATE/commands.log"
case "$1" in
  attach) exit "${STUB_ATTACH_RC:-0}" ;;
  detach) exit "${STUB_DETACH_RC:-0}" ;;
  port) [ -f "$STUB_STATE/usbip_port.txt" ] && cat "$STUB_STATE/usbip_port.txt"; exit 0 ;;
esac
""",
    "ss": """
# -H -ltn[p] "sport = :3240": a listener is there when a test says so
if [ -f "$STUB_STATE/foreign_listener" ]; then
  echo 'LISTEN 0 5 0.0.0.0:3240 0.0.0.0:* users:(("other",pid=4194300,fd=3))'
elif [ -f "$STUB_STATE/listening_pid" ]; then
  pid="$(cat "$STUB_STATE/listening_pid")"
  echo "LISTEN 0 5 127.0.0.1:3240 0.0.0.0:* users:((\\"python\\",pid=$pid,fd=3))"
fi
exit 0
""",
    # the simulator: its command line has ``simulator.serve``; it "listens" unless a test says not
    "fake_python": """
if [ -z "$FAKE_SIMULATOR_NEVER_LISTENS" ]; then echo $$ >"$STUB_STATE/listening_pid"; fi
while :; do sleep 0.1; done
""",
}

PORT_LIST = """Imported USB devices
====================
Port 00: <Port in Use> at High Speed(480Mbps)
       Other Vendor : Other Product (0001:0002)
       3-1 -> usbip://192.0.2.9:3240/2-4
           -> remote bus/dev 002/003
Port 03: <Port in Use> at High Speed(480Mbps)
       unknown vendor : unknown product (1209:b0f1)
       3-2 -> %s
           -> remote bus/dev 001/002
"""


@dataclass
class Bench:
    root: Path
    environment: dict[str, str]

    @property
    def state(self) -> Path:
        return self.root / "stub_state"

    @property
    def state_dir(self) -> Path:
        return self.root / "run" / f"obmf-simulator-{os.getuid()}"

    @property
    def pid_file(self) -> Path:
        return self.state_dir / "simulator.pid"

    def commands(self) -> list[str]:
        log = self.state / "commands.log"
        return log.read_text().splitlines() if log.exists() else []

    def run(self, *arguments: str, **environment: str) -> subprocess.CompletedProcess[str]:
        env = {**self.environment, **environment}
        return subprocess.run(
            [str(SCRIPT), *arguments], env=env, capture_output=True, text=True, timeout=30
        )

    def simulator_pid(self) -> int:
        return int(self.pid_file.read_text().split()[0])

    def attached_as_port_3(self) -> None:
        (self.state / "usbip_port.txt").write_text(PORT_LIST % URL)


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for_exit(pid: int) -> bool:
    for _ in range(100):
        if not is_running(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[Bench]:
    stubs, state = tmp_path / "stubs", tmp_path / "stub_state"
    stubs.mkdir()
    state.mkdir()
    for name, body in STUBS.items():
        (stubs / name).write_text("#!/bin/bash\n" + body)
        (stubs / name).chmod(0o755)
    (tmp_path / "run").mkdir()
    (tmp_path / "vhci").mkdir()
    environment = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "STUB_STATE": str(state),
        "XDG_RUNTIME_DIR": str(tmp_path / "run"),
        "OBMF_PYTHON": str(stubs / "fake_python"),
        "OBMF_VHCI_SYSFS": str(tmp_path / "vhci"),
        "OBMF_SIM_POLL_S": "0.01",
    }
    environment.pop("OBMF_SIM_TRACE", None)
    test_bench = Bench(tmp_path, environment)
    yield test_bench
    # the stand-in simulator, if a test left it running (it is the process that `ss` reports)
    listening = test_bench.state / "listening_pid"
    if listening.exists():
        with contextlib.suppress(ProcessLookupError, ValueError):
            os.kill(int(listening.read_text()), signal.SIGKILL)


def test_up_starts_the_simulator_and_attaches_it(bench: Bench) -> None:
    result = bench.run("up")

    assert result.returncode == 0, result.stderr
    assert bench.commands()[:2] == ["modprobe vhci-hcd", "usbip attach -r 127.0.0.1 -b 1-1"]
    assert is_running(bench.simulator_pid())


def test_the_log_and_pid_file_are_in_a_directory_only_the_user_can_use(bench: Bench) -> None:
    bench.run("up")

    assert bench.state_dir.stat().st_mode & 0o777 == 0o700
    assert (bench.state_dir / "simulator.log").exists()


def test_down_detaches_the_port_that_holds_the_simulator_and_stops_it(bench: Bench) -> None:
    bench.run("up")
    pid = bench.simulator_pid()
    bench.attached_as_port_3()  # another device sits on port 0: that one must be left alone

    result = bench.run("down")

    assert result.returncode == 0, result.stderr
    assert "usbip detach -p 3" in bench.commands()
    assert "usbip detach -p 0" not in bench.commands()
    assert wait_for_exit(pid)
    assert not bench.pid_file.exists()


def test_down_does_nothing_to_usbip_while_the_vhci_module_is_not_loaded(bench: Bench) -> None:
    bench.run("up")
    commands_before_down = len(bench.commands())

    result = bench.run("down", OBMF_VHCI_SYSFS=str(bench.root / "not_loaded"))

    assert result.returncode == 0, result.stderr
    assert bench.commands()[commands_before_down:] == []


def test_down_leaves_alone_a_device_that_came_from_elsewhere(bench: Bench) -> None:
    bench.run("up")
    (bench.state / "usbip_port.txt").write_text(PORT_LIST % "usbip://192.0.2.9:3240/1-1")

    result = bench.run("down")

    assert result.returncode == 0, result.stderr
    assert not any(command.startswith("usbip detach") for command in bench.commands())


def test_down_reports_a_failed_detach_and_still_stops_the_simulator(bench: Bench) -> None:
    bench.run("up")
    pid = bench.simulator_pid()
    bench.attached_as_port_3()

    result = bench.run("down", STUB_DETACH_RC="1")

    assert result.returncode != 0
    assert wait_for_exit(pid)


def test_up_stops_the_simulator_it_started_when_the_attach_fails(bench: Bench) -> None:
    result = bench.run("up", STUB_ATTACH_RC="1")

    assert result.returncode != 0
    assert "attaching failed" in result.stderr
    assert not bench.pid_file.exists()
    assert not (bench.state / "listening_pid").exists() or not is_running(
        int((bench.state / "listening_pid").read_text())
    )


def test_up_refuses_when_something_else_already_listens_on_the_port(bench: Bench) -> None:
    (bench.state / "foreign_listener").touch()

    result = bench.run("up")

    assert result.returncode != 0
    assert "already listens" in result.stderr
    assert bench.commands() == []  # no module loaded, no attach
    assert not bench.pid_file.exists()


def test_up_gives_up_when_the_simulator_never_listens(bench: Bench) -> None:
    result = bench.run("up", FAKE_SIMULATOR_NEVER_LISTENS="1")

    assert result.returncode != 0
    assert "does not listen" in result.stderr
    assert bench.commands() == []  # it never got as far as the attach
    assert not bench.pid_file.exists()


def test_down_does_not_signal_a_process_that_only_reuses_the_pid(bench: Bench) -> None:
    bystander = subprocess.Popen(["sleep", "60"])
    try:
        bench.state_dir.mkdir(mode=0o700)
        bench.pid_file.write_text(f"{bystander.pid} Thu Jan  1 00:00:00 1970\n")

        result = bench.run("down")

        assert result.returncode == 0, result.stderr
        assert bystander.poll() is None  # still alive
        assert not bench.pid_file.exists()  # the stale record is dropped
    finally:
        bystander.kill()
        bystander.wait()


def test_up_refuses_a_state_directory_that_is_a_symlink(bench: Bench, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    bench.state_dir.symlink_to(elsewhere)

    result = bench.run("up")

    assert result.returncode != 0
    assert "not a directory of yours" in result.stderr
    assert list(elsewhere.iterdir()) == []  # nothing was written through the link


def test_the_script_without_a_command_prints_its_usage(bench: Bench) -> None:
    result = bench.run()

    assert result.returncode == 2
    assert "sim_attach up" in result.stdout
