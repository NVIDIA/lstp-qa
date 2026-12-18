# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated USB hub as a bench: the thing the tests are connected to with ``--simulator``.

Every ``open`` builds a new Device, so a test starts from the boot state.  The simulator runs in
the test process; there is nothing to start.  It has interrupt endpoints only when the device
config gives them a size (``usb.interrupt_in``, ``usb.interrupt_out``); the tests that need them
skip otherwise.

The bench also provides the lab equipment the tests ask for: a pin driver (drives the input
pads), a UART peer (listens to the UART's TX line) and an I2C fixture (holds SCL low).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

from utils.stimulus import (
    ALWAYS,
    BusTransfer,
    ClockPulses,
    I2cAnalyser,
    I2cInjector,
    I2cFixture,
    LineAnalyser,
    PadLevel,
    PadMonitor,
    PinDriver,
    PowerSwitch,
    UartPeer,
)
from utils.usb.bench import Bench
from utils.usb.usb import (
    DeviceSimulator,
    Speed,
    SpeedControl,
    UsbError,
    UsbLocation,
    UsbStall,
    WireInterface,
)

from . import trace
from .config import DEFAULT_CONFIG, load_hub_settings
from .device import Device
from .control import ControlClient, DirectLine, FaultCommands
from .gpio import GpioChannel
from .i2c import RECOVERY_KHZ, SDA_STUCK_PERMANENT, SDA_STUCK_TARGET, I2cControllerChannel
from .uart import SerialChannel
from .usb import (
    BULK_IN_ENDPOINT,
    BULK_OUT_ENDPOINT,
    INTERRUPT_IN_ENDPOINT,
    INTERRUPT_OUT_ENDPOINT,
    UsbFunction,
)

SIMULATOR_LOCATION = UsbLocation(bus=0, ports=(), sysfs_name="simulator")
PACKET_SIZES = {Speed.HIGH: 512, Speed.FULL: 64}  # bulk wMaxPacketSize at each speed
POLL_INTERVAL_S = 0.001
PULSES_PER_BYTE = 9  # eight data bits and the acknowledge


class SimulatedTransport:
    """A ``Transport`` that calls the simulated USB function directly."""

    def __init__(self, function: UsbFunction, speed: Speed) -> None:
        self.function = function
        self._speed = speed
        self._lock = threading.Lock()  # a capture thread and the test share one function

    @property
    def device(self) -> Device:
        return self.function.device

    @property
    def speed(self) -> Speed:
        return self._speed

    def open(self) -> None:
        self.function.set_configuration(1)

    def close(self) -> None:
        pass

    def reopen(self) -> None:
        pass  # the function is in this process: there is no handle that a power cycle invalidates

    def get_descriptor(self, descriptor_type: int, index: int, lang_id: int, length: int) -> bytes:
        with self._lock:
            return self.function.get_descriptor(descriptor_type, index, lang_id, length)

    def bulk_out(self, endpoint: int, data: bytes) -> None:
        if endpoint != BULK_OUT_ENDPOINT:
            raise UsbStall(f"there is no Bulk OUT endpoint {endpoint:#x}")
        with self._lock:
            self.function.bulk_out(data)

    def bulk_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        if endpoint != BULK_IN_ENDPOINT:
            raise UsbStall(f"there is no Bulk IN endpoint {endpoint:#x}")
        deadline = time.monotonic() + timeout_s
        while True:
            with self._lock:
                data = self.function.bulk_in(length)
            if data is not None or time.monotonic() >= deadline:
                return data
            time.sleep(POLL_INTERVAL_S)

    def interrupt_in(self, endpoint: int, length: int, timeout_s: float) -> bytes | None:
        if endpoint != INTERRUPT_IN_ENDPOINT or not self.function.usb.interrupt_in:
            raise UsbStall(f"there is no Interrupt IN endpoint {endpoint:#x}")
        deadline = time.monotonic() + timeout_s
        while True:
            with self._lock:
                data = self.function.interrupt_in(length)
            if data is not None or time.monotonic() >= deadline:
                return data
            time.sleep(POLL_INTERVAL_S)

    def interrupt_out(self, endpoint: int, data: bytes) -> None:
        if endpoint != INTERRUPT_OUT_ENDPOINT or not self.function.usb.interrupt_out:
            raise UsbStall(f"there is no Interrupt OUT endpoint {endpoint:#x}")
        with self._lock:
            self.function.interrupt_out(data)

    def endpoint_halted(self, endpoint: int) -> bool:
        with self._lock:
            if endpoint not in self.function.endpoints():
                raise UsbStall(f"there is no endpoint {endpoint:#x}")
            return endpoint in self.function.halted

    def clear_halt(self, endpoint: int) -> None:
        with self._lock:
            self.function.clear_halt(endpoint)

    def reset(self) -> None:
        with self._lock:
            self.function.bus_reset()
            self.function.set_configuration(1)


class SimulatorBench:
    location = SIMULATOR_LOCATION

    def __init__(self, config_path: Path = DEFAULT_CONFIG) -> None:
        self.settings = load_hub_settings(config_path)
        self.current: SimulatedTransport | None = None  # the connection that is open now

    def open(self, speed: Speed | None = None) -> WireInterface:
        speed = speed or Speed.HIGH
        if speed not in PACKET_SIZES:
            raise UsbError(f"the simulated hub has no {speed.value} speed")
        trace.event("connection opened at %s: a new Device boots from its defaults", speed.value)
        function = UsbFunction(Device(self.settings), self.settings.usb, PACKET_SIZES[speed])
        self.current = SimulatedTransport(function, speed)
        return WireInterface(self.current, self.location)

    def device(self) -> Device:
        """The Device of the connection that is open now."""
        if self.current is None:
            raise UsbError("no simulator connection is open")
        return self.current.device

    def restore_driver(self) -> None:
        """The simulator has no kernel driver."""

    def speed_control(self) -> SpeedControl | None:
        return _ConnectAt(self)

    def pin_driver(self) -> PinDriver | None:
        return SimulatedPinDriver(self)

    def pad_monitor(self) -> PadMonitor | None:
        return SimulatedPadMonitor(self)

    def uart_peer(self) -> UartPeer | None:
        return SimulatedUartPeer(self)

    def line_analyser(self) -> LineAnalyser | None:
        return None  # the simulator has no time, so it cannot measure a bit time

    def i2c_fixture(self) -> I2cFixture | None:
        return SimulatedI2cFixture(self)

    def i2c_analyser(self) -> I2cAnalyser | None:
        return SimulatedI2cAnalyser(self)

    def i2c_injector(self) -> I2cInjector | None:
        return None  # spikes and Host Notify need lab equipment: the hub has no I2C target role

    def power_switch(self) -> PowerSwitch | None:
        return SimulatedPowerSwitch(self)

    def device_simulator(self) -> DeviceSimulator | None:
        """Fault injection, through the same command lines as the standalone simulator."""
        return ControlClient(DirectLine(self.fault_commands()))

    def fault_commands(self) -> FaultCommands:
        """The control channel's command interpreter, for the connection that is open.

        Each command looks the connection up when it runs, so the object can be made before
        ``open`` and keeps working across a reconnect.
        """
        return FaultCommands(self._open_function)

    def _open_function(self) -> UsbFunction:
        if self.current is None:
            raise UsbError("no simulator connection is open")
        return self.current.function


class _ConnectAt:
    """``SpeedControl`` for a bench that can open a connection at a given speed."""

    def __init__(self, bench: Bench) -> None:
        self._bench = bench

    def connect_at(self, speed: Speed) -> AbstractContextManager[WireInterface]:
        return self._bench.open(speed)


class SimulatedPowerSwitch:
    """Power-cycles the simulated Device: it boots again with what it saved, nothing else.

    The simulator cannot tell a power cycle from a USB bus reset: both discard every volatile
    setting and load the saved configuration (``Device.reset``). The saved configuration lives
    in the Device object, so it survives, as non-volatile memory does.
    """

    def __init__(self, bench: SimulatorBench) -> None:
        self._bench = bench

    def cycle(self) -> None:
        if self._bench.current is None:
            raise UsbError("no simulator connection is open")
        trace.event("power cycle: volatile state is lost, saved state is kept")
        self._bench.current.reset()


class SimulatedPinDriver:
    """Drives the input pads of the simulated GPIO channel."""

    def __init__(self, bench: SimulatorBench) -> None:
        self._bench = bench

    def _gpio(self) -> GpioChannel:
        return self._bench.device().channel_of_type(GpioChannel)

    def toggle(self, pins: Sequence[int]) -> None:
        """Invert every listed pin at once."""
        gpio = self._gpio()
        gpio.drive_pins([(pin, 1 - gpio.pin_level(pin)) for pin in pins])

    def pulse(self, pin: int) -> None:
        """Drive the pin low, high, then low again: one rising and one falling edge."""
        gpio = self._gpio()
        for level in (0, 1, 0):
            gpio.drive_pins([(pin, level)])

    def set_level(self, pin: int, level: int) -> None:
        """Drive the pin to 0 or 1 and keep it there."""
        self._gpio().drive_pins([(pin, level)])

    def release(self, pin: int) -> None:
        """Stop driving the pin: it reads the level its bias gives."""
        self._gpio().release_pins([pin])

    # There is no ``pulse_high``: the simulator has no time, so it cannot make a pulse of a
    # given width, and it does not model input debounce.


class _PadRecord:
    """What one pad did since the ``with`` block began (see ``SimulatedPadMonitor.record``)."""

    def __init__(self, history: list[PadLevel]) -> None:
        self._history = history
        self._start = len(history) - 1  # the level the pad showed when the block began

    @property
    def levels(self) -> list[PadLevel]:
        return self._history[self._start :]


class SimulatedPadMonitor:
    """A logic analyser on every pad of the simulated GPIO channel.

    It sees the pad itself: Low, High, or undriven (an output in Hi-Z, a Disabled pin, the idle
    half of an open-drain or open-source output).
    """

    def __init__(self, bench: SimulatorBench) -> None:
        self._bench = bench

    def _gpio(self) -> GpioChannel:
        return self._bench.device().channel_of_type(GpioChannel)

    def level(self, pin: int) -> PadLevel:
        return self._gpio().pad_level(pin)

    def prepare_to_sense(self, configuration, pins, bias) -> None:
        """An analyser sees the pad itself: there is nothing to prepare."""

    @contextmanager
    def record(self, pin: int) -> Iterator[_PadRecord]:
        gpio = self._gpio()
        gpio.pad_history.setdefault(pin, [gpio.pad_level(pin)])
        yield _PadRecord(gpio.pad_history[pin])


class SimulatedUartPeer:
    """Listens on the TX line of the simulated UART."""

    def __init__(self, bench: SimulatorBench) -> None:
        self._bench = bench

    def clear(self) -> None:
        channel = self._bench.device().channel_of_type(SerialChannel)
        channel.transmitted.clear()
        channel.breaks_sent = 0

    def received(self) -> bytes:
        return bytes(self._bench.device().channel_of_type(SerialChannel).transmitted)

    def breaks_received(self) -> int:
        """Every Generate Break held TX low, so the peer counts one break for each."""
        return self._bench.device().channel_of_type(SerialChannel).breaks_sent

    def send(self, characters: bytes) -> None:
        """The agent sends characters: they arrive on RX."""
        self._bench.device().channel_of_type(SerialChannel).receive(characters)

    def send_break(self) -> None:
        """The agent holds its TX line low: a break arrives on RX."""
        self._bench.device().channel_of_type(SerialChannel).receive_break()

    def hold_transmitter(self) -> None:
        """Stop TX with the flow control that is enabled (the channel ignores it when none is)."""
        self._serial().hold_transmitter()

    def release_transmitter(self) -> None:
        self._serial().release_transmitter()

    def drop_carrier(self) -> None:
        self._serial().drop_carrier()

    def line_is_high(self, line: str) -> bool:
        return self._serial().line_is_high(line)

    def _serial(self) -> SerialChannel:
        return self._bench.device().channel_of_type(SerialChannel)


class SimulatedI2cAnalyser:
    """Watches the simulated I2C bus: the bus log, the line levels, the recovery clock pulses.

    The simulator has no time, so it cannot measure how long a line was held.
    """

    def __init__(self, bench: SimulatorBench) -> None:
        self._bench = bench
        self._pulses_before = self._controller().recovery_clock_pulses

    def _controller(self) -> I2cControllerChannel:
        return self._bench.device().channel_of_type(I2cControllerChannel)

    def clear(self) -> None:
        controller = self._controller()
        controller.bus_log.clear()
        self._pulses_before = controller.recovery_clock_pulses

    def transfers(self) -> list[BusTransfer]:
        return list(self._controller().bus_log)

    def sda_is_high(self) -> bool:
        return self._controller().sda_high

    def scl_is_high(self) -> bool:
        return self._controller().scl_high

    def clock_pulses(self) -> ClockPulses:
        return ClockPulses(
            self._controller().recovery_clock_pulses - self._pulses_before, RECOVERY_KHZ
        )

    def scl_khz(self) -> float:
        return float(self._last_transfer().scl_khz)

    def scl_pulses_in_last_transfer(self) -> int:
        """Nine pulses for each byte on the bus; a write-read puts the address byte on twice."""
        transfer = self._last_transfer()
        if transfer.outcome == "nack":
            return PULSES_PER_BYTE  # the address byte, and nothing after it
        addresses = 2 if transfer.write and transfer.reads else 1
        return PULSES_PER_BYTE * (addresses + len(transfer.write) + len(transfer.read))

    def _last_transfer(self) -> BusTransfer:
        transfers = self._controller().bus_log
        if not transfers:
            raise LookupError("the bus log is empty: nothing was sent since the last clear")
        return transfers[-1]


class SimulatedI2cFixture:
    """The lab's hands on the simulated I2C bus: hold a line, claim the bus, break a transfer."""

    faults_take_time = False  # a held line is a timeout at once; no time passes

    def __init__(self, bench: SimulatorBench) -> None:
        self._bench = bench

    def _controller(self) -> I2cControllerChannel:
        return self._bench.device().channel_of_type(I2cControllerChannel)

    def hold_scl_low(self) -> None:
        trace.event("lab: SCL held low")
        self._controller().faults.scl_held_low = True

    def release_scl(self) -> None:
        trace.event("lab: SCL released")
        self._controller().faults.scl_held_low = False

    def hold_sda_low(self, *, recoverable: bool = True) -> None:
        trace.event("lab: SDA held low (%s)", "freed by bus recovery" if recoverable else "stuck")
        self._controller().faults.sda_stuck = (
            SDA_STUCK_TARGET if recoverable else SDA_STUCK_PERMANENT
        )

    def release_sda(self) -> None:
        trace.event("lab: SDA released")
        self._controller().faults.sda_stuck = ""

    def hold_bus(self) -> None:
        trace.event("lab: another controller owns the bus")
        self._controller().faults.bus_busy = True

    def release_bus(self) -> None:
        trace.event("lab: the other controller lets go of the bus")
        self._controller().faults.bus_busy = False

    def nack_requests(self, count: int = ALWAYS) -> None:
        trace.event(
            "lab: the next %s request(s) are not acknowledged", "every" if count < 0 else count
        )
        self._controller().faults.nack_requests = count

    def lose_arbitration(self, times: int = ALWAYS) -> None:
        trace.event(
            "lab: another controller wins arbitration %s time(s)", "every" if times < 0 else times
        )
        self._controller().faults.lost_arbitrations = times

    def raise_alert(self, address: int) -> None:
        self._controller().raise_alert(address)

    def add_target(self, address: int, data: bytes = b"", *, alert: bool = False) -> None:
        trace.event("lab: a target of the lab answers at %#04x", address)
        self._controller().add_target(address, data, alert=alert)

    def remove_target(self, address: int) -> None:
        trace.event("lab: the target at %#04x is taken away", address)
        self._controller().remove_target(address)

    def write_target_memory(self, address: int, offset: int, data: bytes) -> None:
        trace.event(
            "lab: %d byte(s) put into the target at %#04x from %#04x", len(data), address, offset
        )
        self._controller().target(address).preload(offset, data)

    def answer_with(self, address: int, command_code: int, data: bytes) -> None:
        trace.event(
            "lab: the target at %#04x answers command code %#04x with [%s]",
            address, command_code, trace.hex_bytes(data),
        )  # fmt: skip
        self._controller().target(address).answer(command_code, data)

    def nack_data_byte(self, address: int, index: int | None) -> None:
        where = "acknowledges every byte" if index is None else f"refuses data byte {index}"
        trace.event("lab: the target at %#04x %s", address, where)
        self._controller().target(address).nack_at = index

    def send_wrong_pec(self, address: int, wrong: bool = True) -> None:
        kind = "wrong" if wrong else "right"
        trace.event("lab: the target at %#04x sends a %s PEC byte", address, kind)
        self._controller().target(address).wrong_pec = wrong

    def restore_targets(self) -> None:
        trace.event("lab: the I2C targets are back as the device config lists them")
        self._controller().restore_targets()

    def transfers(self) -> list[BusTransfer]:
        return list(self._controller().bus_log)

    def clear_transfers(self) -> None:
        self._controller().bus_log.clear()

    def release_all(self) -> None:
        trace.event("lab: every I2C fault released, the targets restored")
        controller = self._controller()
        controller.release_faults()
        controller.restore_targets()
