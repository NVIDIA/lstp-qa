# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""How the USB/IP server treats what the kernel's ``vhci_hcd`` sends, and what it does when the
host misbehaves or goes away.  The handshake, the control pipe and the plain bulk transfers are in
``test_usbip.py``; this file is the transfer flags, the endpoints the Device does not have, the
disconnect fault, and the session ending (a write that fails or never finishes, ``stop``).
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator

import pytest
from simulator import registers as reg
from simulator import serve, usbip
from simulator.config import DEFAULT_CONFIG
from simulator.control import FaultCommands
from simulator.usbip import (
    BASIC,
    CMD_SUBMIT,
    DIR_IN,
    DIR_OUT,
    SUBMIT,
    URB_SHORT_NOT_OK,
    URB_ZERO_PACKET,
    UsbipServer,
)
from unit.test_usbip import (
    SET_CONFIGURATION_1,
    TIMEOUT_S,
    Kernel,
    channel_0_read_message,
    send_message,
)
from unit.test_usbip import serve as serve_device_file

BULK_PACKET_SIZE = 512  # ``serve_device_file`` runs the function at high speed
OBMF_VER_ANSWER_SIZE = 4 + 2 + 2  # message header, MMIO header, the two bytes of OBMF_VER
NOTHING_ARRIVES_S = 0.2  # long enough to see that no answer is coming
GET_STATUS_OF_ENDPOINT = "<BBHHH"  # request type 0x82, request 0, value 0, endpoint, length 2


class FlagKernel(Kernel):
    """The kernel again, which can also set the transfer flags (URB_SHORT_NOT_OK and so on)."""

    def submit(
        self, direction, endpoint, length, setup=bytes(8), data=b"", *, flags: int = 0
    ) -> int:
        self.sequence += 1
        header = BASIC.pack(CMD_SUBMIT, self.sequence, 0x10002, direction, endpoint)
        body = SUBMIT.pack(flags, length, 0, usbip.NOT_ISOCHRONOUS, 0, setup)
        self.connection.sendall(header + body + data)
        return self.sequence

    def expect_no_answer(self) -> None:
        self.connection.settimeout(NOTHING_ARRIVES_S)
        try:
            with pytest.raises(TimeoutError):
                self.answer()
        finally:
            self.connection.settimeout(TIMEOUT_S)


def attach(server: UsbipServer) -> FlagKernel:
    """Import and configure, waiting for the server to notice that an earlier host has gone."""
    for _ in range(200):
        kernel = FlagKernel(server)
        if kernel.import_device() == 0:
            assert kernel.control_out(SET_CONFIGURATION_1) == 0
            return kernel
        kernel.close()
        time.sleep(0.01)
    pytest.fail("the device could not be attached")


def assert_cannot_attach(server: UsbipServer) -> None:
    kernel = FlagKernel(server)
    try:
        assert kernel.import_device() != 0
    finally:
        kernel.close()


@pytest.fixture
def server() -> Iterator[UsbipServer]:
    yield from serve_device_file(DEFAULT_CONFIG)  # the default hub: Bulk endpoints only


@pytest.fixture
def interrupt_server() -> Iterator[UsbipServer]:
    yield from serve_device_file(DEFAULT_CONFIG.with_name("simulator_interrupt_in_out.yaml"))


@pytest.fixture
def commands(server: UsbipServer) -> FaultCommands:
    return FaultCommands(lambda: server.function, server.lock)


@pytest.fixture
def host(server: UsbipServer) -> Iterator[FlagKernel]:
    """A host that has attached and configured the function."""
    kernel = attach(server)
    yield kernel
    kernel.close()


def an_obmf_ver_read_is_answered(host: FlagKernel) -> None:
    assert send_message(host, channel_0_read_message()) == 0


# ------------------------------------------------------------------------ URB_SHORT_NOT_OK
def test_a_read_that_gets_less_than_its_buffer_fails_when_short_is_not_ok(host: FlagKernel) -> None:
    an_obmf_ver_read_is_answered(host)

    host.submit(DIR_IN, 1, 512, flags=URB_SHORT_NOT_OK)

    _, status, data = host.answer()
    assert status == -usbip.EREMOTEIO
    assert len(data) == OBMF_VER_ANSWER_SIZE  # what arrived is still handed over


