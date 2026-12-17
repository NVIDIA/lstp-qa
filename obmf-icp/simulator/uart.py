# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serial (UART) channel, OBMF-ICP 1.0.0 §5.5 (Tables 22, 23, 68, 78).

Request:   operation byte, character count (2 bytes), then the characters to transmit.
Response:  ACK (0) or NACK (1), then how many characters were accepted.
The UART always accepts everything, so the answer is ACK.

Receive direction: with ``peer: loopback`` TX is wired back to RX, so every character that reaches
the TX line (and a Generate Break) returns to the host as a Serial request of the Device's own
(Table 22).  A character that waits in the transmit buffer comes back when it is sent; one that
the TX override keeps off the line does not come back.
With ``peer: agent`` the test's UART peer calls ``receive`` and ``receive_break``.

What the device yaml switches on, each with the simplest model that a test can tell apart:

* ``rx_buffer``: characters that arrived and that the host has not yet answered fill the receive
  buffer.  What does not fit is dropped and one overrun event follows (Table 22 bit 2).
* ``tx_buffer`` with a flow control other than none: while the peer holds the transmitter,
  accepted characters wait in the transmit buffer.  A request that does not fit gets NACK with
  the number of characters that did.  Releasing the transmitter puts them on the TX line.
* ``carrier_detect``: the peer can drop the carrier, which sends one carrier-down event.
* ``line_override``: SERIAL_CONTROL decides the level of a line whose override is enabled, and
  the characters of that line stop: nothing reaches TX while TX is overridden, and nothing is
  received while RX is.

There is no time, so a hold cannot time out and a buffer never drains by itself.

