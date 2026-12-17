# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Linux clients of the interfaces the OBMF-ICP driver registers, for the driver test cases.

A ``Clients`` object bundles what a Linux user reaches the Device with: libgpiod on the gpiochip,
i2c-tools and the nvmem file on the I2C adapter, the tty.  It calls only those standard tools
(``utils/gpio/tools.py``, ``utils/i2c/tools.py``, ``utils/uart/tty.py``), so a case that uses it
needs the tools ``linux-driver``, ``gpio-tools``, ``i2c-tools`` and ``tty-tools``.

Every call returns a ``ClientResult`` and does not raise for a failed client: a test that expects
a call to fail, or to hang, reads the result.  The interface numbers (gpiochip, ``/dev/i2c-N``,
tty) are looked up at each call, because the driver registers new ones at every bind.

Linux has no interface that changes the I2C bus speed, so the only runtime setting a client can
change is the tty line speed (``change_runtime_settings``).
"""

from __future__ import annotations

import faulthandler
import os
import pwd
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from utils.device_config import DeviceConfig
from utils.device_i2c import I2cDevice
from utils.gpio.lines import find_gpiochip
from utils.gpio.tools import gpioget, gpioinfo
from utils.i2c.adapter import bind_at24, find_i2c_adapter, nvmem_write, unbind_at24
from utils.i2c.memory_reads import MAX_ONE_BYTE_POINTER
from utils.i2c.tools import i2ctransfer, read_message, wait_for_write_cycle, write_message
from utils.linux.privileged import sudo_refused
from utils.linux.sysfs import Sysfs
from utils.obmf.i2c_memory import MEMORY_ADDRESS
from utils.uart.tty import TtyReader, find_tty, prepare_tty, stty_set, write_to_tty
from utils.usb.usb import UsbLocation

WRITE_PAGE_BYTES = 8  # the smallest EEPROM page; a write never crosses one
TTY_LOOPBACK_BYTES = 16
INTERFACE_WAIT_S = 10.0
INTERFACE_POLL_S = 0.25
RATE_TTY_BYTES = 64
CHANGED_TTY_SPEED = "9600"
NOBODY = "nobody"
SYSTEM_PYTHON = "/usr/bin/python3"
HELPER_TIMEOUT_S = 10.0
# STUCK_CALL_GRACE_S: how long after the deadline a client call may still be running (a helper
# tool call is bounded by HELPER_TIMEOUT_S) before the rate run reports it as stuck.
STUCK_CALL_GRACE_S = 3 * HELPER_TIMEOUT_S
OPEN_HELPER = (
    "import os, sys\n"
    "flags = os.O_WRONLY if sys.argv[2] == 'w' else os.O_RDONLY\n"
    "try:\n"
    "    os.close(os.open(sys.argv[1], flags | os.O_NONBLOCK))\n"
    "    print(0)\n"
    "except OSError as error:\n"
    "    print(error.errno)\n"
)


@dataclass(frozen=True)
class Interfaces:
    """What the driver has registered for one Device: the gpiochip lines, the I2C adapter and the
    tty.  ``None`` for a channel the Device does not list."""

    gpio_line_names: tuple[str, ...]
    i2c_adapter: int | None
    tty: str | None


@dataclass(frozen=True)
class ClientResult:
    """What one client call returned: whether it succeeded, what it read, how long it took."""

    succeeded: bool
    data: bytes
    seconds: float  # how long the call took
    finished_s: float  # ``time.monotonic()`` when it returned, to order two calls
    problem: str = ""  # what went wrong, empty when ``succeeded``
    exit_status: int | None = None  # i2ctransfer only; None for a setup or data failure


@dataclass(frozen=True)
class ClientRate:
    """What one client moved in a measurement: calls and bytes per second."""

    operations_per_second: float
    bytes_per_second: float


@dataclass(frozen=True)
class ClientRates:
    """What ``Clients.rates`` counted: the rate of each client and every call that went wrong."""

    rates: dict[str, ClientRate]  # "gpio", "i2c" and "tty"
    problems: list[str]  # a call that failed or read data different from the data written


def scratch_eeprom(device: DeviceConfig | None) -> I2cDevice:
    """Only a scratch EEPROM may receive arbitrary writes, never a FRU or a register."""
    settings = [c.i2c for c in device.channels if c.i2c is not None] if device else []
    memory = settings[0].device(MEMORY_ADDRESS) if len(settings) == 1 else None
    if memory is None or memory.type != "eeprom":
        pytest.fail(f"these writes require a scratch EEPROM at {MEMORY_ADDRESS:#04x}")
    if memory.address_bytes != 1 or not 0 < memory.size <= MAX_ONE_BYTE_POINTER:
        pytest.fail("the Linux client loops require an EEPROM with a one-byte pointer")
    return memory


def _result(started: float, *, data: bytes = b"", problem: str = "") -> ClientResult:
    now = time.monotonic()
    return ClientResult(not problem, data, now - started, now, problem)


class BackgroundJob:
    """A client call that runs while the test does something else.

    ``start_gate`` makes several jobs start at the same moment: each waits at the gate until all
    have reached it.
    """

    def __init__(
        self, call: Callable[[], ClientResult], start_gate: threading.Barrier | None = None
    ) -> None:
        self._call = call
        self._gate = start_gate
        self._result: ClientResult | None = None
        self._done = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        started = time.monotonic()
        try:
            if self._gate is not None:
                self._gate.wait()
            self._result = self._call()
        except BaseException as error:  # noqa: BLE001 - a failed client is a result, not a crash
            self._result = _result(started, problem=f"{type(error).__name__}: {error}")
        finally:
            self._done.set()

    def is_blocked(self) -> bool:
        """True while the call has not returned."""
        return not self._done.is_set()

    def wait(self, timeout_s: float) -> ClientResult:
        """Wait for the call to return and give its result.  Fails the test on a timeout."""
        if not self._done.wait(timeout_s):
            pytest.fail(f"a client call did not return within {timeout_s} s")
        assert self._result is not None
        return self._result


class Clients:
    """gpioget, i2ctransfer and the tty of one bound Device."""

    def __init__(self, location: UsbLocation, device: DeviceConfig | None = None) -> None:
        self._location = location
        self._device = device
        self._sysfs = Sysfs()
        self._pattern = b""

    # ---- what the driver registered
    def driven_input(self, device: DeviceConfig) -> tuple[int, str]:
        """GPIO_INDEX of an input pin that the pin driver controls (the device config's test pin
        C) and the name of its gpiochip line."""
        return self._input_pin(device, "C")

    @staticmethod
    def _input_pin(device: DeviceConfig | None, role: str) -> tuple[int, str]:
        wiring = device.gpio_wiring if device else None
        if wiring is None or role not in wiring.test_pins:
            pytest.skip(f"the device config names no test pin {role}")
        pin = wiring.test_pins[role]
        line = device.gpio_pin_names.get(pin)
        if not line:
            pytest.skip(f"the device config gives GPIO {pin} no pin name")
        return pin, line

    def list_interfaces(self) -> Interfaces:
        """List the gpiochip lines, the I2C adapter and the tty the driver has registered now.

        The driver registers the gpiochip after it binds, so a Device that has only just been
        connected shows no line for a moment: this waits up to ``INTERFACE_WAIT_S`` for one.
        ``gpioinfo`` can fail in that moment too (sysfs lists the chip before its ``/dev`` node
        is readable), so a failure is retried; one that lasts to the deadline is raised."""
        deadline = time.monotonic() + INTERFACE_WAIT_S
        while True:
            last_failure = None
            try:
                interfaces = self._interfaces_now()
            except pytest.fail.Exception as failure:
                last_failure = failure
            else:
                if interfaces.gpio_line_names:
                    return interfaces
            if time.monotonic() >= deadline:
                if last_failure is not None:
                    raise last_failure
                return interfaces
            time.sleep(INTERFACE_POLL_S)

    def _interfaces_now(self) -> Interfaces:
        chips = self._sysfs.gpiochips(self._location)
        adapters = self._sysfs.i2c_adapters(self._location)
        ttys = self._sysfs.ttys(self._location)
        return Interfaces(
            gpio_line_names=tuple(line.name for line in gpioinfo(chips[0]) if line.name)
            if chips
            else (),
            i2c_adapter=adapters[0] if adapters else None,
            tty=ttys[0] if ttys else None,
        )

    def line_for_reads(self) -> str:
        """Read test input C. A gpioget of an arbitrary line can change its direction."""
        return self._input_pin(self._device, "C")[1]

    # ---- one call of each client
    def read_gpio_line(self, line_name: str) -> ClientResult:
        """``gpioget`` of one line.  ``data`` is the level as b"0" or b"1"."""
        started = time.monotonic()
        try:
            got = gpioget(find_gpiochip(self._location), [line_name])
        except (pytest.fail.Exception, OSError, subprocess.TimeoutExpired) as error:
            return _result(started, problem=f"gpioget {line_name}: {error}")
        if got.exit_status != 0 or len(got.values) != 1:
            return _result(started, problem=f"gpioget {line_name} exited {got.exit_status}")
        return _result(started, data=str(got.values[0]).encode())

    def read_memory(self, offset: int, length: int) -> ClientResult:
        """``i2ctransfer`` read of the EEPROM at ``offset``."""
        # The pointer write is not a read on an arbitrary target at the same address.
        scratch_eeprom(self._device)
        started = time.monotonic()
        try:
            adapter = find_i2c_adapter(self._location, self._sysfs)
            done = i2ctransfer(
                adapter,
                write_message(MEMORY_ADDRESS, bytes([offset])),
                read_message(MEMORY_ADDRESS, length),
            )
        except (pytest.fail.Exception, OSError) as error:
            return _result(started, problem=f"i2ctransfer: {error}")
        if not done.succeeded or len(done.data) != length:
            now = time.monotonic()
            problem = f"i2ctransfer exited {done.exit_status}, read {len(done.data)}"
            return ClientResult(False, done.data, now - started, now, problem, done.exit_status)
        return _result(started, data=done.data)

    def start_memory_read(self, offset: int, length: int) -> BackgroundJob:
        """The same read, started in the background."""
        return BackgroundJob(lambda: self.read_memory(offset, length))

    def memory_pattern_written(self, pattern: bytes) -> None:
        """Write ``pattern`` to the first bytes of the EEPROM and remember it."""
        memory = scratch_eeprom(self._device)
        if len(pattern) > memory.size:
            pytest.fail(f"{len(pattern)} bytes do not fit the {memory.size}-byte EEPROM")
        if memory.page_size <= 0 or memory.page_size % WRITE_PAGE_BYTES:
            pytest.fail(f"the client's {WRITE_PAGE_BYTES}-byte writes would cross EEPROM pages")
        adapter = find_i2c_adapter(self._location, self._sysfs)
        for start in range(0, len(pattern), WRITE_PAGE_BYTES):
            chunk = pattern[start : start + WRITE_PAGE_BYTES]
            written = i2ctransfer(adapter, write_message(MEMORY_ADDRESS, bytes([start]) + chunk))
            if not written.succeeded:
                pytest.fail(f"i2ctransfer write at {start} exited {written.exit_status}")
            wait_for_write_cycle(adapter, MEMORY_ADDRESS)
        self._pattern = pattern

    def write_memory(self, offset: int, data: bytes) -> ClientResult:
        """Write ``data`` to the EEPROM through its nvmem file."""
        memory = scratch_eeprom(self._device)
        if offset < 0 or offset + len(data) > memory.size:
            pytest.fail(f"write at {offset} exceeds the {memory.size}-byte EEPROM")
        started = time.monotonic()
        try:
            adapter = find_i2c_adapter(self._location, self._sysfs)
            nvmem = bind_at24(adapter, MEMORY_ADDRESS)
            try:
                count = nvmem_write(nvmem, offset, data)
            finally:
                unbind_at24(adapter, MEMORY_ADDRESS)
        except (pytest.fail.Exception, OSError) as error:
            return _result(started, problem=f"nvmem write: {error}")
        if count != len(data):
            return _result(started, problem=f"nvmem write took {count} of {len(data)} bytes")
        return _result(started)

    def tty_loopback(self, data: bytes) -> ClientResult:
        """Write ``data`` to the tty and read it back through the UART loopback."""
        started = time.monotonic()
        try:
            tty = find_tty(self._location, self._sysfs)
            prepare_tty(tty)
            with TtyReader(tty) as reader:
                written = write_to_tty(tty, data)
                if written != len(data):
                    return _result(started, problem=f"tty accepted {written} of {len(data)} bytes")
                received = reader.read_until_silent(expected_bytes=len(data))
        except (pytest.fail.Exception, OSError) as error:
            return _result(started, problem=f"tty: {error}")
        if received != data:
            return _result(
                started,
                data=received,
                problem=f"the tty read back {len(received)} bytes, not the {len(data)} written",
            )
        return _result(started, data=received)

    def tty_write(self, data: bytes) -> ClientResult:
        """Write ``data`` to the tty and return when the driver has taken it; nothing is read
        back, so the call is short."""
        started = time.monotonic()
        try:
            tty = find_tty(self._location, self._sysfs)
            prepare_tty(tty)
            count = write_to_tty(tty, data)
        except (pytest.fail.Exception, OSError) as error:
            return _result(started, problem=f"tty: {error}")
        problem = "" if count == len(data) else f"the tty took {count} of {len(data)} bytes"
        return _result(started, problem=problem)

    def start_tty_write(self, size: int) -> BackgroundJob:
        """Start a tty write of ``size`` bytes in the background; it blocks when the UART cannot
        send."""

        def write() -> ClientResult:
            started = time.monotonic()
            tty = find_tty(self._location, self._sysfs)
            prepare_tty(tty)
            count = write_to_tty(tty, bytes(size))
            problem = "" if count == size else f"the tty took {count} of {size} bytes"
            return _result(started, problem=problem)

        return BackgroundJob(write)

    def change_runtime_settings(self) -> None:
        """Change what a user can change: the tty speed with ``stty``.  Linux has no way to
        change the I2C bus speed, so that setting is left as the driver configured it."""
        tty = find_tty(self._location, self._sysfs)
        prepare_tty(tty)
        stty_set(tty, CHANGED_TTY_SPEED)

    # ---- several clients at once
    def _loop(self, name: str, rounds: int, line: str, level: int) -> Callable[[], ClientResult]:
        def one_round(number: int) -> ClientResult:
            if name == "gpio":
                result = self.read_gpio_line(line)
                expected = str(level).encode()
            elif name == "i2c":
                result = self.read_memory(0, len(self._pattern))
                expected = self._pattern
            else:
                expected = bytes(range(ord("a"), ord("a") + TTY_LOOPBACK_BYTES))
                result = self.tty_loopback(expected)
            if result.succeeded and result.data != expected:
                return _result(time.monotonic(), problem=f"round {number}: read {result.data!r}")
            return result

        def run() -> ClientResult:
            started = time.monotonic()
            for number in range(rounds):
                result = one_round(number)
                if not result.succeeded:
                    return _result(started, problem=f"round {number}: {result.problem}")
            return _result(started)

        return run

    def start_each_in_parallel(self, rounds: int, *, line: str, level: int) -> list[BackgroundJob]:
        """Start one background loop of ``rounds`` rounds for each of the gpiochip (``gpioget`` of
        ``line``, which must read ``level``), the I2C adapter (read of the pattern written by
        ``memory_pattern_written``) and the tty (16 characters written and read back), and return
        the three loops.  A loop's result is ``succeeded`` when every round returned the right
        data, and says which round failed in ``problem`` when not."""
        gate = threading.Barrier(3)
        return [
            BackgroundJob(self._loop(name, rounds, line, level), gate)
            for name in ("gpio", "i2c", "tty")
        ]

    def start_two_at_once(self, channel: str) -> list[BackgroundJob]:
        """Start two client requests on the same channel at the same moment.  ``channel`` is
        ``"gpio"`` (two gpioget), ``"i2c"`` (two i2ctransfer) or ``"tty"`` (two writes)."""
        gate = threading.Barrier(2)
        if channel == "gpio":
            # Two gpioget of one line would fight for it (EBUSY), so each reads its own line.
            first = self.line_for_reads()
            _, second = self._input_pin(self._device, "D")
            if first == second:
                pytest.fail("test pins C and D must be different inputs")
            return [
                BackgroundJob(lambda line=line: self.read_gpio_line(line), gate)
                for line in (first, second)
            ]
        if channel == "i2c":
            length = len(self._pattern) or WRITE_PAGE_BYTES
            return [BackgroundJob(lambda: self.read_memory(0, length), gate) for _ in range(2)]
        if channel == "tty":
            return [BackgroundJob(lambda: self._tty_write_only(), gate) for _ in range(2)]
        raise ValueError(f"channel is gpio, i2c or tty, not {channel!r}")

    def _tty_write_only(self) -> ClientResult:
        started = time.monotonic()
        tty = find_tty(self._location, self._sysfs)
        prepare_tty(tty)
        count = write_to_tty(tty, bytes(TTY_LOOPBACK_BYTES))
        problem = "" if count == TTY_LOOPBACK_BYTES else f"the tty took {count} bytes"
        return _result(started, problem=problem)

    def _run_for(self, seconds: float, names: Sequence[str]) -> ClientRates:
        """Run the named clients for ``seconds``, each in its own thread, and count."""
        line = self.line_for_reads()
        length = len(self._pattern) or WRITE_PAGE_BYTES
        sizes = {"gpio": 1, "i2c": length, "tty": RATE_TTY_BYTES}
        calls = {
            "gpio": lambda: self.read_gpio_line(line),
            "i2c": lambda: self.read_memory(0, length),
            "tty": lambda: self.tty_loopback(bytes(range(RATE_TTY_BYTES))),
        }
        counts = dict.fromkeys(names, 0)
        problems: list[str] = []
        deadline = time.monotonic() + seconds
        lock = threading.Lock()

        def work(name: str) -> None:
            while time.monotonic() < deadline:
                try:
                    result = calls[name]()
                except BaseException as error:  # noqa: BLE001 - a client that died is a finding
                    # A call that raises (a skip because a tool vanished, a timeout) would end this
                    # thread silently, and the run would count a client that merely did no I/O.
                    with lock:
                        problems.append(f"{name}: {type(error).__name__}: {error}")
                    return
                with lock:
                    if result.succeeded:
                        counts[name] += 1
                    else:
                        problems.append(f"{name}: {result.problem}")

        threads = {name: threading.Thread(target=work, args=(name,), daemon=True) for name in names}
        for thread in threads.values():
            thread.start()
        give_up_at = deadline + STUCK_CALL_GRACE_S
        for name, thread in threads.items():
            thread.join(max(0.0, give_up_at - time.monotonic()))
            if thread.is_alive():
                # A call that never returns is a finding about the driver, not a reason for the
                # run to hang: say which client it was and where every thread is stuck.
                problems.append(f"{name}: a call did not return {STUCK_CALL_GRACE_S:.0f} s late")
                faulthandler.dump_traceback()
        return ClientRates(
            {
                name: ClientRate(counts[name] / seconds, counts[name] * sizes[name] / seconds)
                for name in names
            },
            problems,
        )

    def soak(self, seconds: float) -> list[str]:
        """Run the gpio, I2C and tty clients in parallel for ``seconds``.  Returns every client
        call that failed or that read data different from the data written."""
        return self._run_for(seconds, ("gpio", "i2c", "tty")).problems

    def rates(self, *, together: bool, seconds: float) -> ClientRates:
        """Run a libgpiod read of a driven pin, i2ctransfer reads of the largest size and tty
        writes read back through the loopback, and count operations and bytes of each client.

        ``together=False``: one client at a time, ``seconds`` each.  ``together=True``: all three
        for ``seconds`` at once (STRS-018)."""
        if together:
            return self._run_for(seconds, ("gpio", "i2c", "tty"))
        rates: dict[str, ClientRate] = {}
        problems: list[str] = []
        for name in ("gpio", "i2c", "tty"):
            alone = self._run_for(seconds, (name,))
            rates |= alone.rates
            problems += alone.problems
        return ClientRates(rates, problems)


def run_together(calls: Sequence[Callable[[], ClientResult]]) -> list[ClientResult]:
    """Run ``calls`` at the same moment in threads and return their results in order."""
    gate = threading.Barrier(len(calls))
    jobs = [BackgroundJob(call, gate) for call in calls]
    return [job.wait(HELPER_TIMEOUT_S * 6) for job in jobs]


def node_mode(path: Path) -> int:
    """The permission bits of a device node (``stat`` mode AND 0o777)."""
    return path.stat().st_mode & 0o777


def _system_python() -> str:
    """The interpreter that ``nobody`` can run.  The one running the suite lives in a virtual
    environment below the user's home directory, which ``nobody`` cannot enter."""
    system = Path(SYSTEM_PYTHON)
    return str(system) if system.is_file() else sys.executable