def test_the_same_short_read_is_fine_without_the_flag(host: FlagKernel) -> None:
    an_obmf_ver_read_is_answered(host)

    host.submit(DIR_IN, 1, 512)

    assert host.answer()[1] == 0


def test_a_read_that_fills_its_buffer_exactly_is_not_short(host: FlagKernel) -> None:
    an_obmf_ver_read_is_answered(host)

    host.submit(DIR_IN, 1, OBMF_VER_ANSWER_SIZE, flags=URB_SHORT_NOT_OK)

    _, status, data = host.answer()
    assert (status, len(data)) == (0, OBMF_VER_ANSWER_SIZE)


def test_a_held_read_is_checked_against_its_buffer_when_it_finishes(host: FlagKernel) -> None:
    read = host.submit(DIR_IN, 1, 512, flags=URB_SHORT_NOT_OK)  # nothing to read yet: held
    message = channel_0_read_message()
    host.submit(DIR_OUT, 1, len(message), data=message)
    assert host.answer(DIR_OUT)[1] == 0

    seqnum, status, _ = host.answer()

    assert (seqnum, status) == (read, -usbip.EREMOTEIO)


# ------------------------------------------------------------------------ URB_ZERO_PACKET
def message_of_size(size: int) -> bytes:
    """A Channel 0 Short Read of OBMF_VER, padded with zero bytes to ``size`` in all."""
    payload = bytes([reg.SHORT_READ, 0]) + struct.pack("<IH", reg.OBMF_VER, 2)
    payload = payload.ljust(size - 4, b"\0")
    return bytes([0, 0]) + struct.pack("<H", len(payload)) + payload


def test_a_message_of_whole_packets_ends_with_the_zero_packet_the_flag_supplies(
    host: FlagKernel,
) -> None:
    message = message_of_size(BULK_PACKET_SIZE)

    host.submit(DIR_OUT, 1, len(message), data=message, flags=URB_ZERO_PACKET)
    assert host.answer(DIR_OUT)[1] == 0
    host.submit(DIR_IN, 1, 512)

    _, status, answer = host.answer()  # the message ended, so the Device answered it
    assert (status, len(answer) > 0) == (0, True)


def test_a_message_of_whole_packets_without_the_flag_has_not_ended(host: FlagKernel) -> None:
    message = message_of_size(BULK_PACKET_SIZE)

    host.submit(DIR_OUT, 1, len(message), data=message)
    assert host.answer(DIR_OUT)[1] == 0
    host.submit(DIR_IN, 1, 512)

    host.expect_no_answer()  # the Device is still waiting for the packet that ends the message


def test_a_short_message_with_the_flag_gets_no_second_ending(host: FlagKernel) -> None:
    message = channel_0_read_message()

    host.submit(DIR_OUT, 1, len(message), data=message, flags=URB_ZERO_PACKET)
    assert host.answer(DIR_OUT)[1] == 0
    host.submit(DIR_IN, 1, 512)
    assert host.answer()[1] == 0

    host.submit(DIR_IN, 1, 512)
    host.expect_no_answer()  # one answer to one message, not two


# ------------------------------------------------------------- endpoints the Device does not have
def get_status_of_endpoint(host: FlagKernel, endpoint: int) -> tuple[int, bytes]:
    return host.control_in(struct.pack(GET_STATUS_OF_ENDPOINT, 0x82, 0, 0, endpoint, 2), 2)


def test_an_interrupt_read_on_a_hub_without_interrupt_endpoints_stalls_at_once(
    host: FlagKernel,
) -> None:
    host.submit(DIR_IN, usbip.INTERRUPT_ENDPOINT, 64)  # a stall, not a read that waits forever

    assert host.answer()[1] == -usbip.EPIPE


def test_an_interrupt_write_on_a_hub_without_interrupt_endpoints_stalls(host: FlagKernel) -> None:
    host.submit(DIR_OUT, usbip.INTERRUPT_ENDPOINT, 4, data=bytes(4))

    assert host.answer(DIR_OUT)[1] == -usbip.EPIPE


@pytest.mark.parametrize("endpoint", [0x02, 0x82, 0x05])
def test_get_status_of_an_endpoint_the_hub_does_not_have_stalls(
    host: FlagKernel, endpoint: int
) -> None:
    status, _ = get_status_of_endpoint(host, endpoint)

    assert status == -usbip.EPIPE


