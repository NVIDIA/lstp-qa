# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Equipment that drives the Device's own pins, so that the Device has something to report.

Prototype only.  The test specification does not list a tool for this yet (see README, review
point 8): the notification tests need it.
The UART peer and the I2C fixture are the same kind of equipment, for the Serial and I2C tests.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from contextlib import AbstractContextManager, ExitStack
from enum import Enum
from typing import TYPE_CHECKING, NamedTuple, Protocol

if TYPE_CHECKING:
    from utils.obmf.gpio_config import GpioConfiguration


class PadLevel(Enum):
    """What a pad shows: driven Low, driven High, or undriven (Z)."""

    LOW = 0
    HIGH = 1
    UNDRIVEN = 2


class PinDriver(Protocol):
    """Drives the input pins of the Device under test (GPIO pads)."""

    def toggle(self, pins: Sequence[int]) -> None:
        """Invert every listed pin at once."""
        ...

    def pulse(self, pin: int) -> None:
        """Drive the pin low, high, then low again: one rising and one falling edge."""
        ...

    def set_level(self, pin: int, level: int) -> None:
        """Drive the pin to 0 or 1 and keep it there.  A level it already has is no edge."""
        ...

    def release(self, pin: int) -> None:
        """Stop driving the pin, so that only the Device's own bias holds its level."""
        ...

    # Optional: ``pulse_high(pin, width_us)`` drives the pin High from Low for ``width_us``
    # microseconds and then Low again.  Equipment that cannot time a pulse (the simulator, wires
    # back through the Device itself) leaves it out, and the debounce tests skip.


class LabPinStimulus:
    """Release only the inputs this test drove with external equipment.

    A driver can fail after changing a level, even partway through a group toggle. Record
    ownership before each call. An explicit release gives the pin back only on success.
    """

    def __init__(self, driver: PinDriver) -> None:
        self._driver = driver
        self._held: set[int] = set()
        # The debounce gate checks for this optional capability with hasattr().
        if hasattr(driver, "pulse_high"):
            self.pulse_high = self._timed_pulse

    def _timed_pulse(self, pin: int, width_us: int) -> None:
        self._held.add(pin)
        self._driver.pulse_high(pin, width_us)

    def set_level(self, pin: int, level: int) -> None:
        self._held.add(pin)
        self._driver.set_level(pin, level)

    def toggle(self, pins: Sequence[int]) -> None:
        self._held.update(pins)
        self._driver.toggle(pins)

    def pulse(self, pin: int) -> None:
        self._held.add(pin)
        self._driver.pulse(pin)

    def release(self, pin: int) -> None:
        self._held.add(pin)  # retry at teardown if an initial release failed
        self._driver.release(pin)
        self._held.discard(pin)

    def close(self) -> None:
        """Attempt every release, even if one fails."""
        with ExitStack() as cleanup:
            for pin in sorted(self._held):
                cleanup.callback(self.release, pin)


class PadRecord(Protocol):
    """What one pad did while a ``PadMonitor.record`` block ran."""

    @property
    def levels(self) -> list[PadLevel]:
        """The levels the pad showed, in order, a level that repeats counted once.

        A pad that never moved has one entry, so ``len(levels) - 1`` is the transition count.
        """
        ...


class PadMonitor(Protocol):
    """Reads the pads of the Device's output pins.

    Two kinds exist.  A *logic analyser* (the simulator's model of the pad, or one on a bench)
    sees the pad itself: Low, High, or ``UNDRIVEN`` for a pad that nothing drives, and it can
    ``record`` every transition.  A *loopback* monitor reads the output through the input it is
    wired to (``utils/obmf/gpio_loopback.py``): it sees Low and High only, and it cannot record.
    A test that has to tell undriven from driven, or has to see a glitch, asks for the logic
    analyser.
    """

    def level(self, pin: int) -> PadLevel:
        """The level of the pad now."""
        ...

    def prepare_to_sense(
        self, configuration: GpioConfiguration, pins: Sequence[int], bias: int
    ) -> None:
        """Set up the next apply so that the pads of ``pins`` can be told apart by ``bias``.

        A loopback monitor pulls the wired input of each pin up or down (``BIAS_PULL_UP`` or
        ``BIAS_PULL_DOWN``); the test applies the configuration itself.  A logic analyser has
        nothing to prepare.  See ``pad_state``.
        """
        ...

    def record(self, pin: int) -> AbstractContextManager[PadRecord]:
        """Watch the pad for the length of a ``with`` block and yield what it did."""
        ...


