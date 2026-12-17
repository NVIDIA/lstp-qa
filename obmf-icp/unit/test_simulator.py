# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated USB hub: its register map matches ``simulator/registers.py``, and the pad
sharing follows the USB Hub requirements (I2C only on GPIO 7 and 8, UART only on 10 and 11)."""

from __future__ import annotations

import struct
from dataclasses import replace

import pytest
from simulator import registers as reg
from simulator.config import load_hub_settings
from simulator.device import Device
from simulator.gpio import (
    GET_VALUES,
    INTERRUPT_NOTIFY,
    INTERRUPT_NOTIFY_DATAGRAM,
    SET_INTERRUPT_CONFIG,
    SET_VALUES,
    STATUS_OUTPUT_PERSIST_ACTIVE,
    GpioChannel,
)
from simulator.messages import Message, Status
from simulator.uart import SerialChannel

GPIO, I2C, UART, MMIO = 1, 2, 3, 4  # channel numbers in simulator_usb_hub.yaml


@pytest.fixture
def hub() -> Device:
    return Device(load_hub_settings())


def request(hub: Device, channel: int, payload: bytes) -> Message:
    reply = hub.handle(Message(channel, 0, False, payload))
    assert reply is not None
    return reply


def read_mmio(hub: Device, address: int, length: int) -> bytes:
    reply = request(hub, 0, bytes([0, 0]) + struct.pack("<IH", address, length))
    assert reply.status == Status.SUCCESS
    return reply.payload[2:]


def write_mmio(hub: Device, address: int, data: bytes) -> None:
    reply = request(hub, 0, bytes([1, 0]) + struct.pack("<I", address) + data)
    assert reply.status == Status.SUCCESS


def enable(hub: Device, channel_number: int) -> None:
    slot = reg.channel_slot(channel_number - 1)
    write_mmio(
        hub, slot + reg.ERRATA1_HEADER.control, bytes([reg.CONTROL_ENABLE | reg.CONTROL_APPLY])
    )


def get_values(hub: Device, pins: list[int]) -> Message:
    words = b"".join(struct.pack("<H", pin) for pin in pins)
    return request(hub, GPIO, bytes([GET_VALUES]) + words)


def test_channel_zero_registers_are_where_the_map_says() -> None:
    hub = Device(load_hub_settings())
    assert read_mmio(hub, reg.OBMF_VER, 2) == b"\x00\x01"
    assert read_mmio(hub, reg.DEVICE_NAME, 9) == b"OBMF-ICP "
    assert read_mmio(hub, reg.NUM_OF_CHANNELS, 1) == b"\x04"


def test_channel_offset_table_points_at_each_channel_header(hub: Device) -> None:
    for position, (number, type_code) in enumerate(
        [
            (GPIO, reg.TYPE_GPIO),
            (I2C, reg.TYPE_I2C_CONTROLLER),
            (UART, reg.TYPE_SERIAL),
            (MMIO, reg.TYPE_MMIO),
        ]
    ):
        (offset,) = struct.unpack("<I", read_mmio(hub, reg.CHANNEL_OFFSETS + 4 * position, 4))
        assert offset == reg.channel_slot(position)
        assert read_mmio(hub, offset + reg.CHANNEL_TYPE, 2) == bytes([type_code, number])


def test_every_entry_of_the_channel_offset_table_is_the_slot_the_tests_compute(hub: Device) -> None:
    # The other tests address a channel with reg.channel_slot(); the Device must publish the same.
    (channel_count,) = read_mmio(hub, reg.NUM_OF_CHANNELS, 1)
    offsets = read_mmio(hub, reg.CHANNEL_OFFSETS, 4 * channel_count)
    published = struct.unpack(f"<{channel_count}I", offsets)
    assert list(published) == [reg.channel_slot(position) for position in range(channel_count)]


def test_vendor_region_follows_the_channels(hub: Device) -> None:
    (offset,) = struct.unpack("<I", read_mmio(hub, reg.VENDOR_CONFIGURATION_OFFSET, 4))
    assert offset == reg.channel_slot(4)
    write_mmio(hub, offset + 4095, b"\xa5")
    assert read_mmio(hub, offset + 4095, 1) == b"\xa5"


def test_hub_has_fourteen_gpios(hub: Device) -> None:
    gpio = hub.channel_of_type(GpioChannel)
    assert sorted(gpio.pins) == list(range(14))


def test_pads_belong_to_gpio_until_the_i2c_controller_is_enabled(hub: Device) -> None:
    enable(hub, GPIO)
    assert get_values(hub, [7]).status == Status.SUCCESS  # GPIO 7 is an input
    enable(hub, I2C)
    assert get_values(hub, [7]).status == 0x40  # now it is SDA
    assert get_values(hub, [9]).status == Status.SUCCESS  # pads outside 7 and 8 stay GPIOs


def test_uart_takes_gpio_10_and_11_only_while_enabled(hub: Device) -> None:
    enable(hub, GPIO)
    set_pin_10 = bytes([SET_VALUES]) + struct.pack("<H", 10 | 1 << 12)
    assert request(hub, GPIO, set_pin_10).status == Status.SUCCESS  # GPIO 10 is an output
    enable(hub, UART)
    assert request(hub, GPIO, set_pin_10).status == 0x40
    assert get_values(hub, [11]).status == 0x40
    assert get_values(hub, [7]).status == Status.SUCCESS  # the UART does not touch GPIO 7


# ---------------------------------------------------------------- Errata 1 (7 December 2026)
# Pin 0 of the GPIO channel is an output and pin 1 an input in simulator_usb_hub.yaml.
# Its entry is the first one in CONFIGURATION_DATA, after the 2-byte GPIO_COUNT.
HEADER = reg.ERRATA1_HEADER
PIN_0_DIRECTION = HEADER.configuration_data + 2 + 0x22
PIN_0_DEFAULT_LEVEL = PIN_0_DIRECTION + 1
OUTPUT, INPUT, DISABLED = 0, 1, 2
HI_Z = 2


def channel_address(number: int, offset: int) -> int:
    return reg.channel_slot(number - 1) + offset


def write_config_control(hub: Device, bits: int) -> None:
    """CONFIG_CONTROL is 2 bytes.  Bit 0 (RUNTIME_CONFIG_DISABLE) is whatever ``bits`` says."""
    write_mmio(hub, reg.CONFIG_CONTROL, struct.pack("<H", bits))


def read_config_control(hub: Device) -> int:
    return struct.unpack("<H", read_mmio(hub, reg.CONFIG_CONTROL, 2))[0]


def read_config_status(hub: Device) -> int:
    return struct.unpack("<H", read_mmio(hub, reg.CONFIG_STATUS, 2))[0]


def read_channel_status(hub: Device, number: int) -> int:
    return struct.unpack("<H", read_mmio(hub, channel_address(number, HEADER.status), 2))[0]


def write_channel_control(hub: Device, number: int, value: int) -> None:
    write_mmio(hub, channel_address(number, HEADER.control), struct.pack("<H", value))


def write_pin_0_direction(hub: Device, direction: int) -> None:
    write_mmio(hub, channel_address(GPIO, PIN_0_DIRECTION), bytes([direction]))


def read_pin_0_direction(hub: Device) -> int:
    return read_mmio(hub, channel_address(GPIO, PIN_0_DIRECTION), 1)[0]


def reset_gpio_channel(hub: Device) -> None:
    write_channel_control(hub, GPIO, reg.CONTROL_ENABLE | reg.CONTROL_RESET)


def select_every_channel_for_commit(hub: Device, *, disable: int = 0) -> None:
    """Enable, select and apply: the apply takes CHANNEL_ENABLE and the disable (Errata 1)."""
    for number in (GPIO, I2C, UART, MMIO):
        control = reg.CONTROL_ENABLE | reg.CONTROL_APPLY | reg.CONTROL_LOCK_REQUEST | disable
        write_channel_control(hub, number, control)


def commit_every_channel(hub: Device, *, runtime_config_disable: bool = False) -> None:
    """Select Channel 0 and every channel, then commit, with RUNTIME_CONFIG_DISABLE as given."""
    disable = reg.RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    select_every_channel_for_commit(
        hub, disable=reg.CONTROL_RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    )
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_REQUEST | disable | reg.APPLY_CONFIGURATION)
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_COMMIT)


def test_channel_zero_registers_are_at_the_errata_offsets(hub: Device) -> None:
    # Errata 1 issue 7: a reserved byte at 0x27 keeps CONFIG_STATUS (2 bytes, 0x28) and
    # CONFIG_CONTROL (2 bytes, 0x2A) on even offsets; the vendor offset and the channel offsets
    # follow
    supported = reg.RUNTIME_CONFIG_SUPPORTED | reg.MANUF_CONFIG_LOCK_SUPPORTED
    assert read_config_status(hub) == supported | reg.CONFIGURATION_VALID
    assert read_config_control(hub) == 0
    assert read_mmio(hub, reg.RESERVED, 1) == b"\x00"
    assert reg.RESERVED == 0x27
    assert reg.CONFIG_STATUS == 0x28
    assert reg.CONFIG_CONTROL == 0x2A
    assert reg.VENDOR_CONFIGURATION_OFFSET == 0x2C
    assert reg.CHANNEL_OFFSETS == 0x30


def test_channel_header_registers_are_at_the_errata_offsets() -> None:
    # Errata 1 issue 8: a reserved byte at 0x13, then the 2-byte CHANNEL_STATUS and CHANNEL_CONTROL;
    # CONFIGURATION_DATA is at 0x24
    header = reg.ERRATA1_HEADER
    assert (header.status, header.control) == (0x14, 0x16)
    assert (header.specific_status, header.specific_control) == (0x18, 0x19)
    assert (header.max_request_payload_size, header.max_response_payload_size) == (0x1A, 0x1C)
    assert (header.config_size, header.configuration_data) == (0x20, 0x24)


def test_channel_reports_runtime_config_supported_in_status_bit_8(hub: Device) -> None:
    # issue 8
    assert read_channel_status(hub, GPIO) & reg.STATUS_RUNTIME_CONFIG_SUPPORTED


def test_i2c_configuration_is_seven_bytes(hub: Device) -> None:
    # Errata 1 issue 9, Table 79: speed, options, glitch filter, two timeouts and retries.
    size = read_mmio(hub, channel_address(I2C, HEADER.config_size), 4)
    assert int.from_bytes(size, "little") == 7
    assert len(hub.channels[I2C].default_config) == 7


def test_device_name_is_buffered_until_apply_configuration(hub: Device) -> None:
    # issue 7
    write_mmio(hub, reg.DEVICE_NAME, b"NEW-NAME".ljust(32, b"\0"))
    assert read_mmio(hub, reg.DEVICE_NAME, 9) == b"OBMF-ICP "
    write_config_control(hub, reg.APPLY_CONFIGURATION)
    assert read_mmio(hub, reg.DEVICE_NAME, 32) == b"NEW-NAME".ljust(32, b"\0")
    assert read_config_control(hub) == 0  # the apply bit self-cleared


def test_device_name_of_32_bytes_without_a_terminator_is_cut_to_31(hub: Device) -> None:
    write_mmio(hub, reg.DEVICE_NAME, b"A" * 32)
    write_config_control(hub, reg.APPLY_CONFIGURATION)
    assert read_mmio(hub, reg.DEVICE_NAME, 32) == b"A" * 31 + b"\0"


def test_configuration_data_reads_back_the_applied_configuration(hub: Device) -> None:
    # issue 8
    write_pin_0_direction(hub, INPUT)
    assert read_pin_0_direction(hub) == OUTPUT  # written, not applied yet
    enable(hub, GPIO)
    assert read_pin_0_direction(hub) == INPUT


def test_channel_reset_reloads_the_default_configuration(hub: Device) -> None:
    # issue 8: nothing was saved, so the defaults come back
    write_pin_0_direction(hub, INPUT)
    enable(hub, GPIO)
    reset_gpio_channel(hub)
    assert read_pin_0_direction(hub) == OUTPUT


def test_channel_reset_done_clears_when_it_is_read(hub: Device) -> None:
    # issue 8
    reset_gpio_channel(hub)
    assert read_channel_status(hub, GPIO) & reg.STATUS_RESET_DONE
    assert not read_channel_status(hub, GPIO) & reg.STATUS_RESET_DONE


def test_applying_a_configuration_leaves_channel_reset_done_set(hub: Device) -> None:
    # issue 8: only a read of CHANNEL_STATUS clears CHANNEL_RESET_DONE
    reset_gpio_channel(hub)
    write_pin_0_direction(hub, INPUT)
    enable(hub, GPIO)  # the apply
    assert read_pin_0_direction(hub) == INPUT  # the apply took effect
    assert read_channel_status(hub, GPIO) & reg.STATUS_RESET_DONE
    assert not read_channel_status(hub, GPIO) & reg.STATUS_RESET_DONE


def test_disabled_gpio_refuses_every_operation_with_0x42(hub: Device) -> None:
    # issue 2
    write_pin_0_direction(hub, DISABLED)
    enable(hub, GPIO)
    set_pin_0 = bytes([SET_VALUES]) + struct.pack("<H", 0 | 1 << 12)
    assert get_values(hub, [0]).status == 0x42
    assert request(hub, GPIO, set_pin_0).status == 0x42


def test_gpio_default_level_can_be_hi_z(hub: Device) -> None:
    # issue 2
    write_mmio(hub, channel_address(GPIO, PIN_0_DEFAULT_LEVEL), bytes([HI_Z]))
    enable(hub, GPIO)
    assert read_channel_status(hub, GPIO) & reg.STATUS_CONFIG_VALID
    assert read_mmio(hub, channel_address(GPIO, PIN_0_DEFAULT_LEVEL), 1) == bytes([HI_Z])


def test_gpio_request_that_partly_works_gets_0x43_and_the_words_that_ran(hub: Device) -> None:
    # issue 2
    write_pin_0_direction(hub, DISABLED)
    enable(hub, GPIO)
    reply = get_values(hub, [0, 1])
    assert reply.status == 0x43
    assert reply.payload == bytes([GET_VALUES]) + struct.pack("<H", 1)


def test_gpio_set_values_applies_the_valid_word_when_another_pin_is_absent(hub: Device) -> None:
    # Errata 1 issue 2: set GPIO 0 high, then name a pin the hub does not have.
    enable(hub, GPIO)
    set_values = struct.pack("<BHH", SET_VALUES, 0x1000, 0x1FFF)
    reply = request(hub, GPIO, set_values)

    assert reply.status == 0x43
    assert hub.channel_of_type(GpioChannel).pin_level(0) == 1


def test_persist_on_apply_saves_the_next_apply_only(hub: Device) -> None:
    # issue 7
    write_config_control(hub, reg.MANUF_PERSIST_ON_APPLY)
    assert read_config_control(hub) & reg.MANUF_PERSIST_ON_APPLY
    write_pin_0_direction(hub, INPUT)
    enable(hub, GPIO)
    assert not read_config_control(hub) & reg.MANUF_PERSIST_ON_APPLY  # self-cleared
    write_pin_0_direction(hub, DISABLED)
    enable(hub, GPIO)  # volatile: not saved
    reset_gpio_channel(hub)
    assert read_pin_0_direction(hub) == INPUT  # the saved one, not the later volatile one
    assert read_config_status(hub) & reg.MANUF_CONFIG_VALID
    assert not read_config_status(hub) & reg.MANUF_CONFIG_LOCKED


def test_lock_request_of_channel_0_reads_1_until_the_commit(hub: Device) -> None:
    # issue 7: MANUF_CONFIG_LOCK_REQUEST selects Channel 0, MANUF_CONFIG_LOCK_COMMIT commits
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_REQUEST)
    assert read_config_control(hub) & reg.MANUF_CONFIG_LOCK_REQUEST
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_COMMIT)
    assert read_config_control(hub) == 0
    assert read_config_status(hub) & reg.CONFIGURATION_LOCKED  # Channel 0 is locked
    assert not read_config_status(hub) & reg.MANUF_CONFIG_LOCKED  # the channels are not


def test_commit_locks_only_the_items_that_were_selected(hub: Device) -> None:
    # issue 7: the commit alone saves nothing
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_COMMIT)
    assert not read_config_status(hub) & (reg.CONFIGURATION_LOCKED | reg.MANUF_CONFIG_VALID)
    write_channel_control(hub, GPIO, reg.CONTROL_ENABLE | reg.CONTROL_LOCK_REQUEST)
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_COMMIT)
    assert read_channel_status(hub, GPIO) & reg.STATUS_CONFIG_LOCKED
    assert not read_channel_status(hub, I2C) & reg.STATUS_CONFIG_LOCKED
    assert not read_config_status(hub) & reg.MANUF_CONFIG_LOCKED


def test_committing_every_item_locks_the_device_and_ignores_configuration_writes(
    hub: Device,
) -> None:
    # issue 7: RUNTIME_CONFIG_DISABLE 1 everywhere, so a locked Device ignores configuration
    write_pin_0_direction(hub, INPUT)
    enable(hub, GPIO)
    commit_every_channel(hub, runtime_config_disable=True)
    applied_before = read_config_status(hub) & reg.RUNTIME_CONFIG_APPLIED  # the select applied
    assert read_config_status(hub) & reg.MANUF_CONFIG_LOCKED
    assert read_channel_status(hub, GPIO) & reg.STATUS_CONFIG_LOCKED
    assert not read_config_status(hub) & reg.RUNTIME_CONFIG_SUPPORTED
    assert not read_channel_status(hub, GPIO) & reg.STATUS_RUNTIME_CONFIG_SUPPORTED

    write_pin_0_direction(hub, DISABLED)
    enable(hub, GPIO)
    assert read_pin_0_direction(hub) == INPUT  # the write and the apply were ignored
    assert read_config_status(hub) & reg.RUNTIME_CONFIG_APPLIED == applied_before  # rejected

    write_config_control(hub, reg.APPLY_CONFIGURATION)  # tries to turn the disable off
    assert not read_config_status(hub) & reg.RUNTIME_CONFIG_SUPPORTED  # ignored once locked


def test_locked_device_takes_runtime_overrides_until_reset(hub: Device) -> None:
    # issue 7: RUNTIME_CONFIG_DISABLE 0, so the locked Device still takes volatile overrides
    commit_every_channel(hub)
    assert read_config_status(hub) & reg.MANUF_CONFIG_LOCKED
    assert read_config_status(hub) & reg.RUNTIME_CONFIG_SUPPORTED
    write_mmio(hub, reg.DEVICE_NAME, b"OVERRIDE".ljust(32, b"\0"))
    write_config_control(hub, reg.APPLY_CONFIGURATION)
    assert read_mmio(hub, reg.DEVICE_NAME, 8) == b"OVERRIDE"
    assert read_config_status(hub) & reg.RUNTIME_CONFIG_APPLIED
    hub.reset()
    assert read_mmio(hub, reg.DEVICE_NAME, 9) == b"OBMF-ICP "
    assert read_config_status(hub) & reg.MANUF_CONFIG_LOCKED  # the lock survives a reset
    assert not read_config_status(hub) & reg.RUNTIME_CONFIG_APPLIED  # a reset clears it


def commit_with_i2c_disabled(hub: Device, *, runtime_config_disable: bool) -> None:
    """Commit Channel 0 and every channel; GPIO, UART and MMIO enabled, I2C disabled."""
    disable = reg.CONTROL_RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    lock = reg.CONTROL_APPLY | reg.CONTROL_LOCK_REQUEST | disable
    for number in (GPIO, UART, MMIO):
        write_channel_control(hub, number, reg.CONTROL_ENABLE | lock)
    write_channel_control(hub, I2C, lock)
    config_disable = reg.RUNTIME_CONFIG_DISABLE if runtime_config_disable else 0
    apply = reg.APPLY_CONFIGURATION
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_REQUEST | config_disable | apply)
    write_config_control(hub, reg.MANUF_CONFIG_LOCK_COMMIT)
    assert read_config_status(hub) & reg.MANUF_CONFIG_LOCKED, "the commit did not lock the Device"


def channel_is_enabled(hub: Device, number: int) -> bool:
    """CHANNEL_STATUS[CHANNEL_ENABLED] (Errata 1): the state, not what CHANNEL_CONTROL read back."""
    return bool(read_channel_status(hub, number) & reg.STATUS_ENABLED)


def test_locked_device_without_runtime_config_ignores_enable_and_disable(hub: Device) -> None:
    # issue 6 and 7, runtime step 5 (program rule, OQ-41): enable and disable need
    # RUNTIME_CONFIG_SUPPORTED
    commit_with_i2c_disabled(hub, runtime_config_disable=True)
    write_channel_control(hub, GPIO, reg.CONTROL_APPLY)  # an apply without ENABLE disables
    write_channel_control(hub, I2C, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    assert channel_is_enabled(hub, GPIO)
    assert not channel_is_enabled(hub, I2C)


def test_locked_device_with_runtime_config_takes_enable_and_disable(hub: Device) -> None:
    # negative control for the test above: the same writes work when the commit left
    # RUNTIME_CONFIG_DISABLE at 0
    commit_with_i2c_disabled(hub, runtime_config_disable=False)
    write_channel_control(hub, GPIO, reg.CONTROL_APPLY)
    write_channel_control(hub, I2C, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    assert not channel_is_enabled(hub, GPIO)
    assert channel_is_enabled(hub, I2C)


def test_unlocked_device_takes_enable_and_disable(hub: Device) -> None:
    # manufacturing mode, nothing committed (program-confirmed 2026-11-30)
    enable(hub, GPIO)
    assert channel_is_enabled(hub, GPIO)
    write_channel_control(hub, GPIO, reg.CONTROL_APPLY)
    assert not channel_is_enabled(hub, GPIO)


def test_reset_clear_error_and_specific_control_work_without_runtime_config(hub: Device) -> None:
    # issue 7, runtime step 5: available at any time while the channel is enabled
    commit_with_i2c_disabled(hub, runtime_config_disable=True)
    write_channel_control(hub, UART, reg.CONTROL_ENABLE | reg.CONTROL_RESET)
    assert read_channel_status(hub, UART) & reg.STATUS_RESET_DONE
    # A channel only reports ERROR with a valid configuration after a rejected apply that a good
    # one followed, and a locked Device ignores applies, so the state is set directly.
    hub.channel_of_type(SerialChannel).error = True
    assert read_channel_status(hub, UART) & reg.STATUS_ERROR

    write_channel_control(hub, UART, reg.CONTROL_ENABLE | reg.CONTROL_CLEAR_ERROR)

    assert not read_channel_status(hub, UART) & reg.STATUS_ERROR
    assert channel_is_enabled(hub, UART)
    specific_control = channel_address(UART, HEADER.specific_control)
    write_mmio(hub, specific_control, bytes([0x07]))
    assert read_mmio(hub, specific_control, 1)[0] & 0x04  # RX override, the volatile override


def test_channel0_apply_sets_runtime_config_applied_even_when_unlocked(hub: Device) -> None:
    # issue 7, confirmed by the program 2026-11-30: an apply to Channel 0 always sets the bit,
    # while an apply to a channel that is not locked does not
    write_pin_0_direction(hub, INPUT)
    enable(hub, GPIO)
    assert not read_config_status(hub) & reg.RUNTIME_CONFIG_APPLIED
    write_mmio(hub, reg.DEVICE_NAME, b"OVERRIDE".ljust(32, b"\0"))
    write_config_control(hub, reg.APPLY_CONFIGURATION)
    assert read_config_status(hub) & reg.RUNTIME_CONFIG_APPLIED


def test_runtime_config_disable_is_what_the_next_apply_uses(hub: Device) -> None:
    # Errata 1 issue 7: write-1, read back as written until the apply; the apply sets the state
    write_config_control(hub, reg.RUNTIME_CONFIG_DISABLE)
    assert read_config_control(hub) == reg.RUNTIME_CONFIG_DISABLE
    assert read_config_status(hub) & reg.RUNTIME_CONFIG_SUPPORTED  # nothing applied yet
    write_config_control(hub, reg.RUNTIME_CONFIG_DISABLE | reg.APPLY_CONFIGURATION)
    assert read_config_control(hub) == 0  # the apply cleared the bit
    assert not read_config_status(hub) & reg.RUNTIME_CONFIG_SUPPORTED
    write_config_control(hub, reg.APPLY_CONFIGURATION)  # an apply with the bit at 0 turns it off
    assert read_config_status(hub) & reg.RUNTIME_CONFIG_SUPPORTED


def test_channel_runtime_config_disable_is_what_the_next_apply_uses(hub: Device) -> None:
    # Errata 1 issue 8: CHANNEL_CONTROL bit 5 behaves like CONFIG_CONTROL bit 0
    enabled = reg.CONTROL_ENABLE
    write_channel_control(hub, GPIO, enabled | reg.CONTROL_RUNTIME_CONFIG_DISABLE)
    control = struct.unpack("<H", read_mmio(hub, channel_address(GPIO, HEADER.control), 2))[0]
    assert control & reg.CONTROL_RUNTIME_CONFIG_DISABLE  # reads back as written
    assert read_channel_status(hub, GPIO) & reg.STATUS_RUNTIME_CONFIG_SUPPORTED
    write_channel_control(
        hub, GPIO, enabled | reg.CONTROL_APPLY | reg.CONTROL_RUNTIME_CONFIG_DISABLE
    )
    control = struct.unpack("<H", read_mmio(hub, channel_address(GPIO, HEADER.control), 2))[0]
    assert control == 0  # the apply cleared both bits
    assert not read_channel_status(hub, GPIO) & reg.STATUS_RUNTIME_CONFIG_SUPPORTED
    write_channel_control(hub, GPIO, enabled | reg.CONTROL_APPLY)
    assert read_channel_status(hub, GPIO) & reg.STATUS_RUNTIME_CONFIG_SUPPORTED


def test_channel_enable_takes_effect_with_the_apply_and_reads_back_until_then(hub: Device) -> None:
    # Errata 1 issue 8: CHANNEL_ENABLE is write-1 and self-clearing after the apply
    write_channel_control(hub, GPIO, reg.CONTROL_ENABLE)
    control = struct.unpack("<H", read_mmio(hub, channel_address(GPIO, HEADER.control), 2))[0]
    assert control == reg.CONTROL_ENABLE
    assert not channel_is_enabled(hub, GPIO)
    write_channel_control(hub, GPIO, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    control = struct.unpack("<H", read_mmio(hub, channel_address(GPIO, HEADER.control), 2))[0]
    assert control == 0
    assert channel_is_enabled(hub, GPIO)


# ---- GPIO output after a reset (Errata 1 issues 2 and 8) and notification commands
PIN_0_PERSIST = PIN_0_DIRECTION + 3
BOTH_EDGES = 5
LOW, HIGH = 0, 1


def save_pin_0_output(hub: Device, default_level: int, persist: int) -> None:
    """Commit pin 0 as an output with this default level, so that a reset reloads it."""
    write_config_control(hub, reg.MANUF_PERSIST_ON_APPLY)
    write_mmio(hub, channel_address(GPIO, PIN_0_DEFAULT_LEVEL), bytes([default_level]))
    write_mmio(hub, channel_address(GPIO, PIN_0_PERSIST), bytes([persist]))
    enable(hub, GPIO)


def set_pin_0(hub: Device, level: int) -> None:
    word = struct.pack("<H", 0 | level << 12)
    assert request(hub, GPIO, bytes([SET_VALUES]) + word).status == Status.SUCCESS


def pin_0_level(hub: Device) -> int:
    return hub.channel_of_type(GpioChannel).pin_level(0)  # 2 means undriven (Hi-Z)


def reset_device(hub: Device) -> None:
    hub.reset()


RESETS = {"channel reset": reset_gpio_channel, "device reset": reset_device}


@pytest.mark.parametrize("reset", RESETS.values(), ids=RESETS)
def test_output_without_persist_returns_to_its_default_level_after_a_reset(
    hub: Device, reset
) -> None:
    save_pin_0_output(hub, default_level=HIGH, persist=0)
    set_pin_0(hub, LOW)
    assert pin_0_level(hub) == LOW
    reset(hub)
    assert pin_0_level(hub) == HIGH


@pytest.mark.parametrize("reset", RESETS.values(), ids=RESETS)
def test_output_with_persist_keeps_its_level_through_a_reset(hub: Device, reset) -> None:
    save_pin_0_output(hub, default_level=HIGH, persist=1)
    set_pin_0(hub, LOW)
    reset(hub)
    assert pin_0_level(hub) == LOW
    assert hub.channel_of_type(GpioChannel).live_status() & STATUS_OUTPUT_PERSIST_ACTIVE


@pytest.mark.parametrize("reset", RESETS.values(), ids=RESETS)
def test_persistent_output_beats_a_hi_z_default(hub: Device, reset) -> None:
    save_pin_0_output(hub, default_level=HI_Z, persist=1)
    set_pin_0(hub, HIGH)
    reset(hub)
    assert pin_0_level(hub) == HIGH


@pytest.mark.parametrize("reset", RESETS.values(), ids=RESETS)
def test_output_without_persist_is_undriven_after_a_reset_when_its_default_is_hi_z(
    hub: Device, reset
) -> None:
    save_pin_0_output(hub, default_level=HI_Z, persist=0)
    set_pin_0(hub, HIGH)
    reset(hub)
    assert pin_0_level(hub) == HI_Z


def raise_two_interrupts(hub: Device) -> list[Message]:
    """The messages the Device sends when input pin 1 changes twice with both edges armed."""
    sent: list[Message] = []

    def send_to_host(message: Message) -> bool:
        sent.append(message)
        return True

    hub.send_to_host = send_to_host
    enable(hub, GPIO)
    arm = struct.pack("<H", 1 | BOTH_EDGES << 12)
    assert request(hub, GPIO, bytes([SET_INTERRUPT_CONFIG]) + arm).status == Status.SUCCESS
    gpio = hub.channel_of_type(GpioChannel)
    gpio.drive_pins([(1, HIGH)])
    gpio.drive_pins([(1, LOW)])
    return sent


def test_notifications_are_acknowledged_requests_by_default(hub: Device) -> None:
    sent = raise_two_interrupts(hub)
    # the second one waits for the host to answer the first (MSG-029)
    assert [message.payload[0] for message in sent] == [INTERRUPT_NOTIFY]


def test_notifications_are_datagrams_when_the_device_yaml_says_so() -> None:
    settings = load_hub_settings()
    channels = tuple(
        replace(channel, datagram_notify=channel.type == "gpio") for channel in settings.channels
    )
    hub = Device(replace(settings, channels=channels))
    sent = raise_two_interrupts(hub)
    # a datagram needs no answer, so nothing waits
    assert [message.payload[0] for message in sent] == [INTERRUPT_NOTIFY_DATAGRAM] * 2


# ---- the UART accepts the line settings that the device yaml lists


def uart_config(
    speed: int = 115200, data_bits: int = 8, stop_bits: int = 1, line: int = 0
) -> bytes:
    return struct.pack("<IBBB", speed, data_bits, stop_bits, line)


def rejects(hub: Device, config: bytes) -> bool:
    return hub.channels[UART].validate(config) is not None


@pytest.mark.parametrize("speed", [9600, 115200, 921600])
def test_uart_accepts_the_rates_of_the_yaml(hub: Device, speed: int) -> None:
    assert not rejects(hub, uart_config(speed=speed))


@pytest.mark.parametrize("speed", [0, 9599, 921601, 3_000_000, 0xFFFFFFFF])
def test_uart_rejects_a_rate_outside_the_yaml_range(hub: Device, speed: int) -> None:
    assert rejects(hub, uart_config(speed=speed))


@pytest.mark.parametrize("parity", [0, 1, 2, 3, 4])
def test_uart_accepts_every_parity(hub: Device, parity: int) -> None:
    assert not rejects(hub, uart_config(line=parity))


@pytest.mark.parametrize("parity", [5, 15])
def test_uart_rejects_a_reserved_parity(hub: Device, parity: int) -> None:
    assert rejects(hub, uart_config(line=parity))


@pytest.mark.parametrize(
    "data_bits, stop_bits", [(7, 1), (5, 1), (8, 2), (8, 0), (255, 1), (8, 255)]
)
def test_uart_rejects_framing_that_the_yaml_does_not_list(
    hub: Device, data_bits: int, stop_bits: int
) -> None:
    assert rejects(hub, uart_config(data_bits=data_bits, stop_bits=stop_bits))


def test_a_transmit_request_whose_count_does_not_match_its_size_gets_status_6(hub: Device) -> None:
    uart = hub.channels[UART]

    status, _ = uart.handle(struct.pack("<BH", 0, 4) + b"abc")
    short_status, _ = uart.handle(b"\x00\x00")  # Size 2: less than operation and count

    assert (status, short_status) == (0x06, 0x06)
    assert uart.transmitted == b""  # no character of a refused request reaches the line


@pytest.mark.parametrize("flow_control", [0, 1, 2, 3])
def test_uart_accepts_every_flow_control(hub: Device, flow_control: int) -> None:
    assert not rejects(hub, uart_config(line=flow_control << 4))


@pytest.mark.parametrize("flow_control", [4, 15])
def test_uart_rejects_a_reserved_flow_control(hub: Device, flow_control: int) -> None:
    assert rejects(hub, uart_config(line=flow_control << 4))


def test_uart_rejects_the_flow_control_that_the_yaml_does_not_list() -> None:
    settings = load_hub_settings()
    channels = tuple(
        replace(c, uart=replace(c.uart, flow_control=("none", "xon_xoff")))
        if c.type == "serial"
        else c
        for c in settings.channels
    )
    hub = Device(replace(settings, channels=channels))
    assert not rejects(hub, uart_config(line=1 << 4))  # XON/XOFF is listed
    assert rejects(hub, uart_config(line=2 << 4))  # RTS/CTS is not