@pytest.mark.parametrize("endpoint", [0x00, 0x80, 0x01, 0x81])
def test_get_status_of_the_control_pipe_and_the_bulk_endpoints_answers(
    host: FlagKernel, endpoint: int
) -> None:
    assert get_status_of_endpoint(host, endpoint) == (0, b"\x00\x00")


def test_get_status_of_an_interrupt_endpoint_answers_when_the_hub_has_it(
    interrupt_server: UsbipServer,
) -> None:
    kernel = attach(interrupt_server)

    assert get_status_of_endpoint(kernel, 0x82) == (0, b"\x00\x00")
    kernel.close()


# ----------------------------------------------------------------------- the disconnect fault
def test_an_armed_disconnect_is_met_by_a_control_transfer(
    host: FlagKernel, commands: FaultCommands
) -> None:
    assert commands.execute("disconnect").startswith("ok")

    host.submit(DIR_IN, 0, 18, setup=struct.pack("<BBHHH", 0x80, 6, 0x0100, 0, 18))

    with pytest.raises((AssertionError, ConnectionError)):  # the connection closes, no answer
        host.answer()


def test_a_disconnect_that_stays_keeps_every_host_out_until_connect(
    server: UsbipServer, host: FlagKernel, commands: FaultCommands
) -> None:
    commands.execute("disconnect stay")
    host.submit(DIR_IN, 0, 18, setup=struct.pack("<BBHHH", 0x80, 6, 0x0100, 0, 18))
    with pytest.raises((AssertionError, ConnectionError)):
        host.answer()
    host.close()

    for _ in range(100):  # the session ends on its own thread; the refusal comes from then on
        refused = FlagKernel(server)
        try:
            if refused.import_device() != 0:
                break
        finally:
            refused.close()
        time.sleep(0.01)
    else:
        pytest.fail("the Device was importable while it was off the bus")
    assert commands.execute("connect").startswith("ok")

    attach(server).close()


# ---------------------------------------------------------------------- the session ending
class WriteFails:
    """The session's socket when the host is unreachable: sending fails, the rest is real."""

    def __init__(self, real: socket.socket) -> None:
        self._real = real

    def send(self, *arguments: object) -> int:
        raise BrokenPipeError("the host is gone")

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


class NeverWritable:
    """A selector that says the socket never takes data: a host that does not read."""

    def select(self, timeout: float | None = None) -> list:
        time.sleep(timeout or 0)
        return []

    def close(self) -> None:
        pass


def wait_until(condition: Callable[[], bool], what: str) -> None:
    for _ in range(300):
        if condition():
            return
        time.sleep(0.01)
    pytest.fail(f"gave up waiting for {what}")


def test_a_failing_write_ends_the_session_and_frees_the_device(
    server: UsbipServer, host: FlagKernel, commands: FaultCommands
) -> None:
    session = server._session
    assert session is not None
    session._socket = WriteFails(session._socket)
    host.submit(DIR_IN, 1, 512)  # held: the reader thread now waits for the next command

    # The answer to the held read is written by the other thread, and cannot be sent.
    assert commands.execute("send-request 00 00 02 00 01 02").startswith("ok")

    wait_until(lambda: server._session is None, "the session to end after the failed write")
    attach(server).close()  # the reader woke up and let go of the device


def test_a_host_that_does_not_read_is_given_up_on_without_blocking_the_device(
    server: UsbipServer, host: FlagKernel, commands: FaultCommands, monkeypatch: pytest.MonkeyPatch
) -> None:
    patience_s = 1.0
    monkeypatch.setattr(usbip, "SEND_TIMEOUT_S", patience_s)
    session = server._session
    assert session is not None
    session._writable = NeverWritable()
    host.submit(DIR_IN, 1, 512)  # held
    commands.execute("send-request 00 00 02 00 01 02")  # the poller's write now waits

    started = time.monotonic()
    reply = commands.execute("status")  # needs the Device's lock, which the write must not hold
    waited_s = time.monotonic() - started

    assert reply.startswith("ok")
    assert waited_s < patience_s / 2
    wait_until(lambda: server._session is None, "the stuck write to time out")
    attach(server).close()


