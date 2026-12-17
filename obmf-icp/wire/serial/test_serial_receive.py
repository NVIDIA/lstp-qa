# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, Serial channel: what arrives on the UART reaches the host.

Test spec: TS-WIRE-SER-008, 009, 013, 014, 016, 017, 019, 020.

What the Device sends to the host is a Serial request of its own (Table 22): received characters
and events.  ``uart_line.collect()`` reads them and answers each with ACK, the way the Host driver
does.  ``uart_line.inject`` puts characters on RX whichever way TX is wired: the agent sends them,
or with a loopback they are transmitted and come back.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.device_config import UartSettings
from utils.obmf.configuration import serial_configuration, write_and_apply_configuration
from utils.obmf.messages import Status, byte_pattern
from utils.obmf.serial import TRANSMIT_HEADER_SIZE, SerialChannel, accepted_character_count, is_ack
from utils.obmf.serial_line import UartLine
from utils.obmf.serial_settings import baud_rates_covered
from utils.usb.usb import WireInterface

BURST = 1000  # characters in the receive burst of TS-WIRE-SER-008
RESERVED_OPERATION_BITS = 0xF0  # bits 7:4 of byte 0 of a request
RESERVED_RESPONSE_BITS = 0xFE  # bits 7:1 of byte 0 of a response
SOAK_ROUNDS = 600
SOAK_CHARACTERS = 64
COLLECT_EVERY = 50  # rounds; keeps Bulk IN drained during the soak
SHORT_QUIET_S = 0.05


# TS-WIRE-SER-008  Receive path  [Mandatory when present]
# Covers: SER-007, SER-021, SER-022
# Needs: usb-host, uart-peer
def test_receive_path(uart_line: UartLine, serial: SerialChannel, check: Checks) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   The burst is 1000 characters, or one more than a request holds if that is longer, so that
    #   it cannot fit one request.
    room = serial.max_request - TRANSMIT_HEADER_SIZE
    burst = byte_pattern(max(BURST, room + 1))

    # Steps
    # 1. Inject the burst on RX.  Answer every Device request with ACK and Accepted Character
    #    Count equal to its Character Count.
    uart_line.inject(burst)
    burst_requests = list(uart_line.collect().requests)

    # 2. Capture the requests the Device sends.  Inject 1, 10 and 200 characters one burst at a
    #    time and capture those requests too.
    later_bursts = {count: byte_pattern(count) for count in (1, 10, 200)}
    later_received = {}
    for count, characters in later_bursts.items():
        uart_line.clear()
        uart_line.inject(characters)
        later_received[count] = uart_line.collect().characters
    all_requests = burst_requests + list(uart_line.received.requests)

    # 3. Send transmit requests.  Capture the responses.
    responses = [uart_line.transmit(characters) for characters in (b"a", b"bc", b"def")]

    # Checks
    check.equal(
        "SER-007",
        b"".join(request.characters for request in burst_requests),
        burst,
        "characters received for the burst",
    )
    check.equal("SER-007", [r for r in burst_requests if r.has_event], [], "requests with an event")
    for count, characters in later_bursts.items():
        check.equal(
            "SER-007", later_received[count], characters, f"characters for a burst of {count}"
        )
    for request in all_requests:
        check.equal("SER-021", request.size, 3 + request.count, "Size of a received request")
    for response in responses:
        check.equal("SER-021", response.size, 3, "Size of a transmit response")
    check.true(
        "SER-022",
        all(request.size <= serial.max_request for request in burst_requests),
        f"every request of the burst is at most MAX_REQUEST_PAYLOAD_SIZE ({serial.max_request})",
    )
    check.true("SER-022", len(burst_requests) > 1, "the burst takes more than one request")


# TS-WIRE-SER-009  Break generated and detected  [Mandatory when present]
# Covers: SER-008, SER-023
# Needs: usb-host, uart-peer
def test_break_generated_and_detected(uart_line: UartLine, check: Checks) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).

    # Steps
    # 1. Send a Serial request with operation byte 0x01 and Character Count 0, twice.  Capture
    #    the TX line.
    break_responses = [uart_line.generate_break(), uart_line.generate_break()]
    uart_line.collect()
    breaks_on_tx = uart_line.breaks_on_tx()
    characters_on_tx = uart_line.capture() if uart_line.agent else b""

    # 2. Inject 'ab', a break, then 'cd' on RX.  Answer every Device request with ACK.
    uart_line.clear()
    uart_line.inject(b"ab")
    uart_line.inject_break()
    uart_line.inject(b"cd")
    received = uart_line.collect()

    # Checks
    for response in break_responses:
        check.true("SER-008", is_ack(response), "response to Generate Break is ACK")
        check.equal("SER-008", accepted_character_count(response), 0, "its Accepted Count")
    check.equal("SER-008", breaks_on_tx, 2, "breaks on the TX line, one per request")
    check.equal("SER-008", characters_on_tx, b"", "characters sent with the breaks")
    check.equal("SER-023", received.breaks, 1, "requests with Break detected set")
    check.equal("SER-023", received.characters, b"abcd", "Character Data around the break")