def open_without_privilege(path: Path, *, for_writing: bool) -> int:
    """Open ``path`` as a user without privilege, for reading or for writing.  Returns 0 when it
    opened, and the errno (13 is EACCES) when it did not.  Skips the test when the run can become
    the user ``nobody`` neither as root nor through ``sudo -n`` (no ``sudo``, or it refuses)."""
    command = [_system_python(), "-c", OPEN_HELPER, str(path), "w" if for_writing else "r"]
    if os.geteuid() == 0:
        # Changing the user alone keeps root's group, which could open a node that is only
        # group-accessible; take nobody's group and no supplementary groups, as sudo -u does.
        try:
            nobody_group = pwd.getpwnam(NOBODY).pw_gid
        except KeyError:
            pytest.skip(f"this host has no user {NOBODY}")
        done = subprocess.run(
            command,
            user=NOBODY,
            group=nobody_group,
            extra_groups=[],
            capture_output=True,
            text=True,
            timeout=HELPER_TIMEOUT_S,
        )
    else:
        try:
            done = subprocess.run(
                ["sudo", "-n", "-u", NOBODY, *command],
                capture_output=True,
                text=True,
                timeout=HELPER_TIMEOUT_S,
            )
        except OSError as error:  # no sudo on this host, or this run may not start it
            pytest.skip(f"this run cannot become the user {NOBODY}: cannot run sudo: {error}")
        if done.returncode != 0 and sudo_refused(done.stderr):
            pytest.skip(f"this run cannot become the user {NOBODY}: sudo -n refused")
    if done.returncode != 0:
        pytest.fail(f"opening {path} as {NOBODY} failed: {done.stderr.strip()}")
    return int(done.stdout.strip())
