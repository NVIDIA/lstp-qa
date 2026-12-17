# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Fault injection: the simulated Device misbehaves once, on request, and the link sees it.

Every fault is armed by a command line on the control channel (``simulator/control.py``).  Most
tests here use the in-process line (``bench.device_simulator()``, what ``--simulator`` gives);
the last ones send the same lines over a real TCP connection.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator

import pytest
from simulator import registers as reg
from simulator import trace
from simulator.bench import SimulatorBench
from simulator.control import (
    ControlClient,
    ControlError,
    ControlServer,
    DirectLine,
    FaultCommands,
    SocketLine,
)
from simulator.messages import Status
from utils.obmf.channel0 import ChannelType, read_channel_list, read_obmf_version
from utils.obmf.messages import frame, parse_message, short_read, short_write
from utils.usb.usb import DeviceSimulator, UsbError, UsbStall, WireInterface

GPIO_SLOT = reg.channel_slot(0)
CONFIGURATION_DATA = GPIO_SLOT + reg.ERRATA1_HEADER.configuration_data


def read_device_name_start(link: WireInterface) -> bytes:
    """The first 4 bytes of DEVICE_NAME, from the answer to this request.

    A different register and size than ``read_obmf_version``, so that an answer left over from
    an earlier request cannot be taken for this one.
    """
    reply = link.exchange(short_read(reg.DEVICE_NAME, 4))
    assert reply is not None
    return reply.data[6:]  # header 4, MMIO header 2