# TS-WIRE-SER-013  Serial throughput soak  [Recommended]
# Covers: SER-012
# Needs: usb-host, uart-peer
@pytest.mark.slow
def test_serial_throughput_soak(
    link: WireInterface,
    serial: SerialChannel,
    uart: UartSettings,
    uart_line: UartLine,
    check: Checks,
) -> None:
    # Setup
    #   A Serial channel is enabled; the line runs at the highest rate that apply accepts.
    write_and_apply_configuration(link, serial, serial_configuration(uart.highest_baud))
    sent, injected, in_order, bad_rounds = b"", b"", b"", []

    # Steps
    # 1. Run 600 rounds.  In each round inject 64 characters on RX and send a 64-character
    #    transmit request.  Answer every Device request with ACK.
    for round_number in range(SOAK_ROUNDS):
        to_inject = bytes((round_number + position) % 256 for position in range(SOAK_CHARACTERS))
        to_send = bytes(255 - character for character in to_inject)  # differs from to_inject
        uart_line.inject(to_inject)
        response = uart_line.transmit(to_send)
        injected, sent = injected + to_inject, sent + to_send
        in_order += to_inject + to_send
        if not (
            response.status == Status.SUCCESS
            and is_ack(response)
            and accepted_character_count(response) == SOAK_CHARACTERS
        ):
            bad_rounds.append(round_number)
        if round_number % COLLECT_EVERY == COLLECT_EVERY - 1:
            uart_line.collect(SHORT_QUIET_S)

    # 2. Compare the TX line and the received characters with the sequences that were sent and
    #    injected.
    uart_line.collect()
    on_tx, received = uart_line.capture(), uart_line.received.characters
    # A loopback transmits what it injects, so both sequences are everything, in the order sent.
    expected_on_tx, expected_received = (
        (sent, injected) if uart_line.agent else (in_order, in_order)
    )

    # Checks
    check.equal("SER-012", bad_rounds, [], "rounds whose transmit response was not ACK with 64")
    check.equal("SER-012", on_tx, expected_on_tx, "characters on the TX line")
    check.equal("SER-012", received, expected_received, "characters received")


# TS-WIRE-SER-014  Reserved bits in serial messages  [Recommended]
# Covers: SER-028
# Needs: usb-host, uart-peer
def test_reserved_bits_in_serial_messages(
    uart: UartSettings, uart_line: UartLine, check: Checks
) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).

    # Steps
    # 1. Capture Serial requests while injecting characters, a break and a carrier change.
    #    (A carrier change needs carrier detect and a peer that can drop it.)
    uart_line.inject(b"hello")
    uart_line.inject_break()
    if uart.carrier_detect and hasattr(uart_line.agent, "drop_carrier"):
        uart_line.agent.drop_carrier()
    received = uart_line.collect()

    # 2. Capture Serial responses while sending transmit requests.
    responses = [uart_line.transmit(characters) for characters in (b"a", b"bc")]
    received = uart_line.collect()

    # Checks
    for request in received.requests:
        check.equal(
            "SER-028",
            request.operation & RESERVED_OPERATION_BITS,
            0,
            "bits 7:4 of byte 0 of a request the Device sent",
        )
    for response in responses:
        check.equal(
            "SER-028",
            response.payload[0] & RESERVED_RESPONSE_BITS,
            0,
            "bits 7:1 of byte 0 of a response",
        )


# TS-WIRE-SER-016  Receive overrun event  [Optional]
# Covers: SER-009
# Needs: usb-host, uart-peer
# Gate: the device config sets `rx_buffer`, and the peer is an agent.
@pytest.mark.requires("receive_buffer")
def test_receive_overrun_event(uart: UartSettings, uart_line: UartLine, check: Checks) -> None:
    # Setup
    #   A Serial channel is enabled.  The receive buffer holds C characters (`rx_buffer`).
    buffer_size = uart.rx_buffer
    injected = byte_pattern(buffer_size + 12)
    later = b"vwxyz"

    # Steps
    # 1. Inject C + 12 characters on RX while the host does not read Bulk IN.
    uart_line.inject(injected)

    # 2. Read Bulk IN and answer each request.  Inject 5 more characters.
    first = list(uart_line.collect().requests)
    uart_line.clear()
    uart_line.inject(later)
    second = uart_line.collect()

    # Checks
    characters = b"".join(request.characters for request in first)
    overruns = [request for request in first if request.is_overrun]
    check.true("SER-009", injected.startswith(characters), "received characters are a prefix")
    check.equal("SER-009", [request.count for request in overruns], [0], "overrun requests")
    check.equal("SER-009", second.characters, later, "characters injected after the overrun")
    check.equal("SER-009", second.events, [], "event requests after the overrun")


