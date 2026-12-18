# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated I2C bus: what the device yaml says (speeds, options, targets), and the faults a
lab can put on the bus (held lines, a busy bus, NACKs, lost arbitration, SMBALERT#)."""

from __future__ import annotations

import struct
from dataclasses import replace

import pytest
from simulator import registers as reg
from simulator.config import load_hub_settings
from simulator.device import Device
from simulator.gpio import LEVEL_LOW, SET_INTERRUPT_CONFIG, GpioChannel
from simulator.i2c import (
    ALWAYS,
    ARBITRATION_LOST,
    BUS_BUSY,
    BUS_TIMEOUT,
    CONFIG,
    CONTROL_AUTO_BUS_RECOVERY_ENABLE,
    CONTROL_SCL_OVERRIDE_ENABLE,
    CONTROL_SCL_STATE,
    CONTROL_SDA_OVERRIDE_ENABLE,
    CONTROL_SDA_STATE,
    CONTROL_TRIGGER_BUS_RECOVERY,
    NACK,
    REQUEST,
    STATUS_BUS_RECOVERY_FAILED,
    STATUS_BUS_RECOVERY_SUCCESS,
    STATUS_SCL_LOW_TIMEOUT,
    STATUS_SDA_LOW_TIMEOUT,
    I2cControllerChannel,
)
from simulator.messages import Message, Status
from simulator.testing import (
    ManualClock,
    hub_i2c_settings,
    new_i2c_channel,
    send_i2c_request as send,
)
from utils.device_i2c import I2cDevice, I2cRegister, i2c_settings

EEPROM, SENSOR = 0x50, 0x48  # addresses in simulator_usb_hub.yaml
FRU = 0x52  # not on the hub: ``test_the_fru_header...`` puts one on the bus
READ, WRITE, WRITE_READ = 0, 1, 3
SPEED, OPTIONS, GLITCH, SCL_TIMEOUT, SDA_TIMEOUT, RETRIES = (0, 1, 2, 4, 5, 6)  # config offsets
ALERT_PIN = 12


def read_byte(i2c: I2cControllerChannel, address: int = EEPROM) -> int:
    status, _ = send(i2c, READ, address, read=1)
    return status


def configure(i2c: I2cControllerChannel, **fields: int) -> bool:
    """Write the named fields of CONFIGURATION_DATA and apply; True if the channel accepted."""
    offsets = {
        "speed": SPEED, "glitch": GLITCH, "scl_timeout": SCL_TIMEOUT,
        "sda_timeout": SDA_TIMEOUT, "retries": RETRIES,
    }  # fmt: skip
    for name, value in fields.items():
        i2c.write_byte(reg.ERRATA1_HEADER.configuration_data + offsets[name], value)
    i2c.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    return i2c.valid


def write_control(i2c: I2cControllerChannel, value: int) -> None:
    i2c.write_byte(reg.ERRATA1_HEADER.specific_control, value)


def status_bits(i2c: I2cControllerChannel) -> int:
    return i2c.sticky


# ------------------------------------------------------------------------ speeds and options
def test_the_hub_boots_at_its_default_speed_with_its_options() -> None:
    config = CONFIG.unpack(new_i2c_channel().applied)
    assert config == (1, 0b0111, 0, 0, 0, 0)  # 400 kHz; recovery, auto recovery, override


def test_every_listed_speed_is_accepted_and_the_bus_runs_at_it(i2c: I2cControllerChannel) -> None:
    for code, khz in ((0, 100), (1, 400), (2, 1000)):
        assert configure(i2c, speed=code)
        assert read_byte(i2c) == Status.SUCCESS
        assert i2c.bus_log[-1].scl_khz == khz


def test_a_defined_speed_that_the_hub_does_not_list_is_refused(i2c: I2cControllerChannel) -> None:
    assert not configure(i2c, speed=3)  # 3.4 MHz
    assert configure(i2c, speed=1)  # the next apply with a good value is accepted again


@pytest.mark.parametrize("code", [4, 127, 128, 255])  # Errata 1 issue 9: 4-255
def test_a_reserved_speed_code_is_refused(i2c: I2cControllerChannel, code: int) -> None:
    assert not configure(i2c, speed=code)


def test_a_hub_that_lists_3_4_mhz_accepts_it() -> None:
    settings = replace(hub_i2c_settings(), speeds_khz=(100, 400, 1000, 3400))
    assert configure(new_i2c_channel(settings), speed=3)


def test_the_arbitration_retries_field_takes_0_to_4_and_no_more(i2c: I2cControllerChannel) -> None:
    for retries in range(5):
        assert configure(i2c, retries=retries)
    assert not configure(i2c, retries=5)


@pytest.mark.parametrize(
    "field, value",
    [("scl_timeout", 10), ("retries", 1), ("glitch", 50)],  # the hub has no glitch filter either
)
def test_a_field_the_hub_does_not_implement_must_stay_zero(field: str, value: int) -> None:
    settings = replace(hub_i2c_settings(), bus_timeouts=False, max_arbitration_retries=0)
    fresh_channel = new_i2c_channel(settings)  # one per refusal: a refused apply leaves an error

    assert not configure(fresh_channel, **{field: value})

    assert configure(new_i2c_channel(settings), scl_timeout=0, retries=0, glitch=0)


def test_the_options_byte_is_read_only(i2c: I2cControllerChannel) -> None:
    i2c.write_byte(reg.ERRATA1_HEADER.configuration_data + OPTIONS, 0)
    i2c.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    assert i2c.applied[OPTIONS] == 0b0111


def test_the_control_bits_of_a_function_the_hub_lacks_read_zero() -> None:
    settings = replace(hub_i2c_settings(), auto_bus_recovery=False, bus_override=False)
    channel = new_i2c_channel(settings)
    write_control(channel, 0xFF)
    assert channel.specific_control == CONTROL_SDA_STATE | CONTROL_SCL_STATE


# ---------------------------------------------------------------------------- the targets
def test_an_address_nobody_has_is_not_acknowledged(i2c: I2cControllerChannel) -> None:
    assert read_byte(i2c, 0x33) == NACK
    assert i2c.bus_log[-1].outcome == "nack"


def test_an_eeprom_returns_what_was_written_once_the_write_cycle_is_over(
    i2c: I2cControllerChannel, clock: ManualClock
) -> None:
    assert send(i2c, WRITE, EEPROM, bytes([0x10, 0xDE, 0xAD]))[0] == Status.SUCCESS
    assert read_byte(i2c) == NACK  # in its write cycle: no acknowledge
    clock.now += 0.006  # write_cycle_ms is 5
    status, response = send(i2c, WRITE_READ, EEPROM, bytes([0x10]), read=2)
    assert status == Status.SUCCESS and response[-2:] == b"\xde\xad"


def test_the_fru_header_reads_back_and_the_checksum_adds_up(clock: ManualClock) -> None:
    settings = hub_i2c_settings()
    common_header = bytes([0x01, 0, 0, 0, 0, 0, 0, 0xFF])
    fru = I2cDevice(
        address=FRU, type="fru", name="board FRU", fixed_register=I2cRegister(0, common_header)
    )
    i2c = new_i2c_channel(replace(settings, devices=(*settings.devices, fru)), clock)
    _, response = send(i2c, WRITE_READ, FRU, bytes([0]), read=8)
    header = response[-8:]
    assert header[0] == 1 and sum(header) % 256 == 0


def test_a_register_device_keeps_its_fixed_register_and_changes_its_rw_register(
    i2c: I2cControllerChannel,
) -> None:
    send(i2c, WRITE, SENSOR, bytes([0x00, 0xFF, 0xFF, 0x5A]))  # try fixed (2) and rw (1)
    _, fixed = send(i2c, WRITE_READ, SENSOR, bytes([0x00]), read=2)
    _, rw = send(i2c, WRITE_READ, SENSOR, bytes([0x02]), read=1)
    assert fixed[-2:] == b"\x19\x80"
    assert rw[-1:] == b"\x5a"


def test_a_two_byte_eeprom_address_sets_the_pointer() -> None:
    eeprom = {"address": 0x51, "type": "eeprom", "size": 1024, "address_bytes": 2}
    channel = new_i2c_channel(i2c_settings({"devices": [eeprom]}))
    send(channel, WRITE, 0x51, bytes([0x02, 0x00, 0x77]))  # pointer 0x0200
    channel.targets[0x51]._busy_until = 0  # skip the (0 ms) write cycle
    _, response = send(channel, WRITE_READ, 0x51, bytes([0x02, 0x00]), read=1)
    assert response[-1] == 0x77


# ------------------------------------------------------------------------------ the faults
def test_a_held_scl_gives_the_generic_timeout_until_a_limit_is_set(
    i2c: I2cControllerChannel,
) -> None:
    i2c.faults.scl_held_low = True
    assert read_byte(i2c) == Status.TIMEOUT  # MSG-034 reads this
    configure(i2c, scl_timeout=10)
    assert read_byte(i2c) == BUS_TIMEOUT
    assert status_bits(i2c) & STATUS_SCL_LOW_TIMEOUT
    assert not status_bits(i2c) & STATUS_SDA_LOW_TIMEOUT


def test_a_held_sda_times_out_and_the_status_bit_stays_until_cleared(
    i2c: I2cControllerChannel,
) -> None:
    configure(i2c, sda_timeout=10)
    i2c.faults.sda_stuck = "target"
    assert read_byte(i2c) == BUS_TIMEOUT and read_byte(i2c) == BUS_TIMEOUT
    i2c.release_faults()
    assert read_byte(i2c) == Status.SUCCESS
    assert status_bits(i2c) & STATUS_SDA_LOW_TIMEOUT  # sticky
    write_control(i2c, 0b1000)  # CLEAR_STATUS
    assert status_bits(i2c) == 0


def test_a_bus_recovery_frees_sda_that_a_target_holds(i2c: I2cControllerChannel) -> None:
    configure(i2c, sda_timeout=10)
    i2c.faults.sda_stuck = "target"
    assert read_byte(i2c) == BUS_TIMEOUT
    write_control(i2c, CONTROL_SDA_STATE | CONTROL_SCL_STATE | CONTROL_TRIGGER_BUS_RECOVERY)
    assert status_bits(i2c) & STATUS_BUS_RECOVERY_SUCCESS
    assert not status_bits(i2c) & STATUS_BUS_RECOVERY_FAILED
    assert i2c.recovery_clock_pulses == 9
    assert read_byte(i2c) == Status.SUCCESS
    assert not i2c.specific_control & CONTROL_TRIGGER_BUS_RECOVERY  # an action, not a bit


def test_a_bus_recovery_fails_when_nothing_can_free_the_line(i2c: I2cControllerChannel) -> None:
    i2c.faults.sda_stuck = "permanent"
    write_control(i2c, CONTROL_TRIGGER_BUS_RECOVERY)
    assert status_bits(i2c) & STATUS_BUS_RECOVERY_FAILED
    assert not status_bits(i2c) & STATUS_BUS_RECOVERY_SUCCESS


def test_a_bus_recovery_cannot_free_a_held_scl(i2c: I2cControllerChannel) -> None:
    i2c.faults.scl_held_low = True
    write_control(i2c, CONTROL_TRIGGER_BUS_RECOVERY)
    assert status_bits(i2c) & STATUS_BUS_RECOVERY_FAILED


def test_the_last_recovery_decides_which_of_the_two_bits_is_set(i2c: I2cControllerChannel) -> None:
    i2c.faults.sda_stuck = "permanent"
    write_control(i2c, CONTROL_TRIGGER_BUS_RECOVERY)
    i2c.release_faults()
    write_control(i2c, CONTROL_TRIGGER_BUS_RECOVERY)
    bits = status_bits(i2c)
    assert bits & STATUS_BUS_RECOVERY_SUCCESS and not bits & STATUS_BUS_RECOVERY_FAILED


def test_automatic_recovery_starts_after_the_sda_timeout_only_when_enabled(
    i2c: I2cControllerChannel,
) -> None:
    configure(i2c, sda_timeout=10)
    i2c.faults.sda_stuck = "target"
    assert read_byte(i2c) == BUS_TIMEOUT
    assert i2c.recovery_clock_pulses == 0  # not enabled yet
    write_control(i2c, CONTROL_SDA_STATE | CONTROL_SCL_STATE | CONTROL_AUTO_BUS_RECOVERY_ENABLE)
    assert read_byte(i2c) == BUS_TIMEOUT  # this request still fails ...
    assert status_bits(i2c) & STATUS_BUS_RECOVERY_SUCCESS  # ... and the recovery has run
    assert read_byte(i2c) == Status.SUCCESS


def test_an_overridden_line_makes_the_bus_busy_until_it_is_released(
    i2c: I2cControllerChannel,
) -> None:
    both = CONTROL_SDA_OVERRIDE_ENABLE | CONTROL_SCL_OVERRIDE_ENABLE
    write_control(i2c, CONTROL_SCL_STATE | CONTROL_SDA_OVERRIDE_ENABLE)  # SDA_STATE = 0
    assert read_byte(i2c) == BUS_BUSY
    write_control(i2c, CONTROL_SCL_STATE | CONTROL_SDA_STATE | both)  # released
    assert read_byte(i2c) == Status.SUCCESS
    write_control(i2c, CONTROL_SDA_STATE | CONTROL_SCL_OVERRIDE_ENABLE)  # SCL_STATE = 0
    assert read_byte(i2c) == BUS_BUSY
    write_control(i2c, CONTROL_SDA_STATE | CONTROL_SCL_STATE)  # override off
    assert read_byte(i2c) == Status.SUCCESS


def test_a_bus_owned_by_another_controller_is_busy(i2c: I2cControllerChannel) -> None:
    i2c.faults.bus_busy = True
    assert read_byte(i2c) == BUS_BUSY
    i2c.release_faults()
    assert read_byte(i2c) == Status.SUCCESS


def test_the_next_n_requests_are_not_acknowledged(i2c: I2cControllerChannel) -> None:
    i2c.faults.nack_requests = 2
    assert [read_byte(i2c) for _ in range(3)] == [NACK, NACK, Status.SUCCESS]


def test_every_request_is_not_acknowledged_until_the_fault_is_released(
    i2c: I2cControllerChannel,
) -> None:
    i2c.faults.nack_requests = ALWAYS
    assert [read_byte(i2c) for _ in range(5)] == [NACK] * 5
    i2c.release_faults()
    assert read_byte(i2c) == Status.SUCCESS


@pytest.mark.parametrize(
    ("retries", "lost", "status", "attempts"),
    [
        (0, 1, ARBITRATION_LOST, 1),  # no retry: the first loss is final
        (2, 2, Status.SUCCESS, 3),  # lost twice, the third attempt wins
        (2, 3, ARBITRATION_LOST, 3),  # lost on all three attempts
        (4, 4, Status.SUCCESS, 5),
        (4, 0, Status.SUCCESS, 1),
    ],
)
def test_arbitration_is_retried_as_often_as_the_field_says(
    i2c: I2cControllerChannel, retries: int, lost: int, status: int, attempts: int
) -> None:
    configure(i2c, retries=retries)
    i2c.faults.lost_arbitrations = lost
    assert read_byte(i2c) == status
    assert len(i2c.bus_log) == attempts  # every try is on the bus; the last one is "ok" or lost
    assert [t.outcome for t in i2c.bus_log].count("arbitration lost") == min(lost, attempts)


def test_the_bus_log_records_each_transfer(i2c: I2cControllerChannel, clock: ManualClock) -> None:
    send(i2c, WRITE, EEPROM, bytes([0, 1, 2]))
    clock.now += 0.101  # past the write cycle
    send(i2c, WRITE_READ, EEPROM, bytes([0]), read=2)
    first, second = i2c.bus_log
    assert (first.address, first.write, first.outcome) == (EEPROM, bytes([0, 1, 2]), "ok")
    assert (second.write, second.read, second.scl_khz) == (bytes([0]), bytes([1, 2]), 400)


# ------------------------------------------------------------------------------- SMBALERT#
def hub_with_alert() -> tuple[Device, GpioChannel, I2cControllerChannel, list[Message]]:
    hub = Device(load_hub_settings())
    sent: list[Message] = []
    hub.send_to_host = lambda message: sent.append(message) or True
    gpio = hub.channel_of_type(GpioChannel)
    gpio.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    arm = struct.pack("<H", ALERT_PIN | LEVEL_LOW << 12)
    gpio.handle(bytes([SET_INTERRUPT_CONFIG]) + arm)
    i2c = hub.channel_of_type(I2cControllerChannel)
    i2c.write_byte(reg.ERRATA1_HEADER.control, reg.CONTROL_ENABLE | reg.CONTROL_APPLY)
    return hub, gpio, i2c, sent


def test_smbalert_idles_high() -> None:
    _, gpio, _, sent = hub_with_alert()
    assert gpio.pin_level(ALERT_PIN) == 1
    assert sent == []


def test_an_alerting_target_pulls_the_pin_low_and_the_host_reads_its_address() -> None:
    _, gpio, i2c, sent = hub_with_alert()
    i2c.raise_alert(SENSOR)
    assert gpio.pin_level(ALERT_PIN) == 0
    assert len(sent) == 1  # the interrupt notification for the pin
    status, response = i2c.handle(REQUEST.pack(READ, 0x0C, 1))
    assert status == Status.SUCCESS and response[-1] == SENSOR << 1
    assert gpio.pin_level(ALERT_PIN) == 1  # released once nobody alerts
    assert i2c.handle(REQUEST.pack(READ, 0x0C, 1))[0] == NACK  # nobody left to answer


def test_the_lowest_alerting_address_answers_first_and_the_pin_stays_low_for_the_next() -> None:
    settings = hub_i2c_settings()
    sensor = settings.device(SENSOR)
    other = replace(sensor, address=0x49)
    channel = new_i2c_channel(replace(settings, devices=(*settings.devices, other)))
    levels = []
    channel.alert_line = levels.append
    channel.raise_alert(0x49)
    channel.raise_alert(SENSOR)
    answers = [channel.handle(REQUEST.pack(READ, 0x0C, 1))[1][-1] for _ in range(2)]
    assert answers == [SENSOR << 1, 0x49 << 1]
    assert levels == [0, 0, 1]  # high again only after the second answer


def test_a_device_that_cannot_alert_is_refused(i2c: I2cControllerChannel) -> None:
    with pytest.raises(ValueError, match="cannot raise SMBALERT#"):
        i2c.raise_alert(EEPROM)
