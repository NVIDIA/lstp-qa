# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The tty that the driver registers for the Serial channel, as a Linux user works with it.

A serial driver test does what a user does: it sets the line with ``stty``, writes bytes to the
tty, reads bytes from it, calls ``tcsendbreak(3)`` and reads the overrun counter
(``TIOCGICOUNT``).  The helpers here run that and return what came back; the test shows which
requirement it checks.

How termios maps to the registers of Core Table 78 (the driver does this; the tests only look):

    parity  none  -parenb          odd  parenb parodd          even  parenb -parodd
            mark  parenb parodd cmspar                         space parenb -parodd cmspar
    flow    none  -crtscts -ixon -ixoff     XON/XOFF  -crtscts ixon ixoff     RTS/CTS  crtscts

DSR/DTR has no termios flag, so no driver test sets it (``stty_arguments`` returns ``None``).

A tty is opened with ``O_NOCTTY``, in raw mode with ``clocal`` (an open must not
wait for a carrier), and closed again after ``tcdrain``, so no test leaves bytes waiting: the driver
holds the last close until the Device has taken them (BRINGUP.md of the driver).  ``parse_stty``
is tested against sample ``stty -a`` output in ``unit/test_tty.py``; the rest needs a driver.
"""

from __future__ import annotations

import fcntl
import os
import re
import select
import shutil
import struct
import subprocess
import termios
import threading
import time
from dataclasses import dataclass

import pytest
from utils.linux.sysfs import Sysfs
from utils.obmf.configuration import serial_configuration
from utils.obmf.serial_settings import flow_control_of, line_settings_of
from utils.params import RESPONSE_BOUND_S
from utils.stimulus import UartPeer
from utils.usb.usb import UsbLocation

SILENCE_S = 5.0  # a reader stops after this long with nothing to read
STTY_TIMEOUT_S = 5.0
READ_POLL_S = 0.05
READ_CHUNK = 4096
CFLAG = 2  # index of c_cflag in the list termios.tcgetattr returns
TIOCGICOUNT = 0x545D  # linux/serial.h; the termios module does not export it
# struct serial_icounter_struct: eleven counters, then reserved ints
ICOUNT_FIELDS = (
    "cts", "dsr", "rng", "dcd", "rx", "tx", "frame", "overrun", "parity", "brk", "buf_overrun",
)  # fmt: skip
ICOUNT_SIZE = 80

_PARITY_FLAGS = {
    "none": "-parenb",
    "odd": "parenb parodd -cmspar",
    "even": "parenb -parodd -cmspar",
    "mark": "parenb parodd cmspar",
    "space": "parenb -parodd cmspar",
}
_FLOW_CONTROL_FLAGS = {
    "none": "-crtscts -ixon -ixoff",
    "xon_xoff": "-crtscts ixon ixoff",
    "rts_cts": "crtscts -ixon -ixoff",
}


@dataclass(frozen=True)
class TtySettings:
    """The line settings ``stty -a`` shows for the tty."""

    baud: int
    data_bits: int
    stop_bits: int
    parity: str  # "none", "odd", "even", "mark" or "space"
    flow_control: str  # "none", "xon_xoff" or "rts_cts"


def stty_arguments(configuration: bytes) -> list[str] | None:
    """The ``stty`` arguments that ask for the 7-byte Serial configuration ``configuration``.

    ``None`` when the configuration has no termios flag (DSR/DTR flow control).
    """
    flow_control = flow_control_of(configuration)
    if flow_control not in _FLOW_CONTROL_FLAGS:
        return None
    line = line_settings_of(configuration)
    stop_flag = "cstopb" if line.stop_bits == 2 else "-cstopb"
    return [
        str(line.baud),
        f"cs{line.data_bits}",
        stop_flag,
        *_PARITY_FLAGS[line.parity].split(),
        *_FLOW_CONTROL_FLAGS[flow_control].split(),
    ]


def tty_settings_of(configuration: bytes) -> TtySettings | None:
    """What ``stty -a`` should show once the driver has applied ``configuration``.

    ``None`` for a configuration with no termios flag.
    """
    flow_control = flow_control_of(configuration)
    if flow_control not in _FLOW_CONTROL_FLAGS:
        return None
    line = line_settings_of(configuration)
    return TtySettings(line.baud, line.data_bits, line.stop_bits, line.parity, flow_control)


# --------------------------------------------------------------------- the tty


def find_tty(location: UsbLocation, sysfs: Sysfs | None = None) -> str:
    """Path of the tty that the driver registered for the interface's Serial channel
    (``/dev/ttyOBMF0`` or what the driver names it).  Fails the test when there is none, or
    more than one."""
    ttys = (sysfs or Sysfs()).ttys(location)
    if len(ttys) != 1:
        pytest.fail(
            f"the driver registered {len(ttys)} tty(s) for {location.sysfs_name}: {ttys}; "
            "the serial tests need exactly one"
        )
    return ttys[0]


def _run_stty(tty: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("stty") is None:
        pytest.skip("stty is not installed")
    return subprocess.run(
        ["stty", "-F", tty, *arguments],
        capture_output=True,
        text=True,
        timeout=STTY_TIMEOUT_S,
        check=False,
    )


def prepare_tty(tty: str) -> None:
    """Put the tty in raw mode with echo off and ``clocal`` (``stty raw -echo clocal``), then ask
    for 115200 8N1 with no flow control.

    The line settings are asked for and not required: a driver that cannot change them
    (KNOWN-ISSUES KI-6 of the driver) keeps the device's own, and the cases that need a setting
    check it.
    """
    mode = _run_stty(tty, "raw", "-echo", "clocal")
    if mode.returncode != 0:
        pytest.fail(
            f"stty -F {tty} raw -echo clocal exited {mode.returncode}: {mode.stderr.strip()}"
        )
    _run_stty(tty, *stty_arguments(serial_configuration(115200)))


def stty_set(tty: str, *arguments: str) -> None:
    """Run ``stty -F <tty> <arguments>``.  Fails the test when stty exits non-zero."""
    result = _run_stty(tty, *arguments)
    if result.returncode != 0:
        pytest.fail(
            f"stty -F {tty} {' '.join(arguments)} exited {result.returncode}: "
            f"{result.stderr.strip()}"
        )


def stty_settings(tty: str) -> TtySettings:
    """Run ``stty -F <tty> -a`` and read the setting it prints."""
    result = _run_stty(tty, "-a")
    if result.returncode != 0:
        pytest.fail(f"stty -F {tty} -a exited {result.returncode}: {result.stderr.strip()}")
    return parse_stty(result.stdout)


def parse_stty(output: str) -> TtySettings:
    """The line settings in the output of ``stty -a`` (GNU coreutils).

    The baud rate is the number before ``baud``; every other setting is a flag that is on, or
    written with a leading ``-`` when it is off.
    """
    speed = re.search(r"speed (\d+) baud", output)
    if speed is None:
        raise ValueError("no 'speed N baud' in the stty output")
    tokens = set(re.split(r"[\s;]+", output))
    data_bits = next((bits for bits in (5, 6, 7, 8) if f"cs{bits}" in tokens), 8)
    if "parenb" not in tokens:
        parity = "none"
    else:
        odd = "parodd" in tokens
        stick = "cmspar" in tokens
        parity = {(True, False): "odd", (False, False): "even", (True, True): "mark"}.get(
            (odd, stick), "space"
        )
    if "crtscts" in tokens:
        flow_control = "rts_cts"
    elif "ixon" in tokens or "ixoff" in tokens:
        flow_control = "xon_xoff"
    else:
        flow_control = "none"
    return TtySettings(
        baud=int(speed[1]),
        data_bits=data_bits,
        stop_bits=2 if "cstopb" in tokens else 1,
        parity=parity,
        flow_control=flow_control,
    )


def _open_raw(tty: str, flags: int) -> int:
    """Open the tty without making it the controlling terminal, in raw mode, ``clocal``, and
    blocking.  Opening non-blocking first means an open does not wait for a carrier."""
    descriptor = os.open(tty, flags | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        _ignore_carrier(descriptor, tty)
        os.set_blocking(descriptor, True)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _ignore_carrier(descriptor: int, tty: str) -> None:
    """Set ``clocal`` and ``cread`` on an open tty.

    ``termios.error`` is not an ``OSError``: it is raised with ENOTTY when the path is no tty and
    with EIO when the driver removed it.  It is turned into the ``OSError`` that callers handle.
    """
    try:
        attributes = termios.tcgetattr(descriptor)
        attributes[CFLAG] |= termios.CLOCAL | termios.CREAD
        termios.tcsetattr(descriptor, termios.TCSANOW, attributes)
    except termios.error as error:
        raise OSError(error.args[0], f"{tty}: cannot set up the tty: {error.args[1]}") from error


class TtyReader:
    """Reads the tty in the background until ``SILENCE_S`` of silence, or until it is closed.

    Use it as a context manager: the reader runs inside the block.  ``read_until_silent()``
    waits for the silence and returns everything that arrived.
    """

    def __init__(self, tty: str, silence_s: float = SILENCE_S) -> None:
        self._tty = tty
        self._silence_s = silence_s
        self._received = bytearray()
        self._lock = threading.Lock()
        self._last_data = time.monotonic()
        self._stop = threading.Event()
        self._descriptor = -1
        self._thread: threading.Thread | None = None

    def __enter__(self) -> TtyReader:
        self._descriptor = os.open(self._tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            _ignore_carrier(self._descriptor, self._tty)
        except BaseException:
            os.close(self._descriptor)
            self._descriptor = -1
            raise
        self._last_data = time.monotonic()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        os.close(self._descriptor)

    def _read(self) -> None:
        while not self._stop.is_set():
            ready, _, _ = select.select([self._descriptor], [], [], READ_POLL_S)
            if not ready:
                continue
            try:
                chunk = os.read(self._descriptor, READ_CHUNK)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError:
                return  # the tty went away: what was read is what the test gets
            if chunk:
                with self._lock:
                    self._received += chunk
                    self._last_data = time.monotonic()

    def read_until_silent(self, *, expected_bytes: int | None = None) -> bytes:
        """Return the echo and any extra bytes seen during its guard interval.

        Short echoes and open-ended captures need the full silence interval. Once the
        expected count arrives, watch for a duplicate for at most one response bound.
        Extra bytes do not restart the guard.
        """
        guard_deadline = None
        while True:
            with self._lock:
                deadline = self._last_data + self._silence_s
                if expected_bytes is not None and len(self._received) >= expected_bytes:
                    if guard_deadline is None:
                        guard_deadline = self._last_data + min(self._silence_s, RESPONSE_BOUND_S)
                    deadline = guard_deadline
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return bytes(self._received)
            time.sleep(min(READ_POLL_S, remaining))


def write_to_tty(tty: str, data: bytes) -> int:
    """One ``write(2)`` of ``data`` to the tty (then ``tcdrain``); returns the count it reported."""
    descriptor = _open_raw(tty, os.O_WRONLY)
    try:
        count = os.write(descriptor, data)
        termios.tcdrain(descriptor)
        return count
    finally:
        os.close(descriptor)


def send_break(tty: str) -> None:
    """``tcsendbreak(fd, 0)`` on the tty."""
    descriptor = _open_raw(tty, os.O_RDWR)
    try:
        termios.tcsendbreak(descriptor, 0)
    finally:
        os.close(descriptor)


def _icount(tty: str) -> dict[str, int]:
    """The fields of ``struct serial_icounter_struct`` that ``TIOCGICOUNT`` returns."""
    descriptor = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        raw = fcntl.ioctl(descriptor, TIOCGICOUNT, bytes(ICOUNT_SIZE))
    finally:
        os.close(descriptor)
    return dict(zip(ICOUNT_FIELDS, struct.unpack_from(f"={len(ICOUNT_FIELDS)}i", raw), strict=True))


def overrun_count(tty: str) -> int:
    """The ``overrun`` field of ``TIOCGICOUNT`` for the tty."""
    return _icount(tty)["overrun"]


def break_count(tty: str) -> int:
    """The ``brk`` field of ``TIOCGICOUNT`` for the tty: breaks the driver has received."""
    return _icount(tty)["brk"]


# ---------------------------------------------------------- the line (real)


class TtyLine:
    """The UART as a driver test sees it, whatever TX is wired to: the tty counterpart of
    ``utils/obmf/serial_line.py``.

    With an agent, ``inject`` asks the agent to send and ``capture`` is what the agent received.
    With a loopback, ``inject`` writes to the tty (the only way to put bytes on RX) and
    ``capture`` is what the reader got back.
    """

    def __init__(self, tty: str, peer: str, agent: UartPeer | None) -> None:
        self.tty = tty
        self.peer = peer  # "agent" or "loopback"
        self.agent = agent
        if agent is not None:
            agent.clear()

    def write(self, data: bytes) -> int:
        """Write to the tty; returns the byte count the write reported."""
        return write_to_tty(self.tty, data)

    def inject(self, data: bytes) -> None:
        """Put the bytes on RX."""
        if self.agent is not None:
            self.agent.send(data)
        else:
            write_to_tty(self.tty, data)

    def capture(self, reader: TtyReader) -> bytes:
        """The bytes on the TX line: what the agent received, or with a loopback what the reader
        got back."""
        if self.agent is not None:
            return self.agent.received()
        return reader.read_until_silent()

    def break_counter(self) -> int:
        """How many breaks the TX line has carried: the agent counts them, and with a loopback
        each one returns to the driver, which counts it in ``TIOCGICOUNT`` (``brk``).  Read it
        before and after, and compare."""
        if self.agent is not None:
            return self.agent.breaks_received()
        return break_count(self.tty)
