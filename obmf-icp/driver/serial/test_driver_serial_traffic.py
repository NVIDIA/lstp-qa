# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, Serial channel: bytes and breaks through the tty.

Test spec: TS-DRV-SER-004, 005, 006, 007, 008, 009, 010.

``tty_line.inject`` puts bytes on RX and ``tty_line.capture`` reads the TX line, whichever way TX
is wired (``utils/uart/tty.py``).

Not checked here, because the tty cannot show it: the accepted count of Table 23 (a write only
blocks), and every event other than break and overrun.
"""

from __future__ import annotations

import time

import pytest
from driver.serial.settings import set_rate
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.messages import byte_pattern
from utils.uart.tty import TtyLine, TtyReader, overrun_count, send_break

WRITE_SIZES = (1, 2, 63, 64, 65, 128, 4096)
BURST = 1000
SOAK_ROUNDS = 600
SOAK_BYTES = 64
BREAKS = 2
BREAK_GAP_S = 1.0


# TS-DRV-SER-004  Transmit through the tty  [Mandatory when present]
# Covers: SER-004
# Needs: linux-driver, tty-tools, uart-peer
# The accepted count of Table 23 is the driver's business; a write that reports the full length
# means the driver retried until the Device took every byte.
def test_transmit_through_the_tty(tty: str, tty_line: TtyLine, check: Checks) -> None:
    # Setup
    #   The driver has registered the tty (fixture `tty`).
    pattern = byte_pattern(sum(WRITE_SIZES))

    with TtyReader(tty) as reader:
        # Steps
        # 1. Write known, non-repeating byte strings of 1, 2, 63, 64, 65, 128 and 4096 bytes to
        #    the TTY, one write each.
        reported = []
        position = 0
        for size in WRITE_SIZES:
            reported.append(tty_line.write(pattern[position : position + size]))
            position += size

        # 2. Capture the TX line.
        on_the_line = tty_line.capture(reader)

    # Checks
    check.equal("SER-004", reported, list(WRITE_SIZES), "the byte count each write reported")
    check.equal("SER-004", on_the_line, pattern, "bytes on the TX line")


# TS-DRV-SER-005  Receive through the tty  [Mandatory when present]
# Covers: SER-007
# Needs: linux-driver, tty-tools, uart-peer
def test_receive_through_the_tty(tty: str, tty_line: TtyLine, check: Checks) -> None:
    # Setup
    #   The driver has registered the tty (fixture `tty`).
    burst = byte_pattern(BURST)

    # Steps
    # 1. Start a reader on the TTY with a timeout of 5 s of silence.
    with TtyReader(tty) as reader:
        # 2. Inject 1000 known bytes on RX in one burst.
        tty_line.inject(burst)
        received = reader.read_until_silent()

    # Checks
    check.equal("SER-007", received, burst, "bytes the reader got for the 1000-byte burst")


# TS-DRV-SER-006  Break through the tty  [Mandatory when present]
# Covers: SER-008
# Needs: linux-driver, tty-tools, uart-peer
# tcsendbreak(fd, 0) lasts 0.25 s to 0.5 s on Linux; the check needs only that it is longer than
# one character frame.
def test_break_through_the_tty(tty: str, tty_line: TtyLine, check: Checks) -> None:
    # Setup
    #   The driver has registered the tty (fixture `tty`).
    breaks_before = tty_line.break_counter()

    with TtyReader(tty) as reader:
        # Steps
        # 1. Call tcsendbreak(fd, 0) on the TTY twice, with 1 s between the calls.
        for call in range(BREAKS):
            if call:
                time.sleep(BREAK_GAP_S)
            send_break(tty)

        # 2. Watch the line: the agent reports a break, or with a loopback the driver counts the
        #    break it receives back.
        breaks_seen = tty_line.break_counter() - breaks_before
        on_the_line = tty_line.capture(reader)

    # Checks
    check.equal("SER-008", breaks_seen, BREAKS, "breaks seen on the line, one per call")
    # A loopback hands each break back to the reader as one NUL byte: raw mode on this driver
    # (TTY_DRIVER_REAL_RAW) passes on the character that goes with the break flag.  An agent
    # reports a break and no byte.
    nul_per_break = b"\0" * breaks_seen if tty_line.peer == "loopback" else b""
    check.equal("SER-008", on_the_line, nul_per_break, "bytes on the line with the breaks")


# TS-DRV-SER-007  Serial overrun reaches the driver  [Optional]
# Covers: SER-009
# Needs: linux-driver, tty-tools, uart-peer
# Gate: the device config sets `rx_buffer`, and the peer is an agent (the requirement
# `receive_buffer` is only met after `agent_peer`).
# Assumption to confirm with the driver: it maps the overrun event bit to the `overrun` field of
# the tty counters.
@pytest.mark.requires("receive_buffer")
def test_serial_overrun_reaches_the_driver(
    tty: str, uart: UartSettings, tty_line: TtyLine, check: Checks
) -> None:
    # Setup
    #   The driver has registered the tty.  The receive buffer holds C bytes (`rx_buffer`).
    injected = byte_pattern(uart.rx_buffer + 12)
    later = b"vwxyz"

    # Steps
    # 1. Read the overrun counter.  Hold the reader, so that nothing is read from the TTY.
    overruns_before = overrun_count(tty)

    # 2. Inject C + 12 bytes on RX.  Then start the reader and read until 5 s of silence.  Read
    #    the counter.  Inject 5 more bytes and read them.
    tty_line.inject(injected)
    with TtyReader(tty) as reader:
        first = reader.read_until_silent()
    overruns_after = overrun_count(tty)
    with TtyReader(tty) as reader:
        tty_line.inject(later)
        second = reader.read_until_silent()

    # Checks
    check.equal("SER-009", overruns_after - overruns_before, 1, "rise of the overrun counter")
    check.true("SER-009", injected.startswith(first), "bytes read are an in-order prefix")
    check.equal("SER-009", second, later, "the 5 bytes injected after the overrun")


# TS-DRV-SER-008  Serial soak through the tty  [Recommended]
# Covers: SER-012
# Needs: linux-driver, tty-tools, uart-peer
# With a loopback the injected bytes are a second write, so the line carries both, in order.
@pytest.mark.slow
@pytest.mark.known_issue(
    "KI-6", reason="serial settings are not writable; stty cannot move the line to the highest rate"
)
def test_serial_soak_through_the_tty(
    tty: str, uart: UartSettings, tty_line: TtyLine, check: Checks
) -> None:
    # Setup
    #   The driver has registered the tty.  The line runs at the highest listed rate.
    set_rate(tty, uart.highest_baud)
    written, injected, in_order = b"", b"", b""

    # Steps
    # 1. Run 600 rounds.  In each round inject 64 bytes on RX and write 64 bytes to the TTY.  A
    #    reader runs all the time.
    with TtyReader(tty) as reader:
        for round_number in range(SOAK_ROUNDS):
            to_inject = bytes((round_number + position) % 256 for position in range(SOAK_BYTES))
            to_write = bytes(255 - byte for byte in to_inject)  # differs from to_inject
            tty_line.inject(to_inject)
            tty_line.write(to_write)
            injected, written = injected + to_inject, written + to_write
            in_order += to_inject + to_write

        # 2. Compare the bytes on the TX line and the bytes read with those written and injected.
        on_the_line = tty_line.capture(reader)
        received = reader.read_until_silent()

    # Checks
    expected_on_tx, expected_received = (
        (written, injected) if tty_line.agent else (in_order, in_order)
    )
    check.equal("SER-012", on_the_line, expected_on_tx, "bytes on the TX line")
    check.equal("SER-012", received, expected_received, "bytes read from the tty")


# TS-DRV-SER-009  Loopback through the tty  [Mandatory when present]
# Covers: SER-030
# Needs: linux-driver, tty-tools
# Gate: the UART peer is a loopback (device config `peer: loopback`).
@pytest.mark.requires("loopback_peer")
@pytest.mark.known_issue(
    "KI-6", reason="serial settings are not writable; the Host writes no configuration"
)
def test_loopback_through_the_tty(
    tty: str, uart: UartSettings, tty_line: TtyLine, check: Checks
) -> None:
    # Setup
    #   The driver has registered the tty; TX is wired back to RX (`peer: loopback`).
    rates = dict.fromkeys((115200, uart.lowest_baud, uart.highest_baud))
    pattern = byte_pattern(1 + 64 + 200)

    # Steps
    # 1. At 115200 baud start a reader on the TTY.  Write byte strings of 1, 64 and 200 known,
    #    non-repeating bytes.
    # 2. Repeat at the lowest and at the highest listed baud rate, setting the rate with stty.
    for rate in rates:
        set_rate(tty, rate)
        with TtyReader(tty) as reader:
            position = 0
            for size in (1, 64, 200):
                tty_line.write(pattern[position : position + size])
                position += size
            received = reader.read_until_silent()

        # Check before changing speed: a later refusal must not hide corrupt data.
        check.equal("SER-030", received, pattern, f"bytes read back at {rate} baud")


# TS-DRV-SER-010  Agent traffic through the tty  [Mandatory when present]
# Covers: SER-031
# Needs: linux-driver, tty-tools, uart-peer
# Gate: the UART peer is an agent (device config `peer: agent`).
@pytest.mark.requires("agent_peer")
def test_agent_traffic_through_the_tty(tty: str, tty_line: TtyLine, check: Checks) -> None:
    # Setup
    #   The driver has registered the tty; TX goes to an agent (`peer: agent`).
    command = b"\xa0" * 10  # distinct from anything the agent says
    runs = {  # name: (what the host writes, what the agent sends)
        "answer of 0 bytes": (command, b""),
        "answer of 10 bytes": (command, byte_pattern(10)),
        "answer of 500 bytes": (command, byte_pattern(500)),
        "agent speaks first": (b"", byte_pattern(100)),
        "both at once": (b"\xb0" * 100, byte_pattern(100)),
    }

    # Steps
    # 1. Write a 10-byte command to the TTY.  Have the agent answer with 0, 10 and 500 bytes in
    #    three separate runs.  A reader runs all the time.
    # 2. Have the agent send 100 bytes while nothing is written, then 100 bytes while the host
    #    writes 100 bytes.
    read_in_run = {}
    for name, (host_writes, agent_sends) in runs.items():
        with TtyReader(tty) as reader:
            if host_writes:
                tty_line.write(host_writes)
            if agent_sends:
                tty_line.agent.send(agent_sends)
            read_in_run[name] = reader.read_until_silent()

    # Checks
    for name, (_, agent_sends) in runs.items():
        check.equal("SER-031", read_in_run[name], agent_sends, f"bytes read: {name}")
