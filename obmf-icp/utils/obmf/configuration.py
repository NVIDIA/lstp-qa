# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Configuring channels through Channel 0: write, apply, reset, commit (the CFG tests).

OBMF-ICP 1.0.0 §5.15 (Channel 0, Tables 64 and 65) with Errata 1 issues 7 and 8.

The CFG tests (`wire/cfg/`) call these utilities, and the docstrings say what each one does.

Three rules for the bodies, so that the tests stay short:

- **Buffered or applied.**  ``write_configuration`` only writes the buffer.  The Device uses the
  value after ``apply_configuration``.  A read of CONFIGURATION_DATA returns the applied value, not
  the buffer (Errata 1 issue 8).
- **Triggers read 0, status bits say done.**  APPLY_CONFIGURATION and CHANNEL_RESET are write-1
  triggers: they read 0 on every read and never show that the action has finished.  The end of a
  channel reset is shown by CHANNEL_RESET_DONE, which the read that returns 1 clears.  The spec
  names CONFIGURATION_VALID as the report of a finished apply, but that bit can already read 1
  from the earlier configuration, so ``apply_configuration_and_settle`` waits a fixed
  ``APPLY_SETTLE_S``.  A wait on a status bit returns the time, or ``math.inf`` when the deadline
  passes, so that a test checks it with ``check.at_most`` and a Device that never finishes fails
  with a readable message.
- **The bits that other bits share.**  CHANNEL_CONTROL and CONFIG_CONTROL hold several requests.
  Every utility here keeps the bits it does not own, except where its docstring says otherwise.
- **Enable and disable belong to the apply (Errata 1).**  CHANNEL_ENABLE and RUNTIME_CONFIG_DISABLE
  (CHANNEL_CONTROL bits 0 and 5, CONFIG_CONTROL bit 0) are write-1 bits: the apply uses the value
  that was written with it, and a read returns that value until the apply or a reset clears it.
  So a channel that stays enabled needs CHANNEL_ENABLE in every apply, the state is read from
  CHANNEL_STATUS[CHANNEL_ENABLED], and a disable only counts once an apply carried it.  Each
  utility that applies takes ``runtime_config_disable`` (and ``enable``) and writes them.