def pad_state(readings: Sequence[PadLevel]) -> PadLevel:
    """What a pad is doing, from reading it once per bias (pulled up, then pulled down).

    A pad that something drives reads the same through both: the level it is driven to.  A pad
    that nothing drives follows the pull, so it reads High through the pull-up and Low through
    the pull-down.  A logic analyser reads the true state through both, so the same call works
    for either kind of monitor.
    """
    pulled_up, pulled_down = readings
    if pulled_up == pulled_down:
        return pulled_up
    if (pulled_up, pulled_down) == (PadLevel.HIGH, PadLevel.LOW):
        return PadLevel.UNDRIVEN
    raise ValueError(
        f"a pad cannot read {pulled_up.name} pulled up and {pulled_down.name} pulled down"
    )


class UartPeer(Protocol):
    """The agent at the other end of the Device's UART (device config ``peer: agent``).

    It listens to what the Device transmits, and it can talk: send characters, send a break, hold
    the transmitter, drop the carrier.  With ``peer: loopback`` TX is wired back to RX and there
    is no agent: the tests use ``UartLine`` (``utils/obmf/serial_line.py``), which transmits
    instead of asking the peer to send.

    Prototype: ``SimulatedUartPeer`` implements ``clear``, ``received``, ``send`` and
    ``send_break``.  A bench has none of it yet.
    """

    def clear(self) -> None:
        """Forget every character received so far."""
        ...

    def received(self) -> bytes:
        """The characters received since the last ``clear``."""
        ...

    def breaks_received(self) -> int:
        """How many times TX was held low for longer than one character frame since ``clear``."""
        ...

    def send(self, characters: bytes) -> None:
        """Send the characters to the Device, at the line settings the Device runs."""
        ...

    def send_break(self) -> None:
        """Hold the line to the Device low for longer than one character frame."""
        ...

    def line_is_high(self, line: str) -> bool:
        """The level of the Device's ``"rx"`` or ``"tx"`` pin (high is the idle level)."""
        ...

    def hold_transmitter(self) -> None:
        """Stop the Device's transmitter with the flow control that is enabled: deassert CTS or
        DSR, or send XOFF."""
        ...

    def release_transmitter(self) -> None:
        """Let the Device transmit again: assert CTS or DSR, or send XON."""
        ...

    def drop_carrier(self) -> None:
        """Drop the carrier-detect input of the Device."""
        ...


@dataclass(frozen=True)
class LineSettings:
    """What a logic analyser measured on the TX line."""

    baud: int
    data_bits: int
    stop_bits: int
    parity: str  # one of PARITY in ``device_config``


class LineAnalyser(Protocol):
    """A logic analyser (at least 1 MS/s) on the Device's TX line.  Prototype: no bench has one."""

    def bit_time_s(self, transmit: Callable[[], None]) -> float:
        """Record the line while ``transmit`` runs and return the shortest bit time, in seconds."""
        ...

    def line_settings(self, transmit: Callable[[], None]) -> LineSettings:
        """Record the line while ``transmit`` runs and decode its speed and framing."""
        ...


ALWAYS = -1  # for a counted fault: every time until it is released


class BusTransfer(NamedTuple):
    """One attempt on the I2C bus, as an analyser would see it."""

    address: int
    write: bytes
    read: bytes
    scl_khz: int
    outcome: str  # "ok", "nack", "data nack", "arbitration lost", or why it did not happen
    reads: bool = False  # the request has a read phase (commands 0, 2 and 3), even an empty one
    no_stop: bool = False  # a repeated START in place of a STOP between the write and read phase


class ClockPulses(NamedTuple):
    """SCL pulses that no transfer explains, such as the nine of a bus recovery."""

    count: int
    khz: int


class I2cAnalyser(Protocol):
    """A logic analyser with an I2C decoder on SDA and SCL.

    It records what is on the bus without disturbing it.  ``I2cFixture`` is what disturbs the
    bus; a bench may offer both through one box, a test asks for the one it needs.  Prototype:
    ``SimulatedI2cAnalyser`` implements all of it; a bench has none yet.
    """

    def clear(self) -> None:
        """Forget everything recorded so far."""
        ...

    def transfers(self) -> list[BusTransfer]:
        """Every attempt on the bus since the last ``clear``, oldest first."""
        ...

    def sda_is_high(self) -> bool:
        """The level of SDA now: high is the idle level."""
        ...

    def scl_is_high(self) -> bool:
        """The level of SCL now: high is the idle level."""
        ...

    def clock_pulses(self) -> ClockPulses:
        """The SCL pulses outside a transfer since the last ``clear``, and their frequency."""
        ...

    def scl_khz(self) -> float:
        """The SCL frequency of the last transfer, in kHz (the simulator reports the speed the
        controller was set to; a logic analyser measures it)."""
        ...

    def scl_pulses_in_last_transfer(self) -> int:
        """The SCL pulses of the last transfer: nine for each byte, the address byte included."""
        ...


