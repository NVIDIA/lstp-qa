# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The USB side: descriptors, and the Bulk OUT / Bulk IN endpoints of the OBMF-ICP interface.

Follows the USB Device Class Specification for OBMF-ICP 1.0.0:

* Bulk OUT: packets add up until a short packet (or a zero-length packet) ends the message.
* Bulk IN: a message goes out as full packets plus one short packet, with a zero-length packet
  when the message is an exact multiple of wMaxPacketSize.
* A message whose Size field disagrees with its length is dropped without an answer (§8.1).
* More than wMaxWrTransferSize on Bulk OUT halts the endpoint until CLEAR_FEATURE(ENDPOINT_HALT).
* Interrupt IN / OUT exist only when the device config gives them a size (``usb.interrupt_in`` /
  ``usb.interrupt_out``).  A message is one transfer; Interrupt IN carries the GPIO notifications,
  and the host answers an acknowledged one on Interrupt OUT.
"""

from __future__ import annotations

import struct
import time
from collections import deque

from utils.usb.errors import UsbError, UsbStall

from . import trace
from .config import UsbSettings
from .device import Device
from .control import FaultState
from .messages import Message, MessageError

# descriptor types
DEVICE, CONFIGURATION, STRING, INTERFACE, ENDPOINT, CS_INTERFACE = 1, 2, 3, 4, 5, 0x24
LANGID_EN_US = 0x0409

# the OBMF-ICP interface: class 0xEF (miscellaneous), subclass 0x09, protocol 0x01
BULK_OUT_ENDPOINT = 0x01
BULK_IN_ENDPOINT = 0x81
INTERRUPT_OUT_ENDPOINT = 0x02
INTERRUPT_IN_ENDPOINT = 0x82
INTERRUPT_INTERVAL = 4  # bInterval: valid at full speed (1..255) and high speed (1..16)


def device_descriptor(usb: UsbSettings) -> bytes:
    return struct.pack(
        "<BBHBBBBHHHBBBB",
        18, DEVICE, 0x0200, 0, 0, 0, 64, usb.vendor_id, usb.product_id, 0x0100,
        1, 2, 3,  # string indexes: manufacturer, product, serial number
        1,  # one configuration
    )  # fmt: skip


def configuration_descriptor(usb: UsbSettings, packet_size: int) -> bytes:
    interrupt_sizes = {  # the interrupt endpoints this device has, by address
        INTERRUPT_OUT_ENDPOINT: usb.interrupt_out,
        INTERRUPT_IN_ENDPOINT: usb.interrupt_in,
    }
    interrupt_sizes = {address: size for address, size in interrupt_sizes.items() if size}
    interface = struct.pack(
        "<BBBBBBBBB", 9, INTERFACE, 0, 0, 2 + len(interrupt_sizes), 0xEF, 0x09, 0x01, 4
    )
    functional = struct.pack(  # OCP_OBMF_FUNCTIONAL, OBMF-ICP 1.0
        "<BBBBHHHHH", 14, CS_INTERFACE, 0x01, 0,
        usb.max_transfer_size, usb.max_transfer_size, usb.interrupt_out, usb.interrupt_in, 0x0100,
    )  # fmt: skip
    endpoints = b"".join(
        struct.pack("<BBBBHB", 7, ENDPOINT, address, 0x02, packet_size, 0)  # bulk
        for address in (BULK_OUT_ENDPOINT, BULK_IN_ENDPOINT)
    )
    endpoints += b"".join(
        struct.pack("<BBBBHB", 7, ENDPOINT, address, 0x03, size, INTERRUPT_INTERVAL)  # interrupt
        for address, size in interrupt_sizes.items()
    )
    body = interface + functional + endpoints
    header = struct.pack("<BBHBBBBB", 9, CONFIGURATION, 9 + len(body), 1, 1, 0, 0x80, 50)
    return header + body


def string_descriptor(usb: UsbSettings, index: int, lang_id: int) -> bytes | None:
    if index == 0:
        return struct.pack("<BBH", 4, STRING, LANGID_EN_US)
    if lang_id != LANGID_EN_US or not 1 <= index <= len(usb.strings):
        return None
    text = usb.strings[index - 1].encode("utf-16-le")
    return struct.pack("<BB", 2 + len(text), STRING) + text


class UsbFunction:
    """One USB connection to the Device.  ``packet_size`` is 512 (high speed) or 64 (full)."""

    def __init__(self, device: Device, usb: UsbSettings, packet_size: int) -> None:
        self.device = device
        self.usb = usb
        self.packet_size = packet_size
        self.faults = FaultState()  # armed only by control.py; kept when the USB state is dropped
        self._drop_usb_state()
        device.send_to_host = self._send_to_host

    def _drop_usb_state(self) -> None:
        self.configured = False
        self.halted: set[int] = set()
        self._halts_again = 0  # clears of the Bulk IN halt that are followed by another halt
        self._received = bytearray()  # packets of the message being received
        self._messages_to_host: deque[bytes] = deque()
        self._interrupt_messages: deque[bytes] = deque()  # GPIO notifications, for Interrupt IN
        self._packets_to_host: deque[bytes] = deque()
        self._withheld: dict[int, bytes] = {}  # one held response per channel, in request order
        self._delayed: list[tuple[float, bytes]] = []  # (time to send, response) by delay-channel
        self._answering = False  # a request of the host is being answered
        self._held: list[
            tuple[deque[bytes], bytes]
        ] = []  # requests of the Device made while answering

    def _send_to_host(self, message: Message) -> bool:
        """A request of the Device's own.  Nothing goes out while unconfigured."""
        if not self.configured:
            trace.event("a request of the Device is dropped: the function is not configured")
            return False
        # A request that the answer itself causes (a wire carried a Set Values to an input that
        # raises an interrupt) goes out after the answer, so that the host's next read is the
        # answer to what it sent.
        queue = self._queue_for(message)
        if self._answering:
            self._held.append((queue, message.pack()))
        else:
            queue.append(message.pack())
        return True

    def _queue_for(self, message: Message) -> deque[bytes]:
        """Interrupt IN carries the notifications when the Device has it; Bulk IN the rest."""
        channel = self.device.channels.get(message.channel)
        if self.usb.interrupt_in and channel and channel.is_notification(message.payload):
            return self._interrupt_messages
        return self._messages_to_host

    def send_raw(self, data: bytes) -> bool:
        """Queue bytes for Bulk IN exactly as given.  Used by the control channel (a fault)."""
        if not self.configured:
            return False
        self._messages_to_host.append(data)
        return True

    def halt_bulk_in(self, again: int = 0) -> None:
        """Halt Bulk IN until the Host clears it; the first ``again`` clears are followed by
        another halt, as a fault that the clear does not cure.  Used by the control channel."""
        if again < 0:
            raise ValueError("the number of clears that do not help cannot be negative")
        self.halted.add(BULK_IN_ENDPOINT)
        self._halts_again = again

    # ---- control pipe
    def get_descriptor(self, descriptor_type: int, index: int, lang_id: int, length: int) -> bytes:
        self.faults.check_connected()
        descriptor = None
        if descriptor_type == DEVICE and index == 0:
            descriptor = device_descriptor(self.usb)
        elif descriptor_type == CONFIGURATION and index == 0:
            descriptor = configuration_descriptor(self.usb, self.packet_size)
        elif descriptor_type == STRING:
            descriptor = string_descriptor(self.usb, index, lang_id)
        if descriptor is None:
            raise UsbStall(f"no descriptor of type {descriptor_type:#x}, index {index}")
        return descriptor[:length]

    def set_configuration(self, value: int) -> None:
        self.faults.check_connected()
        if value not in (0, 1):
            raise UsbStall(f"there is no configuration {value}")
        self._drop_usb_state()
        # The queues are gone, so no answer can arrive for what the Device had asked the Host.
        self.device.forget_pending_requests()
        self.configured = value == 1
        trace.event("USB SET_CONFIGURATION %d: function %s", value,
                    "configured" if self.configured else "unconfigured")  # fmt: skip

    def clear_halt(self, endpoint: int) -> None:
        """CLEAR_FEATURE(ENDPOINT_HALT) also flushes what the endpoint holds (class spec §8.2)."""
        self.faults.check_connected()
        if endpoint not in self.endpoints():
            raise UsbStall(f"there is no endpoint {endpoint:#x}")
        trace.event("USB CLEAR_FEATURE(ENDPOINT_HALT) endpoint %#04x: halt cleared, queues flushed",
                    endpoint)  # fmt: skip
        self.halted.discard(endpoint)
        if endpoint == BULK_IN_ENDPOINT and self._halts_again:
            self._halts_again -= 1
            self.halted.add(endpoint)
            trace.event("fault: Bulk IN halts again (%d more clear(s) will not help)",
                        self._halts_again)  # fmt: skip
        if endpoint == BULK_OUT_ENDPOINT:
            self._received.clear()
        elif endpoint == INTERRUPT_IN_ENDPOINT:
            self._interrupt_messages.clear()
            self.device.forget_pending_requests(self._channels_delivering_on(endpoint))
        elif endpoint == BULK_IN_ENDPOINT:
            self._messages_to_host.clear()
            self._packets_to_host.clear()
            # A response that a fault kept back or delayed would otherwise arrive after the
            # Host has asked again.
            self._withheld.clear()
            self._delayed.clear()
            self.device.forget_pending_requests(self._channels_delivering_on(endpoint))

    def _channels_delivering_on(self, endpoint: int) -> set[int]:
        """The channels whose requests of their own go out on this IN endpoint (``_queue_for``):
        the ones that send notifications use Interrupt IN when the Device has it."""
        notifications_use_interrupt_in = bool(self.usb.interrupt_in)
        return {
            number
            for number, channel in self.device.channels.items()
            if (channel.sends_notifications and notifications_use_interrupt_in)
            == (endpoint == INTERRUPT_IN_ENDPOINT)
        }

    def bus_reset(self) -> None:
        """The function is unconfigured again and the Device resets."""
        trace.event("USB bus reset: the function is unconfigured and the Device resets")
        self._drop_usb_state()
        self.device.reset()

    # ---- Bulk OUT: host to Device
    def bulk_out(self, data: bytes, *, zero_packet: bool = False) -> None:
        """One Bulk OUT transfer.  Empty ``data`` is a zero-length packet.

        ``zero_packet`` is the URB_ZERO_PACKET flag: the host controller ends the transfer with a
        zero-length packet when it is an exact multiple of the packet size, which is how a
        message of that size ends.  A short transfer already ends the message, and an explicit
        zero-length transfer is the packet itself, so neither gets a second one.
        """
        self.faults.check_connected()
        self._check_usable(BULK_OUT_ENDPOINT)
        size = self.packet_size
        for start in range(0, max(len(data), 1), size):
            self._receive_packet(data[start : start + size])
        if zero_packet and data and len(data) % size == 0:
            self._receive_packet(b"")

    def _receive_packet(self, packet: bytes) -> None:
        """One Bulk OUT packet: it adds to the message, and a short packet ends it."""
        if len(self._received) + len(packet) > self.usb.max_transfer_size:
            self._received.clear()
            self.halted.add(BULK_OUT_ENDPOINT)
            trace.event(
                "Bulk OUT: message longer than wMaxWrTransferSize (%d bytes): "
                "endpoint halted, message discarded", self.usb.max_transfer_size,
            )  # fmt: skip
            raise UsbStall("the message is longer than wMaxWrTransferSize")
        self._received += packet
        if len(packet) < self.packet_size:  # a short packet ends the message
            message, self._received = bytes(self._received), bytearray()
            self._handle_message(message)

    def _handle_message(self, raw: bytes) -> None:
        try:
            request = Message.unpack(raw)
        except MessageError as error:
            trace.event("message dropped without an answer: %s [%s]", error, trace.hex_bytes(raw))
            return
        # Core Table 1, item 15: a second request cannot overtake the held reply.
        # An acknowledgement of a Device notification goes in the opposite direction.
        if not request.is_response and request.channel in self._withheld:
            trace.event("channel %d still owes a response; request ignored", request.channel)
            return
        self.faults.check_request(request)
        self._answering = True
        try:
            reply = self.device.handle(request)
        finally:
            self._answering = False
        if reply is not None:
            self._queue_response(reply.channel, self.faults.shape_response(reply.pack()))
        for queue, held in self._held:
            queue.append(held)
        self._held.clear()

    def _queue_response(self, channel: int, raw: bytes) -> None:
        """Queue a response for Bulk IN, unless a fault keeps it back or makes it wait."""
        if channel in self.faults.hold_next:
            self.faults.hold_next.discard(channel)
            self._withheld[channel] = raw
            trace.event("fault: the response of channel %d is kept back", channel)
        elif seconds := self.faults.delays.get(channel):
            self._delayed.append((time.monotonic() + seconds, raw))
            trace.event("fault: the response of channel %d waits %.3f s", channel, seconds)
        else:
            self._messages_to_host.append(raw)

    def release_withheld(self) -> int:
        """Queue the responses that ``hold-response`` kept back; returns how many."""
        released = len(self._withheld)
        self._messages_to_host.extend(self._withheld.values())
        self._withheld.clear()
        return released

    def _queue_delayed_responses_that_are_due(self) -> None:
        now = time.monotonic()
        due = [raw for when, raw in self._delayed if when <= now]
        self._delayed = [(when, raw) for when, raw in self._delayed if when > now]
        self._messages_to_host.extend(due)

    # ---- Bulk IN: Device to host
    def bulk_in(self, length: int) -> bytes | None:
        """One Bulk IN transfer of up to ``length`` bytes.  ``None``: nothing to send (NAK)."""
        self._check_usable(BULK_IN_ENDPOINT)
        self._queue_delayed_responses_that_are_due()
        if not self._packets_to_host:
            if not self._messages_to_host:
                return None
            self._packets_to_host.extend(self._packets_of(self._messages_to_host.popleft()))
        data = bytearray()
        while self._packets_to_host:
            packet = self._packets_to_host[0]
            if len(data) + len(packet) > length:
                self._packets_to_host.clear()
                raise UsbError(f"the Device sent {len(data) + len(packet)} bytes into {length}")
            data += self._packets_to_host.popleft()
            if len(packet) < self.packet_size or len(data) >= length:
                break
        return bytes(data)

    # ---- Interrupt IN / OUT: one message is one transfer
    def interrupt_in(self, length: int) -> bytes | None:
        """One Interrupt IN transfer of up to ``length`` bytes.  ``None``: nothing to send (NAK)."""
        self._check_usable(INTERRUPT_IN_ENDPOINT)
        if not self._interrupt_messages:
            return None
        message = self._interrupt_messages.popleft()
        if len(message) > length:
            raise UsbError(f"the Device sent {len(message)} bytes into {length}")
        return message

    def interrupt_out(self, data: bytes) -> None:
        """One Interrupt OUT transfer: a response to a notification that needs one."""
        self.faults.check_connected()
        self._check_usable(INTERRUPT_OUT_ENDPOINT)
        if len(data) > self.usb.interrupt_out:
            trace.event("Interrupt OUT: transfer longer than wMaxWrInterruptSize (%d): dropped",
                        self.usb.interrupt_out)  # fmt: skip
            raise UsbStall("the message is longer than wMaxWrInterruptSize")
        self._handle_message(data)

    def endpoints(self) -> tuple[int, ...]:
        """The addresses of the data endpoints this function has (not the control pipe)."""
        interrupt = {INTERRUPT_OUT_ENDPOINT: self.usb.interrupt_out,
                     INTERRUPT_IN_ENDPOINT: self.usb.interrupt_in}  # fmt: skip
        return (BULK_OUT_ENDPOINT, BULK_IN_ENDPOINT, *(a for a, size in interrupt.items() if size))

    def _packets_of(self, message: bytes) -> list[bytes]:
        size = self.packet_size
        packets = [message[start : start + size] for start in range(0, len(message), size)]
        if len(message) % size == 0:
            packets.append(b"")  # zero-length packet: the message ended on a packet boundary
        return packets

    def _check_usable(self, endpoint: int) -> None:
        self.faults.check_connected()
        if endpoint not in self.endpoints():  # a STALL, not a NAK: the read would never end
            trace.event("endpoint %#04x stalls: the function has no such endpoint", endpoint)
            raise UsbStall(f"there is no endpoint {endpoint:#x}")
        if not self.configured or endpoint in self.halted:
            trace.event("endpoint %#04x stalls: %s", endpoint,
                        "halted" if endpoint in self.halted else "not configured")  # fmt: skip
            raise UsbStall(f"endpoint {endpoint:#x} is not usable")