"""

from __future__ import annotations

import itertools
import math
import struct
import time
from collections.abc import Sequence
from dataclasses import dataclass

from utils.params import APPLY_DEADLINE_S, APPLY_SETTLE_S
from utils.usb.usb import UsbTimeout, WireInterface

from .channel0 import (
    APPLY_CONFIGURATION,
    CONFIGURATION_LOCKED,
    CONFIGURATION_VALID,
    CONTROL_APPLY,
    CONTROL_CLEAR_ERROR,
    CONTROL_ENABLE,
    CONTROL_LOCK_REQUEST,
    CONTROL_RUNTIME_CONFIG_DISABLE,
    MANUF_CONFIG_LOCK_COMMIT,
    MANUF_CONFIG_LOCK_REQUEST,
    MANUF_CONFIG_LOCK_SUPPORTED,
    MANUF_CONFIG_LOCKED,
    MANUF_CONFIG_VALID,
    MANUF_PERSIST_ON_APPLY,
    RUNTIME_CONFIG_APPLIED,
    RUNTIME_CONFIG_DISABLE,
    RUNTIME_CONFIG_SUPPORTED,
    Channel,
    ChannelInfo,
    ChannelType,
    channel_is_enabled,
    ERRATA1_HEADER,
    read_channel_list,
    read_register,
    write_default_configuration,
    write_register,
)
from .discovery import read_config_control, read_config_status, write_config_control
from .errors import ObmfError
from .gpio import DIRECTION_INPUT, ENTRY_DIRECTION, ENTRY_SIZE, GET_VALUES, INDEX_MASK, get_values
from .i2c import I2cControllerChannel, read_request
from .messages import Message, Status, frame, parse_message, send_request, short_read
from .registers import read_channel_status as read_channel_state
from .serial import OPERATION_TRANSMIT

# The CONFIG_STATUS and CONFIG_CONTROL bit masks (Table 64, Errata 1 issue 7) are in channel0.py;
# the tests import the ones they use from here.
__all__ = [
    "CONFIGURATION_LOCKED",
    "CONFIGURATION_VALID",
    "MANUF_CONFIG_LOCK_COMMIT",
    "MANUF_CONFIG_LOCK_SUPPORTED",
    "MANUF_CONFIG_LOCKED",
    "MANUF_CONFIG_VALID",
    "RUNTIME_CONFIG_APPLIED",
    "RUNTIME_CONFIG_DISABLE",
    "RUNTIME_CONFIG_SUPPORTED",
]

# CHANNEL_CONTROL (Table 65), bit masks.  CONTROL_ENABLE, CONTROL_APPLY, CONTROL_LOCK_REQUEST,
# CONTROL_CLEAR_ERROR and CONTROL_RUNTIME_CONFIG_DISABLE are in channel0.py.
CONTROL_RESET = 1 << 1

# HEALTH_STATUS values (Table 65)
HEALTH_READY, HEALTH_DISABLED, HEALTH_NOT_READY, HEALTH_CHANNEL_ERROR = 1, 2, 3, 15


def is_set(value: int, mask: int) -> bool:
    """True when every bit of ``mask`` is 1 in ``value``, as in ``is_set(status, LOCKED)``."""
    return value & mask == mask


# ------------------------------------------------------------------ Serial configurations
# CONFIGURATION_DATA of a Serial channel (Table 78) is 7 bytes: UART_SPEED_HZ (4, little-endian),
# UART_DATA_BITS, UART_STOP_BITS, UART_LINE_CONTROL (flow control in bits 7:4, parity in 3:0).


def serial_configuration(
    speed_hz: int, *, data_bits: int = 8, stop_bits: int = 1, line_control: int = 0
) -> bytes:
    """The 7 bytes of a Serial configuration.  The defaults are 8 data bits, 1 stop bit, no
    parity and no flow control."""
    return struct.pack("<IBBB", speed_hz, data_bits, stop_bits, line_control)


SERIAL_9600 = serial_configuration(9600)  # 80 25 00 00 08 01 00
SERIAL_19200 = serial_configuration(19200)  # 00 4B 00 00 08 01 00
SERIAL_38400 = serial_configuration(38400)  # 00 96 00 00 08 01 00
SERIAL_115200 = serial_configuration(115200)  # 00 C2 01 00 08 01 00
SERIAL_SPEED_ZERO = serial_configuration(0)  # rejected: UART_SPEED_HZ = 0
SERIAL_RESERVED_PARITY = serial_configuration(9600, line_control=0x05)  # rejected: parity 5
SERIAL_RESERVED_FLOW_CONTROL = serial_configuration(9600, line_control=0x40)  # rejected: flow 4


# ------------------------------------------------------------------ one channel


def read_channel_control(link: WireInterface, channel: Channel) -> int:
    """CHANNEL_CONTROL of the channel as a number (the first byte: bits 7:0)."""
    return read_register(link, channel.base + ERRATA1_HEADER.control, 1)[0]


def write_channel_control(link: WireInterface, channel: Channel, value: int) -> None:
    """Write CHANNEL_CONTROL as it is: the bits that are not in ``value`` are written as 0.

    This is the raw write that the tests use to send exactly the bit pattern in the test spec,
    for example 0x11 (enable and clear error).
    """
    write_register(link, channel.base + ERRATA1_HEADER.control, bytes([value]))


def read_configuration(link: WireInterface, channel: Channel) -> bytes:
    """The CONFIG_SIZE bytes of CONFIGURATION_DATA: what the channel uses (Errata 1 issue 8)."""
    header = ERRATA1_HEADER
    size = int.from_bytes(read_register(link, channel.base + header.config_size, 4), "little")
    return read_register(link, channel.base + header.configuration_data, size)


def write_configuration(link: WireInterface, channel: Channel, data: bytes) -> None:
    """Write ``data`` to CONFIGURATION_DATA without applying it.  The Device buffers it."""
    write_register(link, channel.base + ERRATA1_HEADER.configuration_data, data)


def control_reads_after_write(
    link: WireInterface, channel: Channel, value: int, count: int
) -> list[int]:
    """Write CHANNEL_CONTROL = ``value`` as it is, then read it ``count`` times in a row.

    The first read comes straight after the write.  This is how a test sees a write-1 trigger
    (APPLY_CONFIGURATION, CHANNEL_RESET): the bit reads 0 on every read, the first included.
    """
    write_channel_control(link, channel, value)
    return [read_channel_control(link, channel) for _ in range(count)]


def _write_config_control_or_fail(link: WireInterface, value: int, action: str) -> None:
    status = write_config_control(link, value)
    if status != Status.SUCCESS:
        raise ObmfError(f"CONFIG_CONTROL write to {action}: Status {status:#04x}")


def config_control_reads_after_write(link: WireInterface, value: int, count: int) -> list[int]:
    """The same for CONFIG_CONTROL of Channel 0: write ``value``, then read it ``count`` times."""
    _write_config_control_or_fail(link, value, f"send {value:#x}")
    return [read_config_control(link) for _ in range(count)]


def apply_configuration_and_settle(
    link: WireInterface,
    channel: Channel,
    *,
    enable: bool = True,
    runtime_config_disable: bool = False,
) -> None:
    """Set APPLY_CONFIGURATION in CHANNEL_CONTROL, check that it reads 0, and let it settle.

    The bit is a write-1 trigger: it reads 0 at once and never shows that the apply is done, and
    the one status bit the spec names (CONFIGURATION_VALID) can already read 1 from the earlier
    configuration.  So the utility waits ``APPLY_SETTLE_S`` (a program choice).
    A test that knows the result it expects reads it until it shows, for up to
    ``APPLY_DEADLINE_S``.  Errata 1: the apply uses the CHANNEL_ENABLE and
    RUNTIME_CONFIG_DISABLE that the same write carries, so ``enable`` (default: leave the channel
    enabled) and ``runtime_config_disable`` are those bits.  A lock selection that is pending is
    kept.
    """
    lock_request = read_channel_control(link, channel) & CONTROL_LOCK_REQUEST
    write_channel_control(
        link,
        channel,
        lock_request
        | CONTROL_APPLY
        | (CONTROL_ENABLE if enable else 0)
        | _disable_bit(runtime_config_disable),
    )
    if read_channel_control(link, channel) & CONTROL_APPLY:
        raise ObmfError(
            f"APPLY_CONFIGURATION of channel {channel.number} reads 1 right after it was "
            "written; it should read 0"
        )
    time.sleep(APPLY_SETTLE_S)


def write_and_apply_configuration(
    link: WireInterface,
    channel: Channel,
    data: bytes,
    *,
    enable: bool = True,
    runtime_config_disable: bool = False,
) -> None:
    """``write_configuration`` then ``apply_configuration_and_settle``.

    For Setup and Steps in which the apply itself is not what the test is about.  A rejected
    configuration is not a failure here: the test reads the channel state to see it.
    """
    write_configuration(link, channel, data)
    apply_configuration_and_settle(
        link, channel, enable=enable, runtime_config_disable=runtime_config_disable
    )


def wait_for_reset_done(link: WireInterface, channel: Channel) -> float:
    """Read CHANNEL_STATUS until CHANNEL_RESET_DONE (bit 4) reads 1.

    Returns the seconds until bit 4 read 1, or ``math.inf`` after ``APPLY_DEADLINE_S``.  The read
    that returns 1 clears the bit (Errata 1 issue 8), so the test keeps that value and does not
    read the bit again to see it.
    """
    start = time.monotonic()
    while time.monotonic() - start <= APPLY_DEADLINE_S:
        if read_channel_state(link, channel).reset_done:
            return time.monotonic() - start
    return math.inf


def reset_channel_and_time(link: WireInterface, channel: Channel) -> float:
    """Write CHANNEL_CONTROL = ENABLE | RESET, then ``wait_for_reset_done``; returns its time.

    The time runs from the response to that write, as RAS-025 states it ("within 500 ms of the
    write response"), so the write's own round trip is not in it.  It is ``math.inf`` when
    CHANNEL_RESET_DONE never read 1.
    """
    write_channel_control(link, channel, CONTROL_ENABLE | CONTROL_RESET)
    return wait_for_reset_done(link, channel)


def request_error_clear(link: WireInterface, channel: Channel) -> None:
    """Write CHANNEL_CONTROL = ENABLE | CLEAR_CHANNEL_ERROR (0x11), without changing the
    configuration, so that the Device has to decide whether the cause is gone."""
    write_channel_control(link, channel, CONTROL_ENABLE | CONTROL_CLEAR_ERROR)


def restore_default_configuration(link: WireInterface) -> None:
    """Put every channel back to the configuration it has at boot, enabled.

    A channel reset reloads the stored configuration, or the defaults when nothing is stored, so
    this undoes a runtime change that ``write_default_configuration`` would only re-apply.  The
    ``finally`` block of a test that changes a channel calls it.
    """
    channels_without_reset_done = [
        channel.name
        for channel in read_channel_list(link)
        if math.isinf(reset_channel_and_time(link, channel))
    ]
    if channels_without_reset_done:
        raise ObmfError(
            f"CHANNEL_RESET_DONE did not read 1 within {APPLY_DEADLINE_S} s of the reset of "
            f"channel(s) {channels_without_reset_done}: the default configuration is not "
            "restored, so the next test would start from whatever the channel holds now"
        )
    write_default_configuration(link)


# ------------------------------------------------------------------ Channel 0


def read_runtime_config_applied(link: WireInterface) -> bool:
    """CONFIG_STATUS bit 4 (RUNTIME_CONFIG_APPLIED)."""
    return bool(read_config_status(link) & RUNTIME_CONFIG_APPLIED)


def apply_sets_runtime_config_applied(link: WireInterface) -> bool:
    """Whether a valid apply to a channel that is not locked sets RUNTIME_CONFIG_APPLIED.

    Errata 1 issue 7: the bit is set by an apply to Channel 0 or to a locked channel, and by an
    apply on a Device with no configuration locking.  An apply to an unlocked channel of a Device
    that can lock leaves it at 0, so on such a Device the tests that expect the bit set apply to a
    channel they have locked first.
    """
    return not read_config_status(link) & MANUF_CONFIG_LOCK_SUPPORTED


def _disable_bit(runtime_config_disable: bool) -> int:
    """CHANNEL_CONTROL bit 5 (RUNTIME_CONFIG_DISABLE) as the apply should see it."""
    return CONTROL_RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0


def _config_disable_bit(runtime_config_disable: bool) -> int:
    return RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0


def set_runtime_config_disable(link: WireInterface, disabled: bool) -> None:
    """Set RUNTIME_CONFIG_DISABLE of Channel 0: the bit and an apply, which uses it (Errata 1)."""
    _write_config_control_or_fail(
        link,
        _config_disable_bit(disabled) | APPLY_CONFIGURATION,
        "set RUNTIME_CONFIG_DISABLE of Channel 0",
    )
    time.sleep(APPLY_SETTLE_S)


def set_channel_runtime_config_disable(
    link: WireInterface, channel: Channel, disabled: bool
) -> None:
    """Set CHANNEL_CONTROL bit 5 (RUNTIME_CONFIG_DISABLE) of the channel with an apply (Errata 1).

    The channel stays enabled: the write carries CHANNEL_ENABLE.  Nothing changes until the apply.
    """
    apply_configuration_and_settle(link, channel, runtime_config_disable=disabled)


def request_persist_on_apply(link: WireInterface, *, runtime_config_disable: bool = False) -> None:
    """Write CONFIG_CONTROL bit 1 (MANUF_PERSIST_ON_APPLY) of Channel 0.

    The next apply stores the configuration.  The Device clears the bit when the apply completes
    and at a reset (Errata 1 issue 7).  The write also sets RUNTIME_CONFIG_DISABLE to
    ``runtime_config_disable``, since a write with that bit at 0 turns the disable off.
    """
    _write_config_control_or_fail(
        link,
        MANUF_PERSIST_ON_APPLY | _config_disable_bit(runtime_config_disable),
        "request persist on apply",
    )


def apply_channel0_configuration_and_persist(
    link: WireInterface, *, runtime_config_disable: bool = False
) -> None:
    """Write CONFIG_CONTROL bit 1 = 1 (MANUF_PERSIST_ON_APPLY), then bit 2 = 1 (apply Channel 0).

    The second write sets bit 1 again, so that the request is armed whether or not a write that
    carries bit 1 = 0 would cancel it: the specification does not say.  The Device saves the
    applied Channel 0 configuration when the apply completes (Errata 1 issue 7).  Waits
    ``APPLY_SETTLE_S`` like ``apply_channel0_configuration`` (discovery.py).
    """
    request_persist_on_apply(link, runtime_config_disable=runtime_config_disable)
    _write_config_control_or_fail(
        link,
        MANUF_PERSIST_ON_APPLY | APPLY_CONFIGURATION | _config_disable_bit(runtime_config_disable),
        "apply Channel 0 and persist",
    )
    if read_config_control(link) & APPLY_CONFIGURATION:
        raise ObmfError("APPLY_CONFIGURATION reads 1 right after it was written; it should read 0")
    time.sleep(APPLY_SETTLE_S)


def select_for_commit(
    link: WireInterface, channels: Sequence[Channel], *, runtime_config_disable: bool = False
) -> None:
    """Write the per-channel lock request (CHANNEL_CONTROL bit 3) of each channel.  Nothing is
    stored until ``commit_selected_channels``.

    The write also applies the channel as it is, enabled or not, with RUNTIME_CONFIG_DISABLE set
    to ``runtime_config_disable``: only an apply sets the bit (Errata 1), and a commit stores it.
    """
    for channel in channels:
        enable = CONTROL_ENABLE if channel_is_enabled(link, channel) else 0
        write_channel_control(
            link,
            channel,
            enable | CONTROL_APPLY | CONTROL_LOCK_REQUEST | _disable_bit(runtime_config_disable),
        )


def select_channel0_for_commit(
    link: WireInterface, *, runtime_config_disable: bool | None = None
) -> None:
    """Write CONFIG_CONTROL bit 3 (MANUF_CONFIG_LOCK_REQUEST): Channel 0 joins the commit.

    The bit reads 1 until the commit (Errata 1 issue 7).  Nothing is stored yet.

    ``runtime_config_disable`` is ``None`` to leave RUNTIME_CONFIG_DISABLE of Channel 0 as it is
    (the write has no apply).  ``True`` and ``False`` both say what the commit must store, so
    the write carries an apply, which is what sets or clears the bit (Errata 1).
    """
    wants_a_state = runtime_config_disable is not None
    _write_config_control_or_fail(
        link,
        MANUF_CONFIG_LOCK_REQUEST
        | _config_disable_bit(bool(runtime_config_disable))
        | (APPLY_CONFIGURATION if wants_a_state else 0),
        "select Channel 0 for the commit",
    )


def commit_selected_channels(link: WireInterface) -> None:
    """Write CONFIG_CONTROL bit 4 (MANUF_CONFIG_LOCK_COMMIT, the global commit).

    The Device stores and locks everything that was selected: the channels with their lock
    request and Channel 0 if it has one.  **A commit cannot be undone**: the Device has no way
    back into manufacturing mode (decision 2026-11-26).  The tests that call this carry the
    requirements ``manufacturing_lock_allowed`` and ``unlocked_device``.
    """
    _write_config_control_or_fail(link, MANUF_CONFIG_LOCK_COMMIT, "commit")


def commit_channels(
    link: WireInterface,
    channels: Sequence[Channel],
    *,
    channel0: bool = False,
    runtime_config_disable: bool | None = None,
) -> None:
    """Select the channels (and Channel 0 when ``channel0``) and commit, for a test's Setup.

    ``runtime_config_disable`` is what the commit stores.  ``None`` stores no disable on a
    channel and keeps whatever Channel 0 has (see ``select_channel0_for_commit``).
    """
    select_for_commit(link, channels, runtime_config_disable=bool(runtime_config_disable))
    if channel0:
        select_channel0_for_commit(link, runtime_config_disable=runtime_config_disable)
    commit_selected_channels(link)


def commit_every_channel(
    link: WireInterface, *, runtime_config_disable: bool | None = None
) -> None:
    """Commit Channel 0 and every listed channel, with the channels as they are now.

    ``lock_manufacturing_configuration`` (discovery.py) does the same after it has restored the
    default configuration; this one keeps what the test has just applied.  The writes also set
    RUNTIME_CONFIG_DISABLE of every channel and of Channel 0 to ``runtime_config_disable``;
    ``None`` leaves the bit of Channel 0 as it is (see ``select_channel0_for_commit``).
    """
    commit_channels(
        link, read_channel_list(link), channel0=True, runtime_config_disable=runtime_config_disable
    )
    if not read_config_status(link) & MANUF_CONFIG_LOCKED:
        raise ObmfError(
            "MANUF_CONFIG_LOCKED reads 0 after every channel was selected and committed"
        )


def read_every_configuration(link: WireInterface, channels: Sequence[Channel]) -> dict[int, bytes]:
    """CONFIGURATION_DATA of each channel, by channel number."""
    return {channel.number: read_configuration(link, channel) for channel in channels}


def store_configuration(link: WireInterface, channel: Channel, data: bytes) -> None:
    """Write ``data``, apply it and have the Device store it without locking (persist on apply).

    The restore step of a test that stored an image: ``restore_default_configuration`` only undoes
    what is volatile.
    """
    request_persist_on_apply(link)
    write_and_apply_configuration(link, channel, data)


# ------------------------------------------------------------------ GPIO and read-only fields


def _gpio_entry_count(link: WireInterface, gpio: Channel) -> int:
    """GPIO_COUNT: the first two bytes of the GPIO configuration data (Table 76)."""
    data = gpio.base + ERRATA1_HEADER.configuration_data
    return int.from_bytes(read_register(link, data, 2), "little")


def _gpio_entry_address(gpio: Channel, position: int) -> int:
    return gpio.base + ERRATA1_HEADER.configuration_data + 2 + position * ENTRY_SIZE


def _gpio_index_of(entry: bytes) -> int:
    return int.from_bytes(entry[:2], "little") & INDEX_MASK


def gpio_entry_position(link: WireInterface, gpio: Channel, index: int) -> int:
    """The position (0 for the first) of the entry that has GPIO_INDEX ``index``."""
    for position in range(_gpio_entry_count(link, gpio)):
        if _gpio_index_of(read_gpio_entry(link, gpio, position)) == index:
            return position
    raise LookupError(f"no GPIO configuration entry has GPIO_INDEX {index}")


def unused_gpio_index(link: WireInterface, gpio: Channel) -> int:
    """A GPIO_INDEX that no entry of the GPIO configuration uses."""
    used = {
        _gpio_index_of(read_gpio_entry(link, gpio, position))
        for position in range(_gpio_entry_count(link, gpio))
    }
    return next(index for index in itertools.count() if index not in used)


def read_gpio_entry(link: WireInterface, gpio: Channel, position: int) -> bytes:
    """The 50 bytes of the GPIO configuration entry at ``position`` (0 for the first)."""
    return read_register(link, _gpio_entry_address(gpio, position), ENTRY_SIZE)


def write_gpio_entry(link: WireInterface, gpio: Channel, position: int, entry: bytes) -> None:
    """Write one GPIO configuration entry without applying it."""
    write_register(link, _gpio_entry_address(gpio, position), entry)


def wait_for_pin_to_answer(link: WireInterface, gpio: Channel, pin: int) -> float:
    """Send GPIO Get Values for ``pin`` until it answers Status 0x00.

    Returns the seconds until it did, or ``math.inf`` after ``APPLY_DEADLINE_S``.  This is how a
    test waits for a GPIO configuration to take effect: the apply bit does not say when.
    """
    start = time.monotonic()
    while time.monotonic() - start <= APPLY_DEADLINE_S:
        if get_values(link, gpio, [pin]).status == Status.SUCCESS:
            return time.monotonic() - start
    return math.inf


def with_gpio_index(entry: bytes, index: int) -> bytes:
    """``entry`` with GPIO_INDEX (bits 11:0 of its first two bytes) replaced by ``index``."""
    first_word = int.from_bytes(entry[:2], "little")
    changed = (first_word & ~INDEX_MASK) | index
    return changed.to_bytes(2, "little") + entry[2:]


@dataclass(frozen=True)
class ReadOnlyField:
    """A configuration field the specification marks read-only, with where it is."""

    name: str  # for example "GPIO_COUNT of channel 2"
    channel: Channel  # the channel that owns the field, to apply after a write
    address: int  # Channel 0 address
    size: int


GPIO_COUNT_SIZE = 2
I2C_OPTIONS_OFFSET = 1  # the byte after I2C_CONTROLLER_SPEED in the I2C configuration data


def read_only_fields(channels: Sequence[ChannelInfo]) -> list[ReadOnlyField]:
    """The read-only configuration fields of the listed channels (the hub profile has GPIO_COUNT
    on GPIO and the options byte on the I2C controller)."""
    fields = []
    for channel in channels:
        data = channel.base + ERRATA1_HEADER.configuration_data
        if channel.type == ChannelType.GPIO:
            name, address, size = "GPIO_COUNT", data, GPIO_COUNT_SIZE
        elif channel.type == ChannelType.I2C_CONTROLLER:
            name, address, size = "I2C options", data + I2C_OPTIONS_OFFSET, 1
        else:
            continue
        fields.append(ReadOnlyField(f"{name} of channel {channel.number}", channel, address, size))
    return fields


# ------------------------------------------------------------------ traffic from the Device


def device_requests_within(link: WireInterface, window_s: float) -> list[Message]:
    """Every message with RqResp 0 that arrives on Bulk IN in ``window_s``: requests that the
    Device sends on its own.  Responses are not in the list."""
    requests = []
    deadline = time.monotonic() + window_s
    while time.monotonic() < deadline:
        try:
            message = parse_message(link.read_message(deadline - time.monotonic()).data)
        except UsbTimeout:
            break
        if not message.rq_resp:
            requests.append(message)
    return requests


I2C_PROBE_ADDRESS = 0x10  # a NACK is a valid answer: the request reached a ready channel


def send_valid_request(link: WireInterface, channel: ChannelInfo) -> Message:
    """One request that the channel's type accepts as it is configured (a GPIO Get Values, a
    Serial transmit of one character, an I2C read of a free address), and its response.

    Nothing is written to Channel 0, so a Device that is not ready answers NOT_READY.

    Raises ``LookupError`` for a GPIO channel with no input pin: a Get Values on an output is
    refused (status 0x42), so no valid request exists.  The caller decides whether that skips or
    fails its test."""
    if channel.type == ChannelType.GPIO:
        entries = (
            read_gpio_entry(link, channel, n) for n in range(_gpio_entry_count(link, channel))
        )
        input_pins = [_gpio_index_of(e) for e in entries if e[ENTRY_DIRECTION] == DIRECTION_INPUT]
        if not input_pins:
            raise LookupError(
                f"GPIO channel {channel.number} ({channel.name!r}) configures no input pin, "
                "so no Get Values request is valid on it"
            )
        request = frame(channel.number, bytes([GET_VALUES]) + struct.pack("<H", input_pins[0]))
    elif channel.type == ChannelType.SERIAL:
        request = frame(channel.number, struct.pack("<BH", OPERATION_TRANSMIT, 1) + b"A")
    elif channel.type == ChannelType.I2C_CONTROLLER:
        request = read_request(
            I2cControllerChannel(channel.number, channel.base), I2C_PROBE_ADDRESS, 1
        )
    elif channel.type == ChannelType.MMIO:
        request = short_read(0, 1, channel.number)
    else:
        raise ObmfError(f"send_valid_request has no request for channel type {channel.type:#04x}")
    return send_request(link, request)
