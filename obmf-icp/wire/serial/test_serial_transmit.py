# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, Serial channel: the host transmits.

Test spec: TS-WIRE-SER-005, 006, 007.

``uart_line.capture()`` is the TX line: what the agent received, or with a loopback what came
back on RX (``utils/obmf/serial_line.py``).  TS-WIRE-SER-006 needs an agent that can hold the
transmitter and skips on the simulator, which has no flow control and no transmit buffer.
"""

from __future__ import annotations

import struct
import time
from itertools import chain

import pytest
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.configuration import serial_configuration, write_and_apply_configuration
from utils.obmf.errors import ObmfError
from utils.obmf.messages import Status, byte_pattern
from utils.obmf.serial import (
    TRANSMIT_HEADER_SIZE,
    SerialChannel,
    accepted_character_count,
    is_ack,
    raw_serial_request,
)
from utils.obmf.serial_line import UartLine, lines_at_each_speed
from utils.obmf.serial_settings import line_control
from utils.stimulus import UartPeer
from utils.usb.bench import Bench
from utils.usb.usb import Speed, WireInterface

TRANSMIT_SIZES = (1, 2, 63, 64, 65, 128)  # and the largest that fits MAX_REQUEST_PAYLOAD_SIZE
LONGEST_WAIT_FOR_DRAIN_S = 5.0


# TS-WIRE-SER-005  Transmit request accepted in full  [Mandatory when present]
# Covers: SER-004, SER-017
# Needs: usb-host, uart-peer, usb-speed
def test_transmit_request_accepted_in_full(
    uart_line: UartLine,
    serial: SerialChannel,
    uart: UartSettings,
    bench: Bench,
    claimed_speeds: list[Speed],
    check: Checks,
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    largest = serial.max_request - TRANSMIT_HEADER_SIZE
    sizes = [*TRANSMIT_SIZES, largest]
    pattern = byte_pattern(sum(sizes))  # known, and no character repeats its neighbour's place

    # Steps
    # 1. Send Serial requests for N = 1, 2, 63, 64, 65, 128 and the largest N that fits.
    # 3. Repeat at full speed and at high speed (the default run is at the highest).
    default_speed = [("the default speed", uart_line)]
    other_speeds = lines_at_each_speed(bench.speed_control(), claimed_speeds, uart, uart_line.agent)
    for where, line in chain(default_speed, other_speeds):
        line.clear()
        responses = []
        position = 0
        for count in sizes:
            responses.append((count, line.transmit(pattern[position : position + count])))
            position += count

        # 2. Capture the TX line.
        line.collect()
        on_the_line = line.capture()

        # Checks
        for count, response in responses:
            check.equal("SER-004", response.status, Status.SUCCESS, f"{where}: status for {count}")
            check.true("SER-004", is_ack(response), f"{where}: response to {count} is ACK")
            check.equal(
                "SER-004",
                accepted_character_count(response),
                count,
                f"{where}: Accepted Character Count",
            )
        check.equal("SER-017", on_the_line, pattern, f"{where}: characters on the TX line")


def hold_transmitter_and_fill_buffer(
    line: UartLine, agent: UartPeer, buffer_size: int
) -> tuple[bytes, bytes]:
    """Hold TX, then send until the Device takes fewer characters than it was given.

    Returns the characters sent and the characters the Device accepted.
    """
    agent.hold_transmitter()
    chunk = byte_pattern(16)
    sent, accepted = b"", b""
    for _ in range(buffer_size // len(chunk) + 4):  # a full buffer shows within this many
        taken = accepted_character_count(line.transmit(chunk), sent=len(chunk))
        sent, accepted = sent + chunk, accepted + chunk[:taken]
        if taken < len(chunk):
            break
    return sent, accepted


def send_until_accepted(line: UartLine, characters: bytes) -> None:
    """Resend what the Device refused, from the Accepted Character Count on, until all is taken.

    Timing out is a failure: a short retry must not shrink the expected TX sequence.
    """
    deadline = time.monotonic() + LONGEST_WAIT_FOR_DRAIN_S
    remaining = characters
    while remaining:
        if time.monotonic() >= deadline:
            raise ObmfError(f"SER-019: {len(remaining)} characters still refused after release")
        taken = accepted_character_count(line.transmit(remaining), sent=len(remaining))
        remaining = remaining[taken:]
        if taken == 0:
            time.sleep(0.05)


# TS-WIRE-SER-006  Transmit under back-pressure  [Mandatory when present]
# Covers: SER-005, SER-018, SER-019
# Needs: usb-host, uart-peer
# Gate: the device config lists a flow control other than none and sets `tx_buffer`, and the
# peer is an agent that can hold the transmitter.
# Errata 1 issue 3: a NACK also carries this back pressure to the Requester.
@pytest.mark.requires("flow_control")
def test_transmit_under_back_pressure(
    link: WireInterface,
    serial: SerialChannel,
    uart: UartSettings,
    uart_line: UartLine,
    check: Checks,
) -> None:
    # Setup
    #   A Serial channel is enabled; the transmit buffer holds C characters (`tx_buffer`).
    #   The peer is an agent that can hold the transmitter.
    agent = uart_line.agent
    buffer_size = uart.tx_buffer
    room = serial.max_request - TRANSMIT_HEADER_SIZE
    if max(buffer_size + 1, 50) > room:
        pytest.skip(f"one request ({room}) must fit both tx_buffer + 1 and the 50-byte retry")
    flow_control = next(name for name in uart.flow_control if name != "none")
    write_and_apply_configuration(
        link, serial, serial_configuration(115200, line_control=line_control("none", flow_control))
    )

    # Steps
    # 1. Enable a listed flow control other than none.  Hold the transmitter with it.  Send one
    #    request of N > C characters.
    agent.hold_transmitter()
    too_many = byte_pattern(min(buffer_size + 16, room))
    response_to_too_many = uart_line.transmit(too_many)
    taken = accepted_character_count(response_to_too_many, sent=len(too_many))
    accepted_of_too_many = too_many[:taken]

    # 2. Fill the transmit buffer.  Send one request of 10 characters.
    _, accepted_filling = hold_transmitter_and_fill_buffer(uart_line, agent, buffer_size)
    never_sent = b"\xee" * 10  # a pattern that nothing else on the line uses
    response_to_full_buffer = uart_line.transmit(never_sent)

    # 3. Send 40 characters and read the Accepted Character Count A.  Retry from character A
    #    with 10 extra characters.  Release the transmitter.  Capture the TX line.
    forty = byte_pattern(40)
    extra = b"\x77" * 10
    first_attempt = uart_line.transmit(forty)
    from_a = accepted_character_count(first_attempt, sent=len(forty))
    agent.release_transmitter()
    send_until_accepted(uart_line, forty[from_a:] + extra)
    on_the_line = uart_line.capture()

    # Checks
    check.equal("SER-005", response_to_too_many.status, Status.SUCCESS, "status for N > C")
    check.true("SER-005", not is_ack(response_to_too_many), "response to N > C is NACK")
    check.true(
        "SER-005",
        0 < taken <= buffer_size,
        f"Accepted Character Count for N > C is more than 0 and at most {buffer_size}",
    )
    check.true("SER-018", not is_ack(response_to_full_buffer), "full buffer answers NACK")
    check.equal(
        "SER-018", accepted_character_count(response_to_full_buffer), 0, "Accepted Character Count"
    )
    check.true("SER-018", never_sent not in on_the_line, "the refused 10 characters stay off TX")
    expected = accepted_of_too_many + accepted_filling + forty + extra
    check.equal("SER-019", on_the_line, expected, "TX line: each accepted character once, in order")


# TS-WIRE-SER-007  Malformed transmit requests  [Mandatory when present]
# Covers: SER-006, SER-020
# Needs: usb-host, uart-peer
# Tables 22 and 23 disagree on the answer to a count-0 request (answer 2026-11-20 for Q37: no
# errata), so only Status is judged and the ACK or NACK value is not.
def test_malformed_transmit_requests(
    uart_line: UartLine, serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    def request(count: int, characters: bytes) -> bytes:
        return raw_serial_request(serial, struct.pack("<BH", 0, count) + characters)

    # Steps
    # 1. Send Serial requests with (Character Count, characters sent) = (4, 3), (2, 3), (0, 3) and
    #    (1, 0), and one request with Size = 2.  Capture the TX line.
    mismatched = {
        "count 4, 3 characters": request(4, b"abc"),
        "count 2, 3 characters": request(2, b"def"),
        "count 0, 3 characters": request(0, b"ghi"),
        "count 1, no character": request(1, b""),
        "Size 2": raw_serial_request(serial, bytes(2), size=2),
    }
    statuses = {what: uart_line.exchange(raw).status for what, raw in mismatched.items()}
    uart_line.collect()
    after_mismatched = uart_line.capture()

    # 2. Send a request with Character Count 0, no data and Size = 3.
    status_of_count_zero = uart_line.transmit(b"").status
    uart_line.collect()
    after_count_zero = uart_line.capture()

    # 3. Send a valid request of 2 characters.
    valid_response = uart_line.transmit(b"ok")

    # Checks
    for what, status in statuses.items():
        check.equal("SER-006", status, Status.REQUEST_SIZE_NOT_SUPPORTED, f"Status for {what}")
    check.equal("SER-006", after_mismatched, b"", "characters on TX after the five mismatches")
    check.true("SER-006", is_ack(valid_response), "the valid request is ACK")
    check.equal("SER-006", accepted_character_count(valid_response), 2, "its Accepted Count")
    check.equal("SER-020", status_of_count_zero, Status.SUCCESS, "Status of the count-0 request")
    check.equal("SER-020", after_count_zero, b"", "characters on TX after the count-0 request")
