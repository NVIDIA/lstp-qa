# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Soak, abuse, latency and throughput traffic, for the stress and security test cases.

The spec states no soak, latency or throughput number; the figures live in ``utils/params.py`` and
are program placeholders (open question OQ-17).

"""

from __future__ import annotations

import math
import random
import struct
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from utils.device_i2c import I2cDevice
from utils.usb.usb import WireInterface

from .channel0 import OBMF_VER
from .errors import ObmfError
from .gpio import response_pin_indexes
from .i2c import I2cControllerChannel, i2c_write, i2c_write_read
from .i2c_memory import EEPROM_PATTERN, max_read_length, max_write_length, pointer
from .i2c_memory import wait_for_write_cycle
from .messages import (
    HEADER,
    RESPONSE_WAIT_S,
    SHORT_READ_RESPONSE_OVERHEAD,
    SHORT_WRITE_OVERHEAD,
    Message,
    Status,
    byte_pattern,
    frame,
    parse_message,
    read_responses,
    send_back_to_back,
    send_request,
    send_timed_request,
    short_read,
    short_write,
)
from .serial import TRANSMIT_HEADER_SIZE, accepted_character_count, is_ack
from .multichannel import (
    DataChannel,
    DataChannels,
    answer_problems,
    largest_request,
    send_loaded_round,
    send_one_on_each,
    typical_request,
)

BURST_DRAIN_WINDOW_S = 0.05  # how long a fuzz or abuse round waits for the responses it gets
RESERVED_COMMAND = 0x7F


@dataclass(frozen=True)
class Rate:
    """What a throughput run counted."""

    requests_per_second: float
    payload_bytes_per_second: float


@dataclass(frozen=True)
class SoakResult:
    """What a soak returns: every response that did not match its request, and the seed."""

    seed: int
    requests: int
    mismatches: list[str]


def soak(link: WireInterface, channels: DataChannels, *, seconds: float, seed: int) -> SoakResult:
    """Repeat, in an order drawn from ``seed``, for ``seconds``: one request on every channel at
    once; a run of back-to-back requests on one channel; a maximum-size request on every channel; a
    Channel 0 read of the identity registers.  Each response is compared with its request."""
    rng = random.Random(seed)
    mismatches: list[str] = []
    requests = 0
    pattern = byte_pattern(16)
    identity = send_request(link, short_read(OBMF_VER, 2)).data
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        action = rng.choice(("one on each", "run on one channel", "largest", "identity"))
        if action == "one on each":
            for which, response in send_one_on_each(link, channels, pattern).items():
                mismatches += answer_problems(channels, which, response, pattern)
            requests += 3
        elif action == "run on one channel":
            which = rng.choice(list(DataChannel))
            for _ in range(5):
                response = send_request(link, typical_request(link, channels, which))
                mismatches += (
                    []
                    if response.status == Status.SUCCESS
                    else [f"{which.value}: status {response.status:#04x}"]
                )
                requests += 1
        elif action == "largest":
            mismatches += [
                f"channel {r.channel}: status {r.status:#04x}"
                for r in send_loaded_round(link, channels)
                if r.status != Status.SUCCESS
            ]
            requests += 4
        else:
            if send_request(link, short_read(OBMF_VER, 2)).data != identity:
                mismatches.append("the identity registers changed")
            requests += 1
    return SoakResult(seed=seed, requests=requests, mismatches=mismatches)


def fuzz(link: WireInterface, channels: DataChannels, *, iterations: int, seed: int) -> list[str]:
    """For ``iterations``: send 1 to 8 random frames (any channel number, random header bytes and
    Size, Channel 0 transaction types except writes and Long Reads), then a valid Channel 0
    identity read and one valid request on a data channel.  Returns what went wrong: a valid
    request that failed, or a response to a random frame that is not a well-formed message."""
    rng = random.Random(seed)
    problems: list[str] = []
    numbers = [0, *(channels.number_of(which) for which in DataChannel), 0x7F, 0xFF]
    identity = short_read(OBMF_VER, 2)
    for iteration in range(iterations):
        for _ in range(rng.randint(1, 8)):
            link.send_message(_random_frame(rng, rng.choice(numbers), channels))
        for message in link.bulk_in_messages(BURST_DRAIN_WINDOW_S):
            problems += [f"iteration {iteration}: {why}" for why in _malformed(message.data)]
        for request in (identity, typical_request(link, channels, rng.choice(list(DataChannel)))):
            response = send_request(link, request)
            if response.status != Status.SUCCESS:
                problems.append(
                    f"iteration {iteration}: valid request on channel {request[0]} got status "
                    f"{response.status:#04x}"
                )
    return problems


def send_malformed_burst(
    link: WireInterface, channels: DataChannels, target: DataChannel, frames: int
) -> None:
    """Send ``frames`` frames to ``target`` in a row, each with a reserved command value or a Size
    above MAX_REQUEST_PAYLOAD_SIZE.  Reads the responses it gets and ignores them."""
    number = channels.number_of(target)
    largest = {
        DataChannel.GPIO: channels.gpio.max_request,
        DataChannel.I2C: channels.i2c_limits.max_request,
        DataChannel.SERIAL: channels.serial.max_request,
    }[target]
    for position in range(frames):
        if position % 2:
            link.send_message(frame(number, bytes([RESERVED_COMMAND]) + bytes(3)))
        else:
            link.send_message(frame(number, bytes(largest + 1)))
    link.bulk_in_messages(BURST_DRAIN_WINDOW_S)


def round_trip_times(link: WireInterface, request: bytes, samples: int) -> list[float]:
    """Send ``request`` ``samples`` times, each after the previous response, and return the round
    trip of each in seconds.  Fails the test on a response that is not status 0x00 or whose data
    differs from the first response."""
    times = []
    first_data = None
    for _ in range(samples):
        response, seconds = send_timed_request(link, request)
        if response.status != Status.SUCCESS:
            raise ObmfError(
                f"status {response.status:#04x} in a round trip of request {request[:8].hex()}"
            )
        if first_data is None:
            first_data = response.payload
        elif response.payload != first_data:
            raise ObmfError("a response differs from the first response of the same request")
        times.append(seconds)
    return times


def percentile(samples: Sequence[float], percent: float) -> float:
    """The ``percent``-th percentile (nearest rank) of ``samples``."""
    ordered = sorted(samples)
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]


def _payload_bytes(request: bytes, response: Message, serial_channel: int) -> int:
    """Serial back pressure can leave part or all of the request unaccepted (§5.5, Errata 1 #3)."""
    if response.channel == serial_channel:
        sent = len(request) - HEADER.size - TRANSMIT_HEADER_SIZE
        return accepted_character_count(response, sent=sent)
    return len(request) - HEADER.size + len(response.payload)


def throughput(
    link: WireInterface, requests: Sequence[bytes], *, serial_channel: int, seconds: float
) -> Rate:
    """Send ``requests`` over and over, each round read completely before the next, for
    ``seconds``.  Each channel has one request per round. Only accepted characters count
    towards the Serial payload rate, even in a round with other channels."""
    by_channel = {request[0]: request for request in requests}
    rounds = 0
    payload_bytes = 0
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        responses = send_back_to_back(link, *requests)
        # Replies from different channels need not arrive in request order.
        pending = by_channel.copy()
        for response in responses:
            if response.status != Status.SUCCESS:
                raise ObmfError(
                    f"channel {response.channel}: status {response.status:#04x} while measuring"
                )
            request = pending.pop(response.channel, None)
            if request is None:
                raise ObmfError(f"unexpected response on channel {response.channel}")
            payload_bytes += _payload_bytes(request, response, serial_channel)
        if pending:
            raise ObmfError(f"missing responses on channels {list(pending)} while measuring")
        rounds += 1
    elapsed = time.monotonic() - started
    return Rate(rounds * len(requests) / elapsed, payload_bytes / elapsed)


def packet_boundary_lengths(max_packet_size: int, limit: int) -> list[int]:
    """Every length N x wMaxPacketSize - 1, N x wMaxPacketSize and N x wMaxPacketSize + 1 up to
    ``limit`` bytes: the transfer lengths of the packet-boundary sweeps."""
    lengths = set()
    for multiple in range(max_packet_size, limit + max_packet_size, max_packet_size):
        lengths.update(
            length for length in (multiple - 1, multiple, multiple + 1) if length <= limit
        )
    return sorted(lengths)


def reconnect(link: WireInterface, *, leave_response_unread: bool) -> None:
    """Power the port off and on (or issue a USB bus reset on the simulator), optionally with a
    response unread on Bulk IN beforehand, and claim the interface again."""
    if leave_response_unread:
        link.send_message(short_read(OBMF_VER, 2))
    link.reset_port()


def response_to_each_request(link: WireInterface, requests: Sequence[bytes]) -> list[Message]:
    """Send each request after the previous response and return the responses."""
    return [send_request(link, request) for request in requests]


def short_write_with_transfer_length(address: int, transfer_length: int) -> tuple[bytes, bytes]:
    """A Channel 0 Short Write to ``address`` whose whole Bulk OUT transfer, with the 4-byte header
    and the MMIO header, is ``transfer_length`` bytes.  Returns the request and the data it
    writes (``byte_pattern`` bytes)."""
    data = byte_pattern(transfer_length - SHORT_WRITE_OVERHEAD)
    return short_write(address, data), data


def short_read_with_response_length(address: int, response_length: int) -> bytes:
    """A Channel 0 Short Read at ``address`` whose whole response transfer, with the 4-byte header
    and the 2-byte MMIO header, will be ``response_length`` bytes."""
    return short_read(address, response_length - SHORT_READ_RESPONSE_OVERHEAD)


def packets_of_response(link: WireInterface, request: bytes) -> list[bytes]:
    """Send ``request`` and return every Bulk IN packet of its response, one entry each, in order,
    including a final zero-length packet when there is one."""
    link.send_message(request)
    while True:
        message = link.read_message(RESPONSE_WAIT_S)
        if parse_message(message.data).rq_resp == 1:
            return [packet.data for packet in message.packets]
        link.passed_over.append(message)


@dataclass(frozen=True)
class ChannelRates:
    """What ``channel_rates`` counted: the rate of each channel and every wrong response."""

    rates: dict[str, Rate]  # "gpio", "i2c" and "serial"
    mismatches: list[str]  # a response whose status or data is not that of its request


def channel_rates(
    link: WireInterface, channels: DataChannels, *, together: bool, seconds: float
) -> ChannelRates:
    """Send the largest request of GPIO, I2C Controller and Serial for ``seconds`` and count
    requests and payload bytes of each channel. For Serial, count only accepted characters.

    ``together=False``: one channel at a time, ``seconds`` each, one request after the previous
    response.  ``together=True``: all three for ``seconds`` at once, one request outstanding on
    each channel, a new one on a channel as soon as its response arrives.  Every response is
    compared with what its request must return (GPIO pins, the EEPROM pattern, the number of
    Serial characters accepted) and a wrong one is listed in ``mismatches`` (STRS-016).  The order
    of the Serial loopback is not checked: that needs the echoed characters read from the line
    (``UartLine``), which a rate run does not do."""
    requests = {which: largest_request(channels, which) for which in DataChannel}
    counted = {which: [0, 0] for which in DataChannel}  # requests, payload bytes
    mismatches: list[str] = []

    def record(which: DataChannel, response: Message) -> None:
        counted[which][0] += 1
        request = requests[which]
        wrong = _largest_response_problem(channels, which, request, response)
        if wrong:
            mismatches.append(f"{which.value}: {wrong}")
            if which is DataChannel.SERIAL:
                return  # An error response supplies no trustworthy character count.
        counted[which][1] += _payload_bytes(request, response, channels.serial.number)

    elapsed = dict.fromkeys(DataChannel, seconds)
    if not together:
        for which in DataChannel:
            started = time.monotonic()
            while time.monotonic() - started < seconds:
                record(which, send_request(link, requests[which]))
            elapsed[which] = time.monotonic() - started
    else:
        by_number = {channels.number_of(which): which for which in DataChannel}
        started = time.monotonic()
        for request in requests.values():
            link.send_message(request)
        outstanding = len(requests)
        while outstanding:
            arrived = read_responses(link, 1)
            if not arrived:
                mismatches.append("no response within the response bound")
                break
            which = by_number[arrived[0].channel]
            record(which, arrived[0])
            if time.monotonic() - started < seconds:
                link.send_message(requests[which])
            else:
                outstanding -= 1
        elapsed = dict.fromkeys(DataChannel, time.monotonic() - started)
    rates = {
        which.value: Rate(count / elapsed[which], payload / elapsed[which])
        for which, (count, payload) in counted.items()
    }
    return ChannelRates(rates=rates, mismatches=mismatches)


@contextmanager
def saturate_gpio_and_i2c(link: WireInterface, channels: DataChannels) -> Iterator[None]:
    """Keep one largest request outstanding on GPIO and on I2C Controller, in background threads,
    until the block ends.  Serial is left alone, so a test can measure it meanwhile."""
    stop = threading.Event()
    errors: list[str] = []
    requests = [largest_request(channels, which) for which in (DataChannel.GPIO, DataChannel.I2C)]

    def keep_busy() -> None:
        while not stop.is_set():
            try:
                send_back_to_back(link, *requests)
            except BaseException as problem:  # noqa: BLE001
                # Even a SystemExit in the worker must not silently end the load.
                errors.append(f"{type(problem).__name__}: {problem}")
                return

    worker = threading.Thread(target=keep_busy, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()
    if errors:
        raise ObmfError(f"the background load stopped: {errors[0]}")


def i2c_transfer_sizes(
    link: WireInterface, i2c: I2cControllerChannel, memory: I2cDevice, *, writing: bool
) -> list[int]:
    """The three transfer sizes of I2CC-072: 1 byte, 8 bytes and the largest the channel allows.

    The largest is MAX_RESPONSE_PAYLOAD_SIZE less the 4-byte header for a read, and for a write
    MAX_REQUEST_PAYLOAD_SIZE less the header less the pointer byte; both are capped at the size of
    the EEPROM.  They are read from Channel 0, not fixed: the spec states no limit of 256, 64 or
    32 bytes.  A size that is not larger than the previous one is dropped."""
    if writing:
        # A write stays in one page of the EEPROM, or the address wraps inside it.
        largest = min(
            max_write_length(link, i2c) - len(pointer(memory, 0)), memory.size, memory.page_size
        )
    else:
        largest = min(max_read_length(link, i2c), memory.size)
    return [size for size in (1, 8) if size < largest] + [largest]


def i2c_rate(
    link: WireInterface,
    i2c: I2cControllerChannel,
    memory: I2cDevice,
    *,
    size: int,
    writing: bool,
    seconds: float,
) -> Rate:
    """Send I2C reads (or writes) of ``size`` data bytes to the EEPROM, each after the previous
    response, for ``seconds`` at the speed now configured, and count requests and payload bytes.

    For writes the wait for each write cycle is not part of the time.  A response whose status
    is not 0x00 fails the test, since a rate of failed requests means nothing."""
    data = EEPROM_PATTERN[:size]
    request = pointer(memory, 0)
    requests = 0
    busy_s = 0.0
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        begun = time.monotonic()
        if writing:
            response = i2c_write(link, i2c, memory.address, request + data)
        else:
            response = i2c_write_read(link, i2c, memory.address, request, size)
        busy_s += time.monotonic() - begun
        if response.status != Status.SUCCESS:
            raise ObmfError(f"I2C {size}-byte request: status {response.status:#04x}")
        if writing:
            wait_for_write_cycle(link, i2c, memory)  # not counted in the time
        requests += 1
    return Rate(requests / busy_s, requests * size / busy_s)


def _random_frame(rng: random.Random, channel: int, channels: DataChannels) -> bytes:
    """A frame with a random payload and, now and then, a Size that does not match it.

    An I2C request never names the EEPROM, so that the run cannot change what the test compares.
    """
    payload = bytearray(rng.randbytes(rng.randint(0, 40)))
    if (
        channel == channels.i2c.number
        and len(payload) > 1
        and payload[1] == channels.memory.address
    ):
        payload[1] ^= 1
    payload = bytes(payload)
    if channel == 0 and payload:  # Channel 0 gets reads and undefined types, never writes
        payload = bytes([rng.choice((0, *range(0x20, 0x100)))]) + payload[1:]
    size = len(payload) if rng.random() < 0.75 else rng.randint(0, 0xFFFF)
    return struct.pack("<BBH", channel, rng.randint(0, 0x7F), size) + payload


def _malformed(raw: bytes) -> list[str]:
    """Why ``raw`` is not a well-formed response: a short header, a Size that is not what
    follows, or RqResp 0."""
    if len(raw) < 4:
        return [f"a {len(raw)}-byte message"]
    message = parse_message(raw)
    problems = []
    if message.size != len(raw) - 4:
        problems.append(f"header Size {message.size}, {len(raw) - 4} bytes follow")
    return problems


def _largest_response_problem(
    channels: DataChannels, which: DataChannel, request: bytes, response: Message
) -> str:
    """What is wrong with the answer to ``largest_request``, or an empty string."""
    if response.status != Status.SUCCESS:
        return f"status {response.status:#04x}"
    if which is DataChannel.GPIO:
        asked = [pin for (pin,) in struct.iter_unpack("<H", request[5:])]
        found = response_pin_indexes(response)
        return "" if found == asked else "the pins of the response are not the pins asked"
    if which is DataChannel.I2C:
        wanted = channels.memory_shadow()[: len(response.payload) - 4]
        return "" if response.payload[4:] == wanted else "the EEPROM data is wrong"
    return _serial_response_problem(request, response)


def _serial_response_problem(request: bytes, response: Message) -> str:
    """What is wrong with the answer to a Serial transmit request, or an empty string.

    A NACK may accept fewer characters than were sent (back pressure), so only an ACK has to
    accept all of them.  No response accepts more than were sent.
    """
    if not response.payload:
        return "the transmit response has no ACK byte"
    sent = len(request) - HEADER.size - TRANSMIT_HEADER_SIZE
    accepted = accepted_character_count(response)
    if accepted > sent:
        return f"{accepted} characters accepted, only {sent} sent"
    ack = is_ack(response)
    if ack and accepted != sent:
        return f"ACK, but {accepted} of the {sent} characters sent were accepted"
    if not ack and accepted == sent and sent:
        return f"NACK, but all {sent} characters were accepted"
    return ""
