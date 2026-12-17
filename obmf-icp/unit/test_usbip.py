# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The USB/IP server, driven by a small client that plays the part of the Linux kernel.

The client sends what ``vhci_hcd`` sends (see ``simulator/usbip.py`` for the wire format) over
a real TCP connection to a server on localhost.  Whether a real kernel accepts the server is
checked on a Linux machine, see ``simulator/README.md``.
"""

from __future__ import annotations

import socket
import struct
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from simulator import registers as reg
from simulator import usbip
from simulator.control import ControlServer, FaultCommands, SocketLine
from simulator.config import DEFAULT_CONFIG, load_hub_settings
from simulator.device import Device
from simulator.messages import Message
from simulator.usb import UsbFunction, configuration_descriptor, device_descriptor
from simulator.usbip import (
    BASIC, CMD_SUBMIT, CMD_UNLINK, DEVICE_RECORD, DIR_IN, DIR_OUT, OP_HEADER, RET_SUBMIT,
    RET_UNLINK, RETURN, SUBMIT, UNLINK, UNLINK_RETURN, VERSION, UsbipServer,
)  # fmt: skip

BUSID = b"1-1"
GET_DESCRIPTOR_DEVICE = struct.pack("<BBHHH", 0x80, 6, 0x0100, 0, 18)
SET_CONFIGURATION_1 = struct.pack("<BBHHH", 0x00, 9, 1, 0, 0)
TIMEOUT_S = 2.0
INTERRUPT_ENDPOINT = usbip.INTERRUPT_ENDPOINT


def serve(device_file: Path) -> Iterator[UsbipServer]:
    settings = load_hub_settings(device_file)
    function = UsbFunction(Device(settings), settings.usb, packet_size=512)
    running = UsbipServer(function, ("127.0.0.1", 0))
    running.start()
    yield running
    running.stop()


@pytest.fixture
def server() -> Iterator[UsbipServer]:
    yield from serve(DEFAULT_CONFIG)  # the default hub: its notifications come on Bulk IN


@pytest.fixture
def interrupt_server() -> Iterator[UsbipServer]:
    yield from serve(DEFAULT_CONFIG.with_name("simulator_interrupt_in_out.yaml"))  # endpoint 2


class Kernel:
    """The client side: sends commands, reads answers, numbers the transfers."""

    def __init__(self, server: UsbipServer) -> None:
        self.connection = socket.create_connection(("127.0.0.1", server.port), timeout=TIMEOUT_S)
        self.sequence = 0

    def close(self) -> None:
        self.connection.close()

    def read(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.connection.recv(size - len(data))
            assert chunk, "the server closed the connection"
            data += chunk
        return data

    def operation(self, code: int, payload: bytes = b"") -> tuple[int, bytes]:
        self.connection.sendall(OP_HEADER.pack(VERSION, code, 0) + payload)
        _version, _code, status = OP_HEADER.unpack(self.read(OP_HEADER.size))
        return status, b""

    def import_device(self) -> int:
        status, _ = self.operation(usbip.OP_REQ_IMPORT, BUSID.ljust(32, b"\0"))
        if status == 0:
            self.read(DEVICE_RECORD.size)
        return status

    def submit(self, direction: int, endpoint: int, length: int, setup=bytes(8), data=b"") -> int:
        self.sequence += 1
        header = BASIC.pack(CMD_SUBMIT, self.sequence, 0x10002, direction, endpoint)
        body = SUBMIT.pack(0, length, 0, 0xFFFFFFFF, 0, setup)
        self.connection.sendall(header + body + data)
        return self.sequence

    def unlink(self, seqnum: int) -> int:
        self.sequence += 1
        header = BASIC.pack(CMD_UNLINK, self.sequence, 0x10002, DIR_OUT, 0)
        self.connection.sendall(header + UNLINK.pack(seqnum))
        return self.sequence

    def answer(self, direction: int = DIR_IN) -> tuple[int, int, bytes]:
        """The next RET_SUBMIT: (seqnum, status, data)."""
        command, seqnum, *_ = BASIC.unpack(self.read(BASIC.size))
        assert command == RET_SUBMIT
        status, actual, *_ = RETURN.unpack(self.read(RETURN.size))
        return seqnum, status, self.read(actual) if direction == DIR_IN else b""

    def control_in(self, setup: bytes, length: int) -> tuple[int, bytes]:
        self.submit(DIR_IN, 0, length, setup)
        _, status, data = self.answer()
        return status, data

    def control_out(self, setup: bytes) -> int:
        self.submit(DIR_OUT, 0, 0, setup)
        return self.answer(DIR_OUT)[1]


@pytest.fixture
def kernel(server: UsbipServer) -> Iterator[Kernel]:
    client = Kernel(server)
    yield client
    client.close()


@pytest.fixture
def attached(kernel: Kernel) -> Kernel:
    assert kernel.import_device() == 0
    assert kernel.control_out(SET_CONFIGURATION_1) == 0
    return kernel


def channel_0_read_message() -> bytes:
    """A Short Read of the two bytes at OBMF_VER, as one OBMF-ICP message."""
    payload = bytes([0, 0]) + struct.pack("<IH", 0, 2)  # Short Read: command 0, address, length
    return bytes([0, 0]) + struct.pack("<H", len(payload)) + payload


# ---- the handshake
def test_device_list_names_the_simulated_hub(kernel: Kernel) -> None:
    kernel.connection.sendall(OP_HEADER.pack(VERSION, usbip.OP_REQ_DEVLIST, 0))
    _version, code, status = OP_HEADER.unpack(kernel.read(OP_HEADER.size))
    assert (code, status) == (usbip.OP_REP_DEVLIST, 0)
    assert struct.unpack(">I", kernel.read(4)) == (1,)
    record = DEVICE_RECORD.unpack(kernel.read(DEVICE_RECORD.size))
    busid, speed, vendor_id, product_id = record[1], record[4], record[5], record[6]
    assert busid.rstrip(b"\0") == BUSID
    assert (speed, vendor_id, product_id) == (3, 0x1209, 0xB0F1)  # high speed
    assert kernel.read(4) == bytes([0xEF, 0x09, 0x01, 0x00])  # the OBMF-ICP interface


def test_import_of_an_unknown_bus_id_is_refused(kernel: Kernel) -> None:
    status, _ = kernel.operation(usbip.OP_REQ_IMPORT, b"9-9".ljust(32, b"\0"))
    assert status != 0


def test_a_second_host_cannot_attach_while_the_first_is_attached(
    attached: Kernel, server: UsbipServer
) -> None:
    second = Kernel(server)
    try:
        assert second.import_device() != 0
    finally:
        second.close()


def test_the_device_can_be_attached_again_after_a_detach(server: UsbipServer) -> None:
    first = Kernel(server)
    assert first.import_device() == 0
    first.close()
    for _ in range(100):  # the server notices the detach on its own thread
        second = Kernel(server)
        if second.import_device() == 0:
            second.close()
            return
        second.close()
        time.sleep(0.01)
    pytest.fail("the device could not be attached again after the first host detached")


# ---- the control pipe
def test_device_descriptor_is_what_the_function_says(attached: Kernel, server: UsbipServer) -> None:
    status, data = attached.control_in(GET_DESCRIPTOR_DEVICE, 18)
    assert status == 0
    assert data == device_descriptor(server.function.usb)


def test_configuration_descriptor_is_read_in_two_steps(
    attached: Kernel, server: UsbipServer
) -> None:
    get_header = struct.pack("<BBHHH", 0x80, 6, 0x0200, 0, 9)
    _, header = attached.control_in(get_header, 9)
    (total,) = struct.unpack_from("<H", header, 2)
    get_all = struct.pack("<BBHHH", 0x80, 6, 0x0200, 0, total)
    _, everything = attached.control_in(get_all, total)
    assert everything == configuration_descriptor(server.function.usb, 512)


def test_an_unknown_descriptor_stalls(attached: Kernel) -> None:
    status, _ = attached.control_in(struct.pack("<BBHHH", 0x80, 6, 0x0F00, 0, 5), 5)
    assert status == -usbip.EPIPE


def test_set_configuration_configures_the_function(kernel: Kernel, server: UsbipServer) -> None:
    assert kernel.import_device() == 0
    assert not server.function.configured
    assert kernel.control_out(SET_CONFIGURATION_1) == 0
    assert server.function.configured
    get_configuration = struct.pack("<BBHHH", 0x80, 8, 0, 0, 1)
    assert kernel.control_in(get_configuration, 1) == (0, b"\x01")


def test_attaching_resets_the_device(kernel: Kernel, server: UsbipServer) -> None:
    server.function.set_configuration(1)
    assert kernel.import_device() == 0
    assert not server.function.configured


def test_a_halted_endpoint_reports_it_and_clear_feature_ends_it(attached: Kernel) -> None:
    attached.submit(DIR_OUT, 1, 2000, data=bytes(2000))  # more than wMaxWrTransferSize
    assert attached.answer(DIR_OUT)[1] == -usbip.EPIPE
    status, halted = attached.control_in(struct.pack("<BBHHH", 0x82, 0, 0, 0x01, 2), 2)
    assert (status, halted) == (0, b"\x01\x00")
    clear_halt = struct.pack("<BBHHH", 0x02, 1, 0, 0x01, 0)
    assert attached.control_out(clear_halt) == 0
    _, halted = attached.control_in(struct.pack("<BBHHH", 0x82, 0, 0, 0x01, 2), 2)
    assert halted == b"\x00\x00"


def test_a_port_reset_unconfigures_the_function(attached: Kernel, server: UsbipServer) -> None:
    reset_port = struct.pack("<BBHHH", 0x23, 3, 4, 1, 0)
    assert attached.control_out(reset_port) == 0
    assert not server.function.configured


# ---- the bulk endpoints
def test_a_message_goes_out_and_the_answer_comes_back(attached: Kernel) -> None:
    message = channel_0_read_message()
    attached.submit(DIR_OUT, 1, len(message), data=message)
    assert attached.answer(DIR_OUT)[1:] == (0, b"")
    attached.submit(DIR_IN, 1, 512)
    _, status, answer = attached.answer()
    assert status == 0
    assert answer[:2] == bytes([0, 0x80])  # channel 0, RqResp 1, Status 0x00
    assert answer[-2:] == b"\x00\x01"  # OBMF_VER = 1.0, see simulator/registers.py


def test_a_read_with_nothing_to_send_is_held_until_there_is_a_message(attached: Kernel) -> None:
    read = attached.submit(DIR_IN, 1, 512)
    attached.connection.settimeout(0.1)
    with pytest.raises(TimeoutError):  # nothing is answered while there is no message
        attached.answer()
    attached.connection.settimeout(TIMEOUT_S)
    message = channel_0_read_message()
    attached.submit(DIR_OUT, 1, len(message), data=message)
    answers = [attached.answer(DIR_OUT if n == 0 else DIR_IN) for n in range(2)]
    assert {seqnum for seqnum, *_ in answers} >= {read}


def test_unlink_cancels_a_held_read(attached: Kernel) -> None:
    read = attached.submit(DIR_IN, 1, 512)
    unlink = attached.unlink(read)
    command, seqnum, *_ = BASIC.unpack(attached.read(BASIC.size))
    (status,) = UNLINK_RETURN.unpack(attached.read(UNLINK_RETURN.size))
    assert (command, seqnum, status) == (RET_UNLINK, unlink, -usbip.ECONNRESET)


def test_unlink_of_a_finished_transfer_says_so(attached: Kernel) -> None:
    attached.submit(DIR_OUT, 1, 0)
    seqnum, *_ = attached.answer(DIR_OUT)
    attached.unlink(seqnum)
    attached.read(BASIC.size)
    (status,) = UNLINK_RETURN.unpack(attached.read(UNLINK_RETURN.size))
    assert status == 0


def test_a_read_smaller_than_the_message_fails_with_overflow(attached: Kernel) -> None:
    message = channel_0_read_message()
    attached.submit(DIR_OUT, 1, len(message), data=message)
    attached.answer(DIR_OUT)
    attached.submit(DIR_IN, 1, 4)  # the answer is longer than the buffer
    assert attached.answer()[1] == -usbip.EOVERFLOW


def test_a_transfer_to_an_unknown_endpoint_stalls(attached: Kernel) -> None:
    attached.submit(DIR_OUT, 3, 4, data=bytes(4))
    assert attached.answer(DIR_OUT)[1] == -usbip.EPIPE


def test_a_notification_of_the_device_reaches_a_held_read(
    attached: Kernel, server: UsbipServer
) -> None:
    read = attached.submit(DIR_IN, 1, 512)
    gpio = server.function.device.channels[1]  # HUB_GPIO; its message goes to the host
    with server.lock:
        server.function.device.post(interrupt_notify(gpio.number))
    seqnum, status, data = attached.answer()
    assert (seqnum, status) == (read, 0)
    assert data[:2] == bytes([gpio.number, 0x00])  # a Device request: RqResp 0


def test_a_notification_of_the_device_reaches_a_held_read_of_interrupt_in(
    interrupt_server: UsbipServer,
) -> None:
    kernel = Kernel(interrupt_server)
    assert kernel.import_device() == 0
    assert kernel.control_out(SET_CONFIGURATION_1) == 0
    read = kernel.submit(DIR_IN, INTERRUPT_ENDPOINT, 64)
    gpio = interrupt_server.function.device.channels[1]
    with interrupt_server.lock:
        interrupt_server.function.device.post(interrupt_notify(gpio.number))

    seqnum, status, data = kernel.answer()

    assert (seqnum, status) == (read, 0)
    assert data[:2] == bytes([gpio.number, 0x00])
    kernel.close()


def test_an_interrupt_out_transfer_longer_than_the_endpoint_holds_is_stalled(
    interrupt_server: UsbipServer,
) -> None:
    kernel = Kernel(interrupt_server)
    assert kernel.import_device() == 0
    assert kernel.control_out(SET_CONFIGURATION_1) == 0
    kernel.submit(DIR_OUT, INTERRUPT_ENDPOINT, 65, data=bytes(65))

    assert kernel.answer(DIR_OUT)[1] == -usbip.EPIPE
    kernel.close()


def interrupt_notify(channel: int) -> Message:
    """A GPIO Interrupt Notify (command 4) for pin 1, as the Device sends it by itself."""
    return Message(channel, 0, False, bytes([4]) + struct.pack("<H", 1))


# ---- faults, injected through the control channel (simulator/control.py)
@pytest.fixture
def control(server: UsbipServer) -> Iterator[SocketLine]:
    """The control channel of the standalone simulator, on a TCP port of its own."""
    commands = FaultCommands(lambda: server.function, server.lock)
    control_server = ControlServer(commands, ("127.0.0.1", 0))
    control_server.start()
    yield SocketLine("127.0.0.1", control_server.port)
    control_server.stop()


def send_message(attached: Kernel, message: bytes) -> int:
    attached.submit(DIR_OUT, 1, len(message), data=message)
    return attached.answer(DIR_OUT)[1]


def test_without_a_command_the_device_answers_as_the_specification_says(
    attached: Kernel, control: SocketLine
) -> None:
    assert control("status") == "ok armed: nothing"
    assert send_message(attached, channel_0_read_message()) == 0
    attached.submit(DIR_IN, 1, 512)
    _, status, answer = attached.answer()
    assert status == 0
    assert answer[-2:] == b"\x00\x01"


def test_a_stall_armed_on_the_control_channel_reaches_the_host(
    attached: Kernel, control: SocketLine
) -> None:
    assert control("stall-bulk-in").startswith("ok")
    attached.submit(DIR_IN, 1, 512)
    assert attached.answer()[1] == -usbip.EPIPE


def test_a_wrong_size_armed_on_the_control_channel_is_on_the_wire(
    attached: Kernel, control: SocketLine
) -> None:
    assert control("wrong-size 5").startswith("ok")
    send_message(attached, channel_0_read_message())
    attached.submit(DIR_IN, 1, 512)
    _, _, answer = attached.answer()
    (size,) = struct.unpack_from("<H", answer, 2)
    assert size == len(answer) - 4 + 5


def test_a_request_sent_on_the_control_channel_reaches_a_held_read(
    attached: Kernel, control: SocketLine
) -> None:
    read = attached.submit(DIR_IN, 1, 512)
    assert control("send-request 00 00 02 00 01 02").startswith("ok")
    seqnum, status, data = attached.answer()
    assert (seqnum, status, data) == (read, 0, bytes([0, 0, 2, 0, 1, 2]))


def test_a_failed_configuration_write_is_a_protocol_error_for_the_host(
    attached: Kernel, control: SocketLine
) -> None:
    assert control("fail-config-write gpio 1").startswith("ok")
    slot = reg.channel_slot(0)
    write = (
        bytes([reg.SHORT_WRITE, 0])
        + struct.pack("<I", slot + reg.ERRATA1_HEADER.configuration_data)
        + b"\x01"
    )
    message = bytes([0, 0]) + struct.pack("<H", len(write)) + write
    assert send_message(attached, message) == -usbip.EPROTO


def test_a_disconnect_closes_the_connection_and_the_host_can_attach_again(
    attached: Kernel, server: UsbipServer, control: SocketLine
) -> None:
    assert control("disconnect").startswith("ok")
    attached.submit(DIR_OUT, 1, 0)
    with pytest.raises((AssertionError, ConnectionError)):
        attached.answer(DIR_OUT)
    for _ in range(100):  # the server notices the end of the session on its own thread
        again = Kernel(server)
        if again.import_device() == 0:
            assert again.control_out(SET_CONFIGURATION_1) == 0
            assert send_message(again, channel_0_read_message()) == 0
            again.close()
            return
        again.close()
        time.sleep(0.01)
    pytest.fail("the device could not be attached again after the disconnect")
