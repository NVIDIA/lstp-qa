# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run, reliability: damaged transfers, halts and USB resets, and the recovery from each.

Test spec: TS-WIRE-RAS-001, 002, 003, 004, 005, 006, 007, 008, 009, 010, 023.

Every case ends with the one request that proves the Device still serves: a Channel 0 Short Read
of OBMF_VER, answered with channel 0, RqResp=1, status 0x00 and data 00 01 (``VERSION_1_0``).
The suite treats the recovery sequence in USB class specification §8.2 as normative even
though the appendix is informative.
"""

from __future__ import annotations

import pytest
from utils.checks import Checks
from utils.obmf.channel0 import find_writable_address, read_register, write_register
from utils.obmf.discovery import read_obmf_ver_response
from utils.obmf.faults import (
    Fault,
    Reset,
    answer_status,
    clear_both_halts,
    clear_halt_on,
    cut_write_short,
    inject,
    interface_class_codes,
    malformed_frames,
    port_resets_while_transfer_is_open,
    read_first_packet_only,
    reset_device_by,
    send_oversized_write,
)
from utils.obmf.gpio import InterruptMode, count_interrupt_notifies, set_interrupts
from utils.obmf.messages import Message, send_request, short_read
from utils.obmf.multichannel import DataChannels, read_state, send_valid_requests
from utils.params import SILENCE_WINDOW_S
from utils.stimulus import PinDriver
from utils.usb.usb import WireInterface

VERSION_1_0 = b"\x00\x01"
BEFORE = b"\x5a" * 8  # what the test location holds before a fault
POISON = b"\xa5" * 8  # what a fault must never write
ALL_THREE = ("gpio_channel", "i2c_controller_channel", "serial_channel")
EXTRA_BYTES = 40


def is_version_answer(response: Message) -> bool:
    """channel 0, RqResp=1, status 0x00 and data 00 01"""
    return (
        response.channel == 0
        and response.rq_resp == 1
        and response.status == 0x00
        and response.data == VERSION_1_0
    )


# TS-WIRE-RAS-001  Endpoint halt recovery  [Mandatory]
# Covers: RAS-001
# Needs: usb-host
def test_endpoint_halt_recovery(link: WireInterface, on_simulator: bool, check: Checks) -> None:
    # Setup
    #   The Device is enumerated and answers Channel 0.
    check.equal("RAS-001", link.bulk_out_halted(), False, "Bulk OUT halted before the fault")

    # Steps
    # 1. Send one Bulk OUT transfer of wMaxWrTransferSize + wMaxPacketSize bytes.
    #    The Device can ACK the last packet before it halts. Inspect the endpoint itself.
    try:
        stalled = inject(link, Fault.OVERSIZED_TRANSFER)
        halted = link.bulk_out_halted()
    finally:
        # 2. Send CLEAR_FEATURE(ENDPOINT_HALT) to Bulk OUT and to Bulk IN.
        clear_both_halts(link)
    still_halted = link.bulk_out_halted()

    # 3. Send an OBMF_VER Short Read. Read Bulk IN for the silence window.
    response = read_obmf_ver_response(link)
    leftover = link.bulk_in_messages(SILENCE_WINDOW_S)

    # Checks
    # USB class §§5.2 and 8.1 do not forbid a silent drop. The simulator models a halt.
    if on_simulator or stalled:
        check.true("RAS-001", halted, "Bulk OUT halted after the oversized transfer")
    check.equal(
        "RAS-001",
        still_halted,
        False,
        f"Bulk OUT halted after clear (halted before clear: {halted})",
    )
    check.true("RAS-001", is_version_answer(response), "the response to the OBMF_VER read")
    check.equal("RAS-001", len(leftover), 0, "further messages on Bulk IN")
    if not (on_simulator or stalled or halted):
        pytest.skip("the Device silently dropped the transfer; no Bulk OUT halt to recover from")


# TS-WIRE-RAS-002  Port and bus reset recovery  [Mandatory]
# Covers: RAS-002
# Needs: usb-host
def test_port_and_bus_reset_recovery(link: WireInterface, check: Checks):
    # Setup
    #   The bench can issue a USB port reset and a USB bus reset.
    interface_codes = []
    answers = []

    # Steps
    for kind in (Reset.PORT, Reset.BUS):
        # 1. Reset the Device and wait for it to enumerate again.
        reset_device_by(kind, link)

        # 2. Send an OBMF_VER Short Read.
        interface_codes.append(interface_class_codes(link))
        answers.append(is_version_answer(read_obmf_ver_response(link)))

    # Checks
    check.equal(
        "RAS-002", interface_codes, [(0xEF, 0x09, 0x01)] * 2, "class codes after each reset"
    )
    check.equal("RAS-002", answers, [True, True], "OBMF_VER answered after each reset")


# TS-WIRE-RAS-003  Interrupted transfer is discarded  [Mandatory]
# Covers: RAS-003, RAS-014
# Needs: usb-host
def test_interrupted_transfer_is_discarded(link: WireInterface, check: Checks):
    # Setup
    #   A writable test location holds a known value.
    #   A bus reset alone is issued, and the value the location holds after it is read: a reset
    #   may clear the location, and that is not a write by the cut transfer.
    location = find_writable_address(link, len(BEFORE))
    write_register(link, location, BEFORE)
    reset_device_by(Reset.BUS, link)
    after_reset_alone = read_register(link, location, len(BEFORE))
    write_register(link, location, BEFORE)
    responses_before_next_message: list[int] = []
    locations_after: list[bytes] = []
    versions: list[bool] = []
    leftovers: list[int] = []

    # Steps
    for recovery in ("halt clear", "bus reset"):
        for packets in (2, 2.5):  # case A: whole packets only, case B: stops inside the payload
            # 1. Send the cut transfer: no short packet, no zero-length packet.
            write_register(link, location, BEFORE)
            cut_write_short(link, location, packets=packets)

            # 2. Recover, read Bulk IN for the silence window, send OBMF_VER, read the location.
            if recovery == "halt clear":
                clear_both_halts(link)
            else:
                reset_device_by(Reset.BUS, link)
            responses_before_next_message.append(len(link.bulk_in_messages(SILENCE_WINDOW_S)))
            versions.append(is_version_answer(read_obmf_ver_response(link)))
            leftovers.append(len(link.bulk_in_messages(SILENCE_WINDOW_S)))
            locations_after.append(read_register(link, location, len(BEFORE)))

    # Checks
    check.equal("RAS-003", responses_before_next_message, [0] * 4, "responses to the cut transfers")
    check.equal(
        "RAS-003",
        locations_after,
        [BEFORE, BEFORE, after_reset_alone, after_reset_alone],
        "the test location after each recovery",
    )
    check.equal("RAS-014", versions, [True] * 4, "the OBMF_VER response after each recovery")
    check.equal("RAS-014", leftovers, [0] * 4, "further messages after the OBMF_VER response")


# TS-WIRE-RAS-004  Short header is discarded  [Mandatory]
# Covers: RAS-004
# Needs: usb-host
def test_short_header_is_discarded(link: WireInterface, check: Checks):
    # Setup
    #   The Device is enumerated and answers Channel 0.

    # Steps
    # 1. Send Bulk OUT transfers of 1, 2 and 3 bytes, each ended by its short packet.
    answered = []
    for length in (1, 2, 3):
        link.send_message(b"\x00" * length)
        answered.append(len(link.bulk_in_messages(SILENCE_WINDOW_S)))

    # 2. Send an OBMF_VER Short Read.
    version = read_obmf_ver_response(link)

    # Checks
    check.equal("RAS-004", answered, [0, 0, 0], "responses to the three short transfers")
    check.true("RAS-004", is_version_answer(version), "the response to the OBMF_VER read")


# TS-WIRE-RAS-005  Oversized message is not executed  [Mandatory]
# Covers: RAS-005
# Needs: usb-host
def test_oversized_message_is_not_executed(link: WireInterface, check: Checks):
    # Setup
    #   A writable test location holds a known value.
    location = find_writable_address(link, len(POISON))
    write_register(link, location, BEFORE)

    # Steps
    # 1. Send one transfer of wMaxWrTransferSize + wMaxPacketSize bytes whose payload is a Short
    #    Write of 0xA5 bytes to the test location. A stall and a silent drop are both accepted.
    send_oversized_write(link, location, POISON)

    # 2. Recover with CLEAR_FEATURE(ENDPOINT_HALT) on both bulk endpoints.
    clear_both_halts(link)

    # 3. Read the test location, then send an OBMF_VER Short Read.
    held = read_register(link, location, len(POISON))
    version = read_obmf_ver_response(link)

    # Checks
    check.equal("RAS-005", held, BEFORE, "the test location after the oversized transfer")
    check.true("RAS-005", is_version_answer(version), "the response to the OBMF_VER read")


# TS-WIRE-RAS-006  Unexpected zero-length packet  [Mandatory]
# Covers: RAS-006
# Needs: usb-host
def test_unexpected_zero_length_packet(link: WireInterface, check: Checks):
    # Setup
    #   No message is in progress.

    # Steps
    # 1. Send a zero-length transfer on Bulk OUT.
    link.send_zlp()

    # 2. Wait for the silence window, then send an OBMF_VER Short Read.
    link.bulk_in_messages(SILENCE_WINDOW_S)
    version = read_obmf_ver_response(link)

    # Checks
    check.true("RAS-006", is_version_answer(version), "the response to the OBMF_VER read")


# TS-WIRE-RAS-007  Malformed request handling  [Mandatory]
# Covers: RAS-007
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_malformed_request_handling(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   Every channel is enabled. The seed is recorded so a failure can be replayed.
    seed = 20261208
    state_before = read_state(link, channels)
    wrong_statuses: list[str] = []
    versions: list[bool] = []

    # Steps
    # 1. Send every kind of malformed frame in seeded random order, each with a valid
    #    OBMF_VER Short Read after it.
    for frame in malformed_frames(channels, seed):
        link.send_message(frame.request)
        own_answers = link.bulk_in_messages(SILENCE_WINDOW_S)
        if frame.expected_status is None:
            if own_answers:
                wrong_statuses.append(f"{frame.kind}: answered, expected silence")
        elif answer_status(own_answers) != frame.expected_status:
            wrong_statuses.append(f"{frame.kind}: expected status {frame.expected_status:#04x}")
        versions.append(is_version_answer(read_obmf_ver_response(link)))

    # 2. Read the registers, configurations and EEPROM again.
    state_after = read_state(link, channels)
    leftover = link.bulk_in_messages(SILENCE_WINDOW_S)

    # Checks
    check.equal("RAS-007", wrong_statuses, [], "malformed frames answered with the wrong status")
    check.true("RAS-007", all(versions), "every OBMF_VER read after a malformed frame")
    check.equal("RAS-007", state_after.differences_from(state_before), [], "state before and after")
    check.equal("RAS-007", len(leftover), 0, "messages left on Bulk IN")


# TS-WIRE-RAS-008  Service after fault  [Mandatory]
# Covers: RAS-008
# Needs: usb-host
@pytest.mark.requires(*ALL_THREE)
def test_service_after_fault(link: WireInterface, channels: DataChannels, check: Checks):
    # Setup
    #   GPIO, I2C Controller and Serial are enabled.
    state_before = read_state(link, channels)
    problems: list[str] = []

    # Steps
    for fault in Fault:
        # 1. Inject one fault.
        inject(link, fault)

        # 2. Send CLEAR_FEATURE(ENDPOINT_HALT) to both bulk endpoints.
        clear_both_halts(link)

        # 3. Send an OBMF_VER Short Read and one request on each data channel.
        if not is_version_answer(read_obmf_ver_response(link)):
            problems.append(f"{fault.name}: OBMF_VER")
        problems += [
            f"{fault.name}: {which} status {response.status:#04x}"
            for which, response in send_valid_requests(link, channels).items()
            if response.status != 0x00
        ]

    # 4. Read CHANNEL_ENABLED of every channel, the EEPROM and the configurations.
    state_after = read_state(link, channels)
    leftover = link.bulk_in_messages(SILENCE_WINDOW_S)

    # Checks
    check.equal("RAS-008", problems, [], "requests that failed after a fault")
    check.equal("RAS-008", state_after.differences_from(state_before), [], "state before and after")
    check.equal("RAS-008", len(leftover), 0, "messages left on Bulk IN")


# TS-WIRE-RAS-009  Halt clear discards an abandoned response  [Mandatory]
# Covers: RAS-013
# Needs: usb-host
def test_halt_clear_discards_an_abandoned_response(link: WireInterface, check: Checks):
    # Setup
    #   A long read (wMaxPacketSize + 40 bytes) has a response of more than one packet.
    length = link.max_packet_size + EXTRA_BYTES
    reference = send_request(link, short_read(0x00, length)).data

    # Steps
    # 1. Send the same read again and read only the first packet of the response.
    read_first_packet_only(link, 0x00, length)

    # 2. Send CLEAR_FEATURE(ENDPOINT_HALT) to Bulk IN and read Bulk IN for the silence window.
    clear_halt_on(link, "bulk-in")
    stale = link.bulk_in_messages(SILENCE_WINDOW_S)

    # 3. Send the same read a third time and read the response to its end.
    again = send_request(link, short_read(0x00, length))

    # Checks
    check.equal("RAS-013", len(stale), 0, "messages on Bulk IN after the clear")
    check.equal("RAS-013", (again.status, again.data), (0x00, reference), "the third response")


# TS-WIRE-RAS-010  USB reset during an active transfer  [Mandatory]
# Covers: RAS-015
# Needs: usb-host
def test_usb_reset_during_an_active_transfer(link: WireInterface, check: Checks):
    # Setup
    #   The Device is enumerated and answers Channel 0.
    answers: dict[str, bool] = {}
    leftovers: dict[str, int] = {}

    # Steps
    for case in ("A", "B"):
        # 1. Case A: two full Bulk OUT packets, no short packet. Case B: a response longer than
        #    wMaxPacketSize with only its first packet read. Issue a USB port reset.
        port_resets_while_transfer_is_open(link, case)

        # 2. Watch Bulk IN for a silence window on either side of the OBMF_VER Short Read.
        before = link.bulk_in_messages(SILENCE_WINDOW_S, allow_unfinished=True)
        answers[case] = is_version_answer(read_obmf_ver_response(link))
        after = link.bulk_in_messages(SILENCE_WINDOW_S, allow_unfinished=True)

        # A late tail can look like a Device request (RqResp=0). Count it before the next
        # reset clears the messages passed over while waiting for the OBMF_VER reply.
        leftovers[case] = len(before) + len(link.passed_over) + len(after)

    # Checks
    check.equal("RAS-015", answers, {"A": True, "B": True}, "OBMF_VER answered in each case")
    check.equal(
        "RAS-015", leftovers, {"A": 0, "B": 0}, "extra messages or interrupted message fragments"
    )


# TS-WIRE-RAS-023  Interrupt endpoint halt recovery  [Mandatory when present]
# Covers: RAS-026
# Needs: usb-host, pin-driver
# Gate: the Device has an Interrupt IN endpoint and a GPIO input that can raise interrupts.
@pytest.mark.requires("interrupt_in", "gpio_interrupts")
def test_interrupt_endpoint_halt_recovery(
    link: WireInterface, channels: DataChannels, pin_driver: PinDriver, check: Checks
):
    # Setup
    #   An input pin that can raise interrupts is controlled by the pin driver.
    pin = channels.gpio.interrupt_pins[0]

    # Steps
    # 1. Configure the pin with Set Interrupt Config 3 (Rising Edge).
    set_interrupts(link, channels.gpio, [pin], InterruptMode.RISING_EDGE)

    # 2. Send CLEAR_FEATURE(ENDPOINT_HALT) to the Interrupt IN endpoint with no notification
    #    pending. Read Interrupt IN for the silence window.
    clear_halt_on(link, "interrupt-in")
    quiet = link.interrupt_in_transfers(SILENCE_WINDOW_S)

    # 3. Toggle the pin low then high. Read Interrupt IN.
    pin_driver.pulse(pin)
    after_edge = link.interrupt_in_transfers(SILENCE_WINDOW_S)

    # Checks
    check.equal(
        "RAS-026", count_interrupt_notifies(quiet, channels.gpio), 0, "step 2 notifications"
    )
    check.equal(
        "RAS-026", count_interrupt_notifies(after_edge, channels.gpio), 1, "step 3 notifications"
    )