class I2cFixture(Protocol):
    """An I2C bus on the Device that the test can disturb: hold a line, claim the bus, say no.

    It also plays the targets: ``add_target`` puts a target of the test's own on an address,
    ``answer_with`` sets the bytes it returns, ``nack_data_byte`` makes it refuse a byte.  The
    bus log (``transfers``) shows what each side put on the bus, which is how a test sees the
    bytes a target received.

    ``faults_take_time`` is False when a fault acts at once: the simulator reports a held line as
    a timeout without waiting for the timeout, so a case that measures the wait must skip.
    """

    faults_take_time: bool

    def hold_scl_low(self) -> None:
        """Pull SCL low and keep it there, so no transaction can finish."""
        ...

    def release_scl(self) -> None:
        """Let SCL go high again."""
        ...

    def hold_sda_low(self, *, recoverable: bool = True) -> None:
        """Pull SDA low and keep it there.  Recoverable: a target holds it and lets go after nine
        clock pulses (a bus recovery); otherwise nothing frees it until ``release_sda``."""
        ...

    def release_sda(self) -> None:
        """Let SDA go high again."""
        ...

    def hold_bus(self) -> None:
        """Another controller owns the bus: the Device finds it busy."""
        ...

    def release_bus(self) -> None:
        """The other controller lets go of the bus."""
        ...

    def nack_requests(self, count: int = ALWAYS) -> None:
        """No target acknowledges the next ``count`` requests (``ALWAYS``: until released)."""
        ...

    def lose_arbitration(self, times: int = ALWAYS) -> None:
        """Another controller wins arbitration ``times`` times (``ALWAYS``: until released)."""
        ...

    def raise_alert(self, address: int) -> None:
        """The target at ``address`` pulls SMBALERT# low and keeps it there until the Device
        reads the Alert Response Address."""
        ...

    def add_target(self, address: int, data: bytes = b"", *, alert: bool = False) -> None:
        """Put a target at ``address``, in place of any target the device config lists there.

        It is a 256-byte memory that starts with ``data`` at offset 0, with no write cycle.  With
        ``alert`` it can raise SMBALERT# (``raise_alert``).
        """
        ...

    def remove_target(self, address: int) -> None:
        """Take the target away: its address is not acknowledged."""
        ...

    def write_target_memory(self, address: int, offset: int, data: bytes) -> None:
        """Put ``data`` into the target's memory from ``offset``, as if it held it already."""
        ...

    def answer_with(self, address: int, command_code: int, data: bytes) -> None:
        """After a write that starts with ``command_code``, a read of the target returns
        ``data``: a count byte then a block.  Past the end it returns 0xFF.  The PEC byte of a
        block read is not part of ``data``: the target adds it (``send_wrong_pec``)."""
        ...

    def send_wrong_pec(self, address: int, wrong: bool = True) -> None:
        """The target sends a bad PEC byte after a block (``wrong``), or the right one again."""
        ...

    def nack_data_byte(self, address: int, index: int | None) -> None:
        """The target does not acknowledge the data byte at ``index`` of a write (0 is the first
        byte after the address).  ``None`` makes it acknowledge every byte again."""
        ...

    def restore_targets(self) -> None:
        """Put the targets back as the device config lists them."""
        ...

    def transfers(self) -> list[BusTransfer]:
        """Every attempt on the bus since the last ``clear_transfers``, oldest first."""
        ...

    def clear_transfers(self) -> None:
        """Forget the bus log."""
        ...

    def release_all(self) -> None:
        """Undo every disturbance above, and put the targets back."""
        ...


class I2cInjector(Protocol):
    """Lab equipment that does what an I2C fixture cannot: put a pulse of a given width on a
    line, and act as a target that sends SMBus Host Notify.  Bench only: the simulator has none."""

    def spike_on_scl(self, width_ns: int) -> None:
        """Put one pulse of ``width_ns`` on SCL during the next transfer."""
        ...

    def spike_on_sda(self, width_ns: int) -> None:
        """Put one pulse of ``width_ns`` on SDA during the next transfer."""
        ...

    def send_host_notify(self, address: int, device_status: int) -> None:
        """A target at ``address`` sends a Host Notify with the 16-bit ``device_status``."""
        ...


class PowerSwitch(Protocol):
    """Switches the Device's power: a PDU outlet, a relay or the power of its USB port."""

    def cycle(self) -> None:
        """Switch the power off, then on again; return once the Device has enumerated.

        What the Device saved in non-volatile memory survives; everything else is gone. The
        caller claims the interface again (``WireInterface.reclaim``), see ``power_cycle``.
        """
        ...