# TS-WIRE-SER-017  Carrier-down event  [Optional]
# Covers: SER-024
# Needs: usb-host, uart-peer
# Gate: the Device supports carrier detect (`carrier_detect`).
@pytest.mark.requires("carrier_detect")
def test_carrier_down_event(uart_line: UartLine, check: Checks) -> None:
    # Setup
    #   A Serial channel is enabled with the base configuration (fixture `serial`).
    #   The Device supports carrier detect (`carrier_detect`).

    # Steps
    # 1. Drop the carrier input.  Capture Bulk IN.
    uart_line.agent.drop_carrier()
    uart_line.collect()
    after_drop = list(uart_line.received.requests)

    # 2. Inject 'xy' on RX.
    uart_line.inject(b"xy")
    uart_line.collect()

    # Checks
    carrier_requests = [request for request in after_drop if request.is_carrier_down]
    check.equal("SER-024", [r.count for r in carrier_requests], [0], "Carrier down requests")
    check.equal("SER-024", uart_line.received.characters, b"xy", "characters after the event")


# TS-WIRE-SER-019  Loopback returns transmitted characters  [Mandatory when present]
# Covers: SER-030
# Needs: usb-host
# Gate: the UART peer is a loopback (device config `peer: loopback`).
@pytest.mark.requires("loopback_peer")
def test_loopback_returns_transmitted_characters(
    link: WireInterface,
    serial: SerialChannel,
    uart: UartSettings,
    uart_line: UartLine,
    check: Checks,
) -> None:
    # Setup
    #   A Serial channel is enabled; TX is wired back to RX (`peer: loopback`).
    rates = [115200, uart.lowest_baud, uart.highest_baud]
    rates = sorted(set(baud_rates_covered(uart, ()) + [r for r in rates if uart.accepts_baud(r)]))

    # Steps
    # 1. At 115200 baud send transmit requests of 1, 64 and 200 characters of known,
    #    non-repeating content.  Answer every Device request with ACK and Accepted Character
    #    Count equal to its Character Count.
    # 2. Repeat at the lowest and at the highest listed baud rate.
    returned = {}
    sent = byte_pattern(1 + 64 + 200)
    for rate in rates:
        write_and_apply_configuration(link, serial, serial_configuration(rate))
        uart_line.clear()
        position = 0
        for count in (1, 64, 200):
            uart_line.transmit_in_requests(sent[position : position + count])
            position += count
        returned[rate] = uart_line.collect().characters

    # Checks
    for rate, characters in returned.items():
        check.equal("SER-030", characters, sent, f"characters returned at {rate} baud")


# TS-WIRE-SER-020  Agent traffic is independent of transmit  [Mandatory when present]
# Covers: SER-031
# Needs: usb-host, uart-peer
# Gate: the UART peer is an agent (device config `peer: agent`).
@pytest.mark.requires("agent_peer")
def test_agent_traffic_is_independent_of_transmit(uart_line: UartLine, check: Checks) -> None:
    # Setup
    #   A Serial channel is enabled; TX goes to an agent (`peer: agent`), which the uart-peer plays.
    command = b"\xa0" * 10  # distinct from anything the agent says
    runs = {  # name: (what the host transmits, what the agent sends)
        "answer of 0 characters": (command, b""),
        "answer of 10 characters": (command, byte_pattern(10)),
        "answer of 500 characters": (command, byte_pattern(500)),
        "agent speaks first": (b"", byte_pattern(100)),
        "both at once": (b"\xb0" * 100, byte_pattern(100)),
    }

    # Steps
    # 1. Transmit a 10-character command.  Have the agent answer with 0, 10 and 500 characters
    #    in three separate runs.
    # 2. Have the agent send 100 characters while the host transmits nothing.
    # 3. Have the agent send 100 characters while the host transmits 100 characters.
    # 4. Answer every Device request with ACK.
    results = {}
    for name, (host_transmits, agent_sends) in runs.items():
        uart_line.clear()
        if host_transmits:
            uart_line.transmit(host_transmits)
        if agent_sends:
            uart_line.agent.send(agent_sends)
        results[name] = uart_line.collect()

    # Checks
    for name, (host_transmits, agent_sends) in runs.items():
        received = results[name]
        check.equal("SER-031", received.characters, agent_sends, f"characters received: {name}")
    check.equal(
        "SER-031", results["answer of 0 characters"].requests, [], "requests received: 0-answer"
    )