def test_the_next_response_carries_a_wrong_size_and_only_that_one(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    faults.answer_with_wrong_size(3)
    wrong = link.exchange(short_read(reg.OBMF_VER, 2))
    right = link.exchange(short_read(reg.OBMF_VER, 2))
    assert wrong is not None and right is not None
    assert struct.unpack_from("<H", wrong.data, 2)[0] == len(wrong.data) - 4 + 3
    assert struct.unpack_from("<H", right.data, 2)[0] == len(right.data) - 4


def test_a_stalled_bulk_in_stays_stalled_until_the_halt_is_cleared(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    link.send_message(short_read(reg.OBMF_VER, 2))
    faults.stall_bulk_in()
    with pytest.raises(UsbStall):
        link.read_message()
    with pytest.raises(UsbStall):
        link.read_message()
    link.transport.clear_halt(0x81)
    assert read_device_name_start(link) == b"OBMF"


def test_a_stall_that_the_clear_does_not_cure_comes_back_as_often_as_asked(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    link.send_message(short_read(reg.OBMF_VER, 2))
    faults.stall_bulk_in(again=1)
    with pytest.raises(UsbStall):
        link.read_message()
    link.transport.clear_halt(0x81)  # the first clear is followed by another halt
    with pytest.raises(UsbStall):
        link.read_message()
    link.transport.clear_halt(0x81)  # the second one cures it
    assert read_device_name_start(link) == b"OBMF"


def test_a_disconnected_device_fails_every_transfer(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    faults.disconnect()
    with pytest.raises(UsbError, match="disconnected"):
        link.send_message(short_read(reg.OBMF_VER, 2))
    with pytest.raises(UsbError, match="disconnected"):
        link.read_message()


def test_channel_0_reports_the_version_it_was_told_to(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    assert read_obmf_version(link) == 0x0100
    faults.report_obmf_version(0x0200)
    assert read_obmf_version(link) == 0x0200


def test_a_request_of_the_devices_own_arrives_as_given(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    request = frame(0, bytes([reg.SHORT_READ, 0]) + struct.pack("<IH", reg.OBMF_VER, 2))
    faults.send_request_to_host(request)
    assert link.read_message().data == request


def test_a_malformed_request_of_the_devices_own_is_not_corrected(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    malformed = bytes([0, 0, 9, 0, 1, 2])  # Size 9, two bytes of payload
    faults.send_request_to_host(malformed)
    assert link.read_message().data == malformed


def test_the_nth_write_into_configuration_data_fails_and_is_not_applied(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    faults.fail_configuration_data_write(reg.TYPE_GPIO, write_number=2)
    assert link.exchange(short_write(CONFIGURATION_DATA + 2, b"\x01")) is not None  # write 1
    with pytest.raises(UsbError, match="transfer error"):
        link.send_message(short_write(CONFIGURATION_DATA + 3, b"\x02"))  # write 2 fails
    assert link.exchange(short_write(CONFIGURATION_DATA + 4, b"\x03")) is not None  # one-shot


def test_a_write_to_another_register_does_not_count(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    faults.fail_configuration_data_write(reg.TYPE_GPIO, write_number=1)
    control = GPIO_SLOT + reg.ERRATA1_HEADER.control
    assert link.exchange(short_write(control, b"\x01")) is not None
    with pytest.raises(UsbError):
        link.send_message(short_write(CONFIGURATION_DATA, b"\x01"))


def test_the_failed_write_never_reaches_the_device(
    bench: SimulatorBench, link: WireInterface, faults: DeviceSimulator
) -> None:
    faults.fail_configuration_data_write(reg.TYPE_GPIO, write_number=1)
    with pytest.raises(UsbError):
        link.send_message(short_write(CONFIGURATION_DATA + 2, b"\x07"))
    pending = bench.device().channels[1].pending
    assert pending[2] != 7


def test_a_preloaded_specific_control_survives_a_channel_reset_and_is_writable(
    link: WireInterface, faults: DeviceSimulator
) -> None:
    scl_override_enable = 1 << 6
    faults.set_channel_specific_control(reg.TYPE_I2C_CONTROLLER, scl_override_enable)
    i2c_slot = reg.channel_slot(1)
    address = i2c_slot + reg.ERRATA1_HEADER.specific_control

    def control() -> int:
        reply = link.exchange(short_read(address, 1))
        assert reply is not None
        return reply.data[-1]

    def channel_status() -> int:
        reply = link.exchange(short_read(i2c_slot + reg.ERRATA1_HEADER.status, 2))
        assert reply is not None
        return struct.unpack_from("<H", reply.data, 6)[0]

    assert control() == scl_override_enable
    reset_reply = link.exchange(
        short_write(i2c_slot + reg.ERRATA1_HEADER.control, bytes([reg.CONTROL_RESET]))
    )
    assert reset_reply is not None
    assert parse_message(reset_reply.data).status == Status.SUCCESS
    assert (
        channel_status() & reg.STATUS_RESET_DONE
    )  # the reset happened, so the preload survived it
    assert control() == scl_override_enable
    link.exchange(short_write(address, bytes([scl_override_enable | 0x01])))
    assert control() == scl_override_enable | 0x01


def test_a_hub_with_every_supported_channel_type_can_offer_them(
    faults: DeviceSimulator, link: WireInterface
) -> None:
    faults.offer_every_channel_type()
    assert {channel.type for channel in read_channel_list(link)} == {
        ChannelType.MMIO,
        ChannelType.GPIO,
        ChannelType.SERIAL,
        ChannelType.I2C_CONTROLLER,
    }


def test_every_fault_is_marked_in_the_trace(link: WireInterface, faults: DeviceSimulator) -> None:
    with trace.captured(logic_too=False) as captured:
        faults.report_obmf_version(0x0200)
        faults.answer_with_wrong_size(1)
        link.exchange(short_read(reg.OBMF_VER, 2))
    text = captured.getvalue()
    assert "!! fault: OBMF_VER now reads 0x0200" in text
    assert "!! fault armed: the next response gets a Size 1 too large" in text
    assert "!! fault: this response says Size" in text


# ---- the command lines
def test_help_lists_every_command(commands: FaultCommands) -> None:
    reply = commands.execute("help")
    for name in ("report-version", "wrong-size", "stall-bulk-in", "disconnect", "send-request"):
        assert name in reply


def test_help_explains_one_command(commands: FaultCommands) -> None:
    assert commands.execute("help wrong-size").startswith("ok wrong-size <extra-bytes>:")


def test_nothing_is_armed_until_a_command_arms_it(commands: FaultCommands) -> None:
    assert commands.execute("status") == "ok armed: nothing"


def test_status_lists_what_is_armed(commands: FaultCommands) -> None:
    commands.execute("wrong-size 2")
    commands.execute("fail-config-write gpio 3")
    status = commands.execute("status")
    assert "wrong-size 2" in status and "fail-config-write: write 3" in status


def test_clear_faults_forgets_what_was_armed_and_did_not_fire(commands: FaultCommands) -> None:
    commands.execute("wrong-size 2")
    commands.execute("fail-config-write gpio 3")
    assert commands.execute("clear-faults").startswith("ok")
    assert commands.execute("status") == "ok armed: nothing"


def test_clear_faults_takes_back_a_disconnect_that_nothing_has_met(
    link: WireInterface, commands: FaultCommands
) -> None:
    commands.execute("disconnect")

    reply = commands.execute("clear-faults")

    assert "disconnect" in reply
    assert read_obmf_version(link) == 0x0100  # the next USB operation does not fail


def test_clear_faults_cannot_plug_a_device_that_has_already_left_the_bus_back_in(
    link: WireInterface, commands: FaultCommands
) -> None:
    commands.execute("disconnect")
    with pytest.raises(UsbError, match="disconnected"):  # the disconnect has happened
        link.send_message(short_read(reg.OBMF_VER, 2))

    commands.execute("clear-faults")

    with pytest.raises(UsbError, match="disconnected"):
        link.send_message(short_read(reg.OBMF_VER, 2))
    assert commands.execute("connect").startswith("ok")  # only connect does that


def test_clear_faults_leaves_the_version_override_alone(
    link: WireInterface, commands: FaultCommands
) -> None:
    commands.execute("report-version 0x0200")

    commands.execute("clear-faults")

    assert read_obmf_version(link) == 0x0200


def test_a_negative_stall_count_is_refused(commands: FaultCommands) -> None:
    reply = commands.execute("stall-bulk-in -1")

    assert reply.startswith("error") and "negative" in reply
    assert commands.execute("status") == "ok armed: nothing"


def test_halting_bulk_in_with_a_negative_count_is_refused(
    bench: SimulatorBench, link: WireInterface
) -> None:
    with pytest.raises(ValueError, match="negative"):
        bench.current.function.halt_bulk_in(-1)


def test_the_i2c_log_of_no_transfers_is_refused(commands: FaultCommands) -> None:
    reply = commands.execute("i2c-log 0")

    assert reply.startswith("error") and "at least 1" in reply


def test_clear_faults_undoes_a_specific_control_preload(commands: FaultCommands) -> None:
    # TS-DRV-CFG-002 holds SCL low this way; the next test's I2C requests found the bus busy
    i2c = next(
        c for c in commands._current().device.channels.values()
        if c.type_code == reg.TYPE_I2C_CONTROLLER
    )  # fmt: skip
    reset_value = i2c.CONTROL_RESET_VALUE
    writable_bits = i2c.CONTROL_VALUE_BITS
    commands.execute("specific-control i2c-controller 0x40")
    assert not i2c.scl_high
    i2c.reset()
    assert not i2c.scl_high  # the preload outlives a channel reset, by design

    reply = commands.execute("clear-faults")

    assert reply.startswith("ok") and i2c.label in reply
    assert i2c.scl_high
    assert i2c.CONTROL_RESET_VALUE == reset_value
    assert i2c.CONTROL_VALUE_BITS == writable_bits
    assert i2c.specific_control == reset_value
    i2c.reset()
    assert i2c.specific_control == reset_value


def test_two_preloads_are_both_undone(commands: FaultCommands) -> None:
    i2c = next(
        c for c in commands._current().device.channels.values()
        if c.type_code == reg.TYPE_I2C_CONTROLLER
    )  # fmt: skip
    reset_value = i2c.CONTROL_RESET_VALUE
    commands.execute("specific-control i2c-controller 0x40")
    commands.execute("specific-control i2c-controller 0x20")
    commands.execute("clear-faults")
    assert i2c.specific_control == reset_value


@pytest.mark.parametrize(
    "line, text",
    [
        ("", "empty command"),
        ("explode", "unknown command 'explode'"),
        ("wrong-size", "usage: wrong-size <extra-bytes>"),
        ("wrong-size many", "not a number"),
        ("send-request zz", "hexadecimal"),
        ("fail-config-write toaster 1", "channel type 'toaster'"),
        ("fail-config-write gpio 0", "counts from 1"),
    ],
)
def test_a_bad_command_line_is_refused_with_a_reason(
    commands: FaultCommands, line: str, text: str
) -> None:
    reply = commands.execute(line)
    assert reply.startswith("error") and text in reply
    assert commands.execute("status") == "ok armed: nothing"


def test_a_refused_command_reaches_the_test_as_an_error(commands: FaultCommands) -> None:
    client = ControlClient(DirectLine(commands))
    with pytest.raises(ControlError, match="usage: wrong-size"):
        client.command("wrong-size")


def test_a_request_cannot_be_sent_before_the_host_configured_the_function(
    bench: SimulatorBench,
) -> None:
    function = bench.open().transport.function  # opened but not configured: no ``with``
    function.set_configuration(0)
    commands = FaultCommands(lambda: function)
    assert "not configured" in commands.execute("send-request 00 00 00 00")


# ---- over TCP
@pytest.fixture
def tcp(commands: FaultCommands) -> Iterator[ControlClient]:
    server = ControlServer(commands, ("127.0.0.1", 0))
    server.start()
    yield ControlClient(SocketLine("127.0.0.1", server.port))
    server.stop()


def test_a_fault_armed_over_tcp_reaches_the_link(link: WireInterface, tcp: ControlClient) -> None:
    tcp.report_obmf_version(0x0200)
    assert read_obmf_version(link) == 0x0200


def test_a_refusal_comes_back_over_tcp(tcp: ControlClient) -> None:
    with pytest.raises(ControlError, match="usage"):
        tcp.command("stall-bulk-in 1 2")


def test_the_control_port_takes_several_commands_in_a_row(tcp: ControlClient) -> None:
    for _ in range(3):
        assert tcp.command("status") == "armed: nothing"


def test_a_host_and_port_are_parsed() -> None:
    assert SocketLine.parse("lab-pc:4000").address == ("lab-pc", 4000)
    assert SocketLine.parse("lab-pc").address == ("lab-pc", 3241)