def test_stopping_the_server_ends_the_session_of_an_attached_host(
    server: UsbipServer, host: FlagKernel
) -> None:
    host.submit(DIR_IN, 1, 512)  # held, so a thread is blocked waiting for the host's next command

    stopper = threading.Thread(target=server.stop)
    stopper.start()
    stopper.join(timeout=usbip.STOP_TIMEOUT_S + 1)

    assert not stopper.is_alive(), "stop did not return"
    assert server._session is None
    host.connection.settimeout(TIMEOUT_S)
    assert host.connection.recv(1) == b""  # the host sees the connection close


def test_a_stopped_server_takes_no_new_host(server: UsbipServer) -> None:
    server.stop()

    with pytest.raises(OSError):  # the listening socket is closed
        socket.create_connection(("127.0.0.1", server.port), timeout=TIMEOUT_S)


def test_a_host_arriving_while_another_is_attached_is_refused(
    server: UsbipServer, host: FlagKernel
) -> None:
    assert_cannot_attach(server)


# ------------------------------------------------------------------------- bus id and commands
@pytest.mark.parametrize("busid", ["", "x" * 32, "é" * 16])  # the last is 32 bytes in UTF-8
def test_a_bus_id_that_usbip_attach_cannot_ask_for_is_refused(busid: str) -> None:
    with pytest.raises(ValueError, match="bus id"):
        usbip.check_busid(busid)


@pytest.mark.parametrize("busid", ["1-1", "x" * 31, "é" * 15])
def test_a_bus_id_that_fits_is_accepted(busid: str) -> None:
    assert usbip.check_busid(busid) == busid


def test_the_server_refuses_a_bus_id_that_cannot_be_imported(server: UsbipServer) -> None:
    with pytest.raises(ValueError, match="bus id"):
        UsbipServer(server.function, ("127.0.0.1", 0), busid="x" * 40)


def test_the_command_line_refuses_a_bus_id_that_cannot_be_imported(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        serve.parse_arguments(["--busid", "x" * 40])

    assert "bus id" in capsys.readouterr().err


def test_the_printed_attach_command_names_the_port_the_server_listens_on() -> None:
    modprobe, list_command, attach_command = serve.usbip_commands("192.0.2.7", 4000, "1-5")

    assert modprobe == "sudo modprobe vhci-hcd"
    assert list_command == "sudo usbip --tcp-port 4000 list -r 192.0.2.7"
    assert attach_command == "sudo usbip --tcp-port 4000 attach -r 192.0.2.7 -b 1-5"


@pytest.mark.parametrize("wildcard", ["0.0.0.0", "", "::"])
def test_a_wildcard_address_is_replaced_by_this_machines_name(wildcard: str) -> None:
    _, list_command, _ = serve.usbip_commands(wildcard, 3240, "1-1")

    assert list_command.endswith(f"-r {socket.gethostname()}")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_control_port_that_is_taken_does_not_leave_the_usbip_port_open(
    capsys: pytest.CaptureFixture[str],
) -> None:
    usbip_port = free_port()
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        control_port = taken.getsockname()[1]

        with pytest.raises(OSError):
            serve.main([
                "--host", "127.0.0.1", "--port", str(usbip_port),
                "--control", str(control_port), "--control-host", "127.0.0.1",
            ])  # fmt: skip

    with socket.socket() as probe:  # still listening would be "address in use"
        probe.bind(("127.0.0.1", usbip_port))


# ------------------------------------------------------------- the reset the kernel does not send
def test_selecting_the_configuration_again_is_a_port_reset(
    server: UsbipServer, host: FlagKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    resets = []
    real_reset = server.function.bus_reset
    monkeypatch.setattr(server.function, "bus_reset", lambda: (resets.append(1), real_reset()))

    assert host.control_out(SET_CONFIGURATION_1) == 0

    assert resets == [1]
    assert server.function.configured  # the Device is configured again after its reset


def test_the_first_configuration_after_attaching_is_not_a_reset(
    server: UsbipServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    resets = []
    real_reset = server.function.bus_reset
    monkeypatch.setattr(server.function, "bus_reset", lambda: (resets.append(1), real_reset()))
    kernel = FlagKernel(server)
    try:
        assert kernel.import_device() == 0
        resets.clear()  # attaching resets the Device once, like plugging the cable

        assert kernel.control_out(SET_CONFIGURATION_1) == 0

        assert resets == []
    finally:
        kernel.close()