Apply accepts only the line settings that the device yaml lists for the channel (``baud_rates``,
``data_bits``, ``stop_bits``, ``parity``, ``flow_control``, see ``utils.device_config``).
"""

from __future__ import annotations

import struct
from collections import deque

from utils.device_config import UartSettings

from . import registers as reg
from . import trace
from .channel import Channel, Rejection
from .messages import Message, Status

CONFIG = struct.Struct("<IBBB")  # speed in Hz, data bits, stop bits, parity | flow << 4
REQUEST = struct.Struct("<BH")  # operation, character count
OPERATION_GENERATE_BREAK = 1 << 0  # host to Device
OPERATION_BREAK_DETECTED = 1 << 1  # Device to host
OPERATION_OVERRUN = 1 << 2  # Device to host: "Transmit overrun" in Table 22
OPERATION_CARRIER_DOWN = 1 << 3  # Device to host
RESERVED_OPERATION_BITS = 0xF0
ACK, NACK = 0, 1

# CHANNEL_SPECIFIC_CONTROL (Table 68): the state of the RX and TX lines and their overrides
CONTROL_RX_STATE = 1 << 0
CONTROL_TX_STATE = 1 << 1
CONTROL_RX_OVERRIDE = 1 << 2
CONTROL_TX_OVERRIDE = 1 << 3


class SerialChannel(Channel):
    type_code = reg.TYPE_SERIAL
    CONTROL_VALUE_BITS = 0x0F
    CONTROL_RESET_VALUE = CONTROL_RX_STATE | CONTROL_TX_STATE  # an idle line is high

    def __init__(
        self, number: int, name: str, uses_gpio: tuple[int, ...], uart: UartSettings
    ) -> None:
        self.uart = uart
        self.breaks_sent = 0  # Generate Break requests the UART acted on
        self.transmitted = bytearray()  # what the UART put on its TX line; the UART peer reads it
        self.transmitter_held = False  # the peer holds TX with the flow control (``hold``)
        self._tx_waiting = bytearray()  # accepted, still in the transmit buffer
        self._unread = deque[int]()  # characters of each request the host has yet to answer
        super().__init__(number, name, CONFIG.pack(115200, 8, 1, 0x00), uses_gpio)

    def reset(self) -> None:
        super().reset()
        self.requests_dropped()
        self._tx_waiting.clear()

    def _reset_runtime(self) -> None:
        super()._reset_runtime()
        self._tx_waiting.clear()

    def requests_dropped(self) -> None:
        self._unread.clear()

    def request_sent(self, payload: bytes) -> None:
        self._unread.append(struct.unpack_from("<H", payload, 1)[0])

    def request_answered(self) -> None:
        if self._unread:
            self._unread.popleft()

    def on_applied(self) -> None:
        self._put_waiting_characters_on_tx_if_free()

    def validate(self, config: bytes) -> Rejection | None:
        speed, data_bits, stop_bits, line = CONFIG.unpack(config)
        parity, flow_control = line & 0x0F, line >> 4
        if not self.uart.accepts_baud(speed):
            return Rejection(f"UART_SPEED_HZ {speed} is not a rate the device accepts")
        if not self.uart.accepts(speed, data_bits, stop_bits, parity, flow_control):
            return Rejection("UART framing or flow control is not supported by this device")
        return None

    def describe_request(self, payload: bytes) -> str:
        if len(payload) < REQUEST.size:
            return f"malformed: {trace.hex_bytes(payload)}"
        operation, count = REQUEST.unpack_from(payload)
        characters = payload[REQUEST.size :]
        if operation & OPERATION_BREAK_DETECTED:
            return "break detected"
        if operation & OPERATION_OVERRUN:
            return "receive overrun"
        if operation & OPERATION_CARRIER_DOWN:
            return "carrier down"
        if operation & OPERATION_GENERATE_BREAK:
            return "generate break"
        return f"{count} character(s): {characters[:32]!r}"

    def describe_response(self, payload: bytes) -> str:
        answer, count = struct.unpack_from("<BH", payload)
        return f"{'ACK' if answer == ACK else 'NACK'}, {count} character(s) accepted"

    def handle(self, payload: bytes) -> tuple[int, bytes]:
        if len(payload) < REQUEST.size:  # Size is less than the 3 bytes of operation and count
            return Status.SIZE_NOT_SUPPORTED, b""
        operation, count = REQUEST.unpack_from(payload)
        characters = payload[REQUEST.size :]
        if count != len(characters):  # Character Count does not match Size (Core §5.5)
            return Status.SIZE_NOT_SUPPORTED, b""
        if operation & RESERVED_OPERATION_BITS:
            return Status.INVALID, b""
        accepted = self._accept(characters)  # loopback happens where they reach TX
        if operation & OPERATION_GENERATE_BREAK:
            self.breaks_sent += 1
            if self.uart.peer == "loopback":
                self.receive_break()
        answer = ACK if len(accepted) == count else NACK
        return Status.SUCCESS, struct.pack("<BH", answer, len(accepted))

    # ---- the transmit direction
    @property
    def flow_control(self) -> int:
        """UART_FLOW_CONTROL of the applied configuration: 0 is none."""
        return CONFIG.unpack(self.applied)[3] >> 4

    @property
    def _transmitter_blocked(self) -> bool:
        return self.transmitter_held and self.flow_control != 0

    def _line_overridden(self, override_bit: int) -> bool:
        return bool(self.uart.line_override and self.specific_control & override_bit)

    def _accept(self, characters: bytes) -> bytes:
        """Take the characters of a transmit request; return those that were accepted."""
        if self._transmitter_blocked:
            room = len(characters)
            if self.uart.tx_buffer is not None:
                room = max(self.uart.tx_buffer - len(self._tx_waiting), 0)
            accepted = characters[:room]
            self._tx_waiting += accepted
            if len(accepted) < len(characters):
                trace.say("%s: the transmit buffer is full: %d of %d accepted",
                          self.label, len(accepted), len(characters))  # fmt: skip
            return accepted
        self._put_on_tx(characters)
        return characters

    def _put_on_tx(self, characters: bytes) -> None:
        if self._line_overridden(CONTROL_TX_OVERRIDE):
            trace.say("%s: TX is overridden: %d character(s) do not reach the line",
                      self.label, len(characters))  # fmt: skip
            return
        self.transmitted += characters
        if self.uart.peer == "loopback":  # TX is wired to RX: the line carries them back
            self.receive(characters)

    def _put_waiting_characters_on_tx_if_free(self) -> None:
        if self._tx_waiting and not self._transmitter_blocked:
            waiting, self._tx_waiting = bytes(self._tx_waiting), bytearray()
            self._put_on_tx(waiting)

    # ---- what the UART peer does at the other end (``simulator.bench.SimulatedUartPeer``)
    def hold_transmitter(self) -> None:
        trace.say("%s: the peer holds the transmitter", self.label)
        self.transmitter_held = True

    def release_transmitter(self) -> None:
        trace.say("%s: the peer releases the transmitter", self.label)
        self.transmitter_held = False
        self._put_waiting_characters_on_tx_if_free()

    def drop_carrier(self) -> None:
        """The carrier-detect input goes away: one carrier-down event for the host."""
        if self.ready and self.uart.carrier_detect:
            self.post(Message(self.number, 0, False, REQUEST.pack(OPERATION_CARRIER_DOWN, 0)))

    def line_is_high(self, line: str) -> bool:
        """The level of the ``"rx"`` or ``"tx"`` pin: an idle line is high, an overridden line
        shows its state bit."""
        override, state = {
            "rx": (CONTROL_RX_OVERRIDE, CONTROL_RX_STATE),
            "tx": (CONTROL_TX_OVERRIDE, CONTROL_TX_STATE),
        }[line]
        if self._line_overridden(override):
            return bool(self.specific_control & state)
        return True

    # ---- the receive direction: what arrives on the RX line, for the host
    def receive(self, characters: bytes) -> None:
        """Characters arrive on RX: send them to the host, in requests that fit the channel.

        With ``rx_buffer`` set, what the host has not yet answered fills the buffer; the rest is
        lost and one overrun event follows.
        """
        if not characters or not self.ready:
            return
        if self._line_overridden(CONTROL_RX_OVERRIDE):
            trace.say("%s: RX is overridden: %d character(s) are not received",
                      self.label, len(characters))  # fmt: skip
            return
        overran = False
        if self.uart.rx_buffer is not None:
            room = max(self.uart.rx_buffer - sum(self._unread), 0)
            overran = len(characters) > room
            characters = characters[:room]
        chunk_size = self.max_request_payload - REQUEST.size
        for start in range(0, len(characters), chunk_size):
            chunk = characters[start : start + chunk_size]
            self.post(Message(self.number, 0, False, REQUEST.pack(0, len(chunk)) + chunk))
        if overran:
            trace.say("%s: the receive buffer overran", self.label)
            self.post(Message(self.number, 0, False, REQUEST.pack(OPERATION_OVERRUN, 0)))

    def receive_break(self) -> None:
        """A break arrives on RX: one request with bit 1 (Break detected) and no character."""
        if self.ready and not self._line_overridden(CONTROL_RX_OVERRIDE):
            self.post(Message(self.number, 0, False, REQUEST.pack(OPERATION_BREAK_DETECTED, 0)))
