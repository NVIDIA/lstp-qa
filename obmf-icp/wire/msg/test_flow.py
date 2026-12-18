# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Wire run: how requests flow when several are in flight, and when a channel is in trouble.

Test spec: TS-WIRE-MSG-010, 011, 012, 022.

Only MSG-010 sends a second request on an already busy channel. Other bursts still
require one response per request.

The cases that need equipment are in ``manual/msg/test_flow.py``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.obmf.channel0 import read_channel_list
from utils.obmf.defects import empty_request, oversized_request
from utils.obmf.errors import ObmfError
from utils.obmf.gpio import GpioChannel, get_values, get_values_request, response_pin_indexes
from utils.obmf.gpio_inputs import require_input_pins
from utils.obmf.messages import (
    RESPONSE_WAIT_S,
    Message,
    Status,
    frame,
    parse_message,
    send_back_to_back,
    send_request,
    send_timed_request,
    short_read,
    short_write,
)
from utils.obmf.registers import (
    channel_name_address,
    channel_name_preserved,
    disable_channel,
    read_channel_limits,
    read_channel_name,
)
from utils.obmf.serial import (
    TRANSMIT_HEADER_SIZE,
    SerialChannel,
    accepted_character_count,
    is_ack,
    rejected_configuration,
    transmit,
    transmit_request,
)
from utils.obmf.serial_line import ack_response, parse_serial_request
from utils.params import IDLE_WINDOW_S, RESPONSE_BOUND_S
from utils.usb.usb import WireInterface

ROUNDS = 20  # requests of each kind in TS-WIRE-MSG-011
ORDER_ROUNDS = 150  # pairs of requests in TS-WIRE-MSG-012
LONGEST_SERIAL_TEXT = 64
UNKNOWN_COMMAND = 0xFF


def same_channel_pair(
    link: WireInterface, first: bytes, second: bytes
) -> tuple[Message, Message | None]:
    """Core §3.2 #15: only the first request is guaranteed a response. Replies have no tag."""
    link.send_message(first)
    link.send_message(second)
    replies = [parse_message(packet.data) for packet in link.bulk_in_messages(RESPONSE_WAIT_S)]
    if len(replies) not in (1, 2):
        raise ObmfError(f"MSG-012: expected one or two replies, received {len(replies)}")
    for reply in replies:
        if not reply.rq_resp or reply.channel != first[0] or reply.size != len(reply.payload):
            raise ObmfError(f"MSG-012: invalid reply on channel {first[0]}: {reply.raw.hex()}")
    return replies[0], replies[1] if len(replies) == 2 else None


# TS-WIRE-MSG-010  One outstanding request per channel  [Mandatory]
# Covers: MSG-012
# Needs: usb-host
@pytest.mark.requires("gpio_channel")
def test_one_outstanding_request_per_channel(
    link: WireInterface,
    enabled_gpio: GpioChannel,
    check: Checks,
    record_property: Callable[[str, object], None],
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   Every channel is enabled with its default configuration (fixture `default_configuration`).
    channel = read_channel_list(link)[0]
    gpio = enabled_gpio
    if require_input_pins(gpio) < 2:
        pytest.skip("MSG-012 needs two input pins that fit one GPIO Get Values request")
    name_address = channel_name_address(channel)
    first_name, second_name = b"\x11" * 8, b"\x22" * 8
    one_pin, two_pins = gpio.input_pins[:1], gpio.input_pins[:2]

    with channel_name_preserved(link, channel):
        # Steps
        # 1. Without waiting for a response, send two Short Writes of 8 bytes to CHANNEL_NAME
        #    (0x11 x 8, then 0x22 x 8). Read the replies and CHANNEL_NAME.
        first_write, second_write = same_channel_pair(
            link, short_write(name_address, first_name), short_write(name_address, second_name)
        )
        name = read_channel_name(link, channel)[:8]

        # 2. On a GPIO channel send Get Values for one pin and then Get Values for two pins,
        #    without waiting. Read the replies.
        first_get, second_get = same_channel_pair(
            link, get_values_request(gpio, one_pin), get_values_request(gpio, two_pins)
        )

        # 3. Send a Short Read of OBMF_VER and a GPIO Get Values for one pin.
        after = [send_request(link, short_read(0, 2)), get_values(link, gpio, one_pin)]

    # Checks
    # A Device may answer the first request before the second arrives. Then both are
    # answered with Status 0x00 and the attempt did not exercise the rule: it is recorded, not
    # failed.
    attempts = (
        ("CHANNEL_NAME writes", first_write, second_write),
        ("GPIO Get Values", first_get, second_get),
    )
    for what, first, second in attempts:
        exercised = second is None or second.status == Status.NOT_READY
        record_property(f"exercised: {what}", exercised)
        check.equal("MSG-012", first.status, Status.SUCCESS, f"{what}: first request")
        if second is None:
            continue
        check.one_of(
            "MSG-012", second.status, {Status.NOT_READY, Status.SUCCESS}, f"{what}: second"
        )
        if exercised:
            check.equal(
                "MSG-012", (second.size, second.payload), (0, b""), f"{what}: busy has no data"
            )
    both_written = second_write is not None and second_write.status == Status.SUCCESS
    both_read = second_get is not None and second_get.status == Status.SUCCESS
    expected_name = second_name if both_written else first_name
    check.equal("MSG-012", name, expected_name, "CHANNEL_NAME holds the last accepted write")
    check.equal("MSG-012", response_pin_indexes(first_get), list(one_pin), "first GPIO reply")
    if both_read:
        check.equal(
            "MSG-012", response_pin_indexes(second_get), list(two_pins), "second GPIO reply"
        )
    for response in after:
        check.equal("MSG-012", response.status, Status.SUCCESS, "request after the pairs")
    if both_written and both_read and not check.failures():
        pytest.skip("MSG-012 not exercised: both requests succeeded in each pair")


# TS-WIRE-MSG-011  Channels do not affect each other  [Mandatory]
# Covers: MSG-013
# Needs: usb-host
@pytest.mark.requires("gpio_channel", "serial_channel")
def test_channels_do_not_affect_each_other(
    link: WireInterface, enabled_gpio: GpioChannel, enabled_serial: SerialChannel, check: Checks
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   A Serial channel and a GPIO channel are enabled.
    #   The specification does not say whether "one outstanding request" and the independence
    #   of channels apply per channel or per interface (open question to the program).  This
    #   test takes the per-channel reading: a fault on the Serial channel must not slow or
    #   fail the GPIO channel.
    gpio = enabled_gpio
    require_input_pins(gpio)
    serial = enabled_serial
    serial_limits = read_channel_limits(link, serial)
    one_pin = gpio.input_pins[:1]
    get_one_pin = get_values_request(gpio, one_pin)
    healthy: list[tuple[Message, float]] = []  # (response, seconds) of the healthy channel

    # Steps
    # 1. Write a Serial configuration the Device rejects (UART_SPEED_HZ = 0) and set
    #    APPLY_CONFIGURATION, so that CONFIGURATION_VALID is 0.
    faulted_transmits = []
    with rejected_configuration(link, serial):
        # 2. Twenty times, alternate a Serial transmit and a GPIO Get Values.
        for _ in range(ROUNDS):
            faulted_transmits.append(transmit(link, serial, b"A"))
            healthy.append(send_timed_request(link, get_one_pin))

        # 3. Between GPIO Get Values requests send an empty request, a request with command 0xFF
        #    and an oversized Serial request.
        faulted_requests = [
            empty_request(serial.number),
            frame(serial.number, bytes([UNKNOWN_COMMAND])),
            oversized_request(serial, serial_limits),
        ]
        for request in faulted_requests:
            send_request(link, request)
            healthy.append(send_timed_request(link, get_one_pin))

    # 4. Write a valid Serial configuration and apply it (leaving the block above did that).
    #    Disable the GPIO channel. Send a Serial transmit.
    disable_channel(link, gpio)
    serial_after = send_timed_request(link, transmit_request(serial, b"A"))

    # Checks
    for response, seconds in [*healthy, serial_after]:
        check.equal("MSG-013", response.status, Status.SUCCESS, "healthy channel: Status")
        check.at_most("MSG-013", seconds, RESPONSE_BOUND_S, "healthy channel: response time")
    for response in faulted_transmits:
        check.true("MSG-013", response.status != Status.SUCCESS, "faulted channel: Status is not 0")


def acknowledge_echo(
    link: WireInterface, serial: SerialChannel, message: Message, expected: bytearray
) -> None:
    """Only actual loopback characters are exempt from the final silence check."""
    request = parse_serial_request(message)
    if request.operation or not request.count or not expected.startswith(request.characters):
        pytest.fail(f"MSG-014: unexpected Serial request: {message.raw.hex(' ')}")
    del expected[: request.count]
    link.send_message(ack_response(serial, request))


# TS-WIRE-MSG-012  Responses arrive in order, none lost or repeated  [Mandatory]
# Covers: MSG-014
# Needs: usb-host
@pytest.mark.slow
@pytest.mark.requires("gpio_channel", "serial_channel")
def test_responses_arrive_in_order_none_lost_or_repeated(
    link: WireInterface,
    enabled_gpio: GpioChannel,
    enabled_serial: SerialChannel,
    device: DeviceConfig,
    check: Checks,
) -> None:
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    #   A Serial channel and a GPIO channel are enabled.
    gpio = enabled_gpio
    serial = enabled_serial
    inputs = gpio.input_pins
    # A Get Values names as many pins as both size limits allow (the helper skips with none).
    most_pins = require_input_pins(gpio)
    if serial.max_request < TRANSMIT_HEADER_SIZE + LONGEST_SERIAL_TEXT:
        pytest.skip("MSG-014 needs a Serial request that holds 64 characters")
    loopback = device.uart is not None and device.uart.peer == "loopback"
    expected_echo = bytearray()
    rounds: list[tuple[list[int], bytes, list[Message]]] = []

    # Steps
    # 1. 150 times: send one GPIO Get Values (pin list varies) and one Serial transmit
    #    (1 to 64 characters, content varies), without waiting between them.
    # 2. Read both responses of each round.
    for round_number in range(ORDER_ROUNDS):
        pins = list(inputs[: 1 + round_number % most_pins])
        text = bytes([round_number]) * (1 + round_number % LONGEST_SERIAL_TEXT)
        responses = send_back_to_back(
            link, get_values_request(gpio, pins), transmit_request(serial, text)
        )
        rounds.append((pins, text, responses))
        if loopback:
            expected_echo.extend(text)
            # A passed-over echo still needs an ACK before the next one can arrive.
            for bulk in link.passed_over:
                request = parse_message(bulk.data)
                if request.channel != serial.number or request.rq_resp:
                    pytest.fail(f"MSG-014: unexpected message during the pairs: {bulk.data.hex()}")
                acknowledge_echo(link, serial, request, expected_echo)
            link.passed_over.clear()

    # 3. After the last round read Bulk IN for {IDLE_WINDOW}.  A UART wired as a loopback sends
    #    the characters back as requests of its own; only that channel may do so.
    leftover = []
    for bulk in link.bulk_in_messages(IDLE_WINDOW_S):
        message = parse_message(bulk.data)
        if loopback and message.channel == serial.number and not message.rq_resp:
            acknowledge_echo(link, serial, message, expected_echo)
        else:
            leftover.append(message)

    # Checks
    check.equal("MSG-014", sum(len(pair) for _, _, pair in rounds), 2 * ORDER_ROUNDS, "responses")
    # Ordering is per channel (Core §3.3). Either channel may be first in a pair.
    expected = sorted([gpio.number, serial.number])
    for number, (pins, text, pair) in enumerate(rounds, start=1):
        where = f"round {number}"
        actual = sorted(reply.channel for reply in pair)
        check.equal("MSG-014", actual, expected, f"{where}: one response per channel")
        if actual != expected:
            continue
        by_channel = {reply.channel: reply for reply in pair}
        get, tx = by_channel[gpio.number], by_channel[serial.number]
        check.equal("MSG-014", get.status, Status.SUCCESS, f"{where}: GPIO status")
        check.equal("MSG-014", response_pin_indexes(get), pins, f"{where}: GPIO pin indexes")
        check.equal("MSG-014", tx.status, Status.SUCCESS, f"{where}: Serial status")
        if tx.status == Status.SUCCESS:
            check.true("MSG-014", is_ack(tx), f"{where}: Serial ACK")
            check.equal(
                "MSG-014", accepted_character_count(tx), len(text), f"{where}: Serial characters"
            )
    check.equal("MSG-014", leftover, [], "Bulk IN after the last round")
