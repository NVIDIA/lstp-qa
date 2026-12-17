# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Device config: what the tests expect of the Device under test (the "product definition").

One YAML file per Device in ``devices/`` (the simulated ones in ``devices/simulator/``), chosen
with ``--device <stem>``.  Kept minimal on purpose: add a key when a test needs it, not before.

A file may start with ``extends: <stem>``: it is then that other file with the keys below it
changed, which is how the variants in ``devices/simulator/`` are written (see ``overlay``).

Keys: ``name``, ``nodes``, ``pci_sig_vendor_id``, ``usb`` (``vendor_id`` and ``product_id`` of the
USB device descriptor), ``channels`` (the layout the Device boots with), ``capabilities`` (the
superset of supported layouts), ``usb_hub``, ``vendor_region`` and ``manufacturing_mode``.
Every Device follows OBMF-ICP 1.0.0 with Errata 1 (effective 7 December 2026).
A GPIO channel entry may set ``datagram_notify: true``: the Device sends its interrupt
notifications as Interrupt Notify Datagram (command 5, no response) instead of command 4.
A Serial channel entry may state what its UART accepts and what its pins are wired to
(``baud_rates``, ``data_bits``, ``stop_bits``, ``parity``, ``flow_control``, ``peer``); see
``UartSettings``.
An MMIO channel entry may state its window (``window_base``, ``window_size``) and the largest
read and write (``max_read_size``, ``max_write_size``); see ``MmioSettings``.
An I2C Controller channel entry may state its speeds, options and the devices on its bus
(``speeds_khz``, ``options``, ``devices`` ...); see ``utils/device_i2c.py``.
A GPIO channel entry may name the pins the GPIO test cases call A to E (``test_pins``) and the
wires on the board that connect an output to an input (``loopback``); see ``GpioWiring``.
It may also list the pin names of the board (``pin_names``, GPIO_INDEX to GPIO_NAME).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .device_i2c import I2cSettings, i2c_settings

DEVICES_DIR = Path(__file__).parent.parent / "devices"
SIMULATORS_DIR = DEVICES_DIR / "simulator"


def find_device_file(stem: str) -> Path | None:
    """The file ``devices/<stem>.yaml`` or ``devices/simulator/<stem>.yaml``; None if neither."""
    for directory in (DEVICES_DIR, SIMULATORS_DIR):
        path = directory / f"{stem}.yaml"
        if path.is_file():
            return path
    return None


def read_device_yaml(path: Path) -> dict:
    """The device file as a dict.  ``extends: <stem>`` starts from that file and applies this
    one on top of it, so a variant of a device holds only what differs (see ``overlay``)."""
    data = yaml.safe_load(path.read_text()) or {}
    # Reject an incompatible declaration before any bench is opened, including in a base file.
    if data.pop("spec", "errata1") != "errata1":
        raise ValueError(f"{path}: unsupported spec; only OBMF-ICP 1.0.0 with Errata 1 is valid")
    base_stem = data.pop("extends", None)
    if base_stem is None:
        return data
    base_path = find_device_file(base_stem)
    if base_path is None:
        raise ValueError(f"{path}: extends {base_stem}, which is not in devices/")
    return overlay(read_device_yaml(base_path), data)


def overlay(base: dict, changes: dict) -> dict:
    """``base`` with ``changes`` applied: the one rule that ``extends`` follows.

    * a mapping is merged key by key, down to the leaves;
    * a list whose items all have a ``name`` (``channels``, ``devices``) is merged by name: an
      item that is in both is merged, a new one is added at the end;
    * any other value, a list of wires for example, replaces the one in ``base``.
    """
    merged = dict(base)
    for key, change in changes.items():
        original = merged.get(key)
        if isinstance(original, dict) and isinstance(change, dict):
            merged[key] = overlay(original, change)
        elif _is_named_list(original) and _is_named_list(change):
            merged[key] = _overlay_named(original, change)
        else:
            merged[key] = change
    return merged


def _is_named_list(value: object) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, dict) and "name" in item for item in value)
    )


def _overlay_named(base: list[dict], changes: list[dict]) -> list[dict]:
    by_name = {item["name"]: item for item in base}
    for change in changes:
        name = change["name"]
        by_name[name] = overlay(by_name[name], change) if name in by_name else change
    return list(by_name.values())


ROLES = {"producer": 0, "consumer": 1, "symmetric": 2}  # DEVICE_ROLE values, Core Table 65

# UART_PARITY and UART_FLOW_CONTROL values, Core Table 78
PARITY = {"none": 0, "odd": 1, "even": 2, "mark": 3, "space": 4}
FLOW_CONTROL = {"none": 0, "xon_xoff": 1, "rts_cts": 2, "dsr_dtr": 3}

# What the Serial channel's TX and RX pins are wired to on the bench:
#   loopback  TX goes straight back to RX, so everything the Device sends comes back to it
#   agent     TX goes to another party (a console, a test fixture) that may answer with more or
#             fewer characters than it received, and may send characters nobody asked for
UART_PEERS = ("loopback", "agent")


REGION_ACCESS = ("r", "w", "rw")  # what a Host may do with an MMIO region


@dataclass(frozen=True)
class MmioRegion:
    """One region of the MMIO window, as the vendor documents it (``mmio.regions``).

    ``stable`` says that the bytes do not change by themselves, so two reads agree.
    ``privileged`` says that a Host at its normal privilege level is refused (Status 0x41).
    """

    name: str
    address: int
    size: int
    access: str = "rw"  # "r", "w" or "rw"
    stable: bool = True
    privileged: bool = False

    @property
    def readable(self) -> bool:
        return "r" in self.access

    @property
    def writable(self) -> bool:
        return "w" in self.access


@dataclass(frozen=True)
class MmioSettings:
    """What an MMIO channel offers: a window of memory and how much one access may move.

    ``regions`` is empty for a flat window.  ``window_size_error`` is False for a part that does
    not implement MMIO_WINDOW_SIZE_ERROR.  ``trigger`` is a Short Write (``address``, ``data``)
    that makes the Device send an MMIO request of its own; None when no such trigger is known.
    """

    window_base: int = 0x1000_0000  # MMIO_WINDOW_BASE_ADDRESS
    window_size: int = 4096  # MMIO_WINDOW_SIZE
    max_read_size: int = 256  # MAX_MMIO_READ_SIZE
    max_write_size: int = 256  # MAX_MMIO_WRITE_SIZE
    regions: tuple[MmioRegion, ...] = ()
    window_size_error: bool = True
    trigger: tuple[int, bytes] | None = None

    @property
    def readable_regions(self) -> tuple[MmioRegion, ...]:
        """The regions a Host at its normal privilege can read twice with the same result: readable,
        stable and not privileged (a privileged region is refused with Status 0x41, and has its
        own cases).  The whole window when no region is listed."""
        if not self.regions:
            return (MmioRegion("window", self.window_base, self.window_size),)
        return tuple(
            region
            for region in self.regions
            if region.readable and region.stable and not region.privileged
        )

    @property
    def scratch_address(self) -> int | None:
        """R: the first ``rw`` region of at least 512 bytes that a Host at its normal privilege
        may use and that is stable, so that what was written reads back (the window base with no
        regions).  None when regions are listed and none can be written and read back."""
        if not self.regions:
            return self.window_base
        usable = (
            region
            for region in self.regions
            if region.access == "rw"
            and region.stable
            and not region.privileged
            and region.size >= SCRATCH_SIZE
        )
        return next((region.address for region in usable), None)

    def end_of_region_holding(self, address: int) -> int:
        """The last address of the region that holds ``address`` (of the window when no region
        is listed, or when none holds it)."""
        for region in self.regions:
            if region.address <= address < region.address + region.size:
                return region.address + region.size - 1
        return self.window_base + self.window_size - 1

    @property
    def privileged_regions(self) -> tuple[MmioRegion, ...]:
        return tuple(region for region in self.regions if region.privileged)


SCRATCH_SIZE = 512  # bytes of R that the MMIO cases use


def _mmio_region(channel: str, entry: dict) -> MmioRegion:
    region = MmioRegion(
        name=str(entry["name"]),
        address=int(entry["address"]),
        size=int(entry["size"]),
        access=str(entry.get("access", "rw")),
        stable=bool(entry.get("stable", True)),
        privileged=bool(entry.get("privileged", False)),
    )
    if region.access not in REGION_ACCESS:
        raise ValueError(f"channel {channel}: region {region.name}: access is r, w or rw")
    if region.size < 1:
        raise ValueError(f"channel {channel}: region {region.name}: size must be at least 1")
    return region


def mmio_settings(entry: dict) -> MmioSettings:
    """The ``window_base``, ``window_size``, ``max_read_size``, ``max_write_size``, ``regions``,
    ``window_size_error`` and ``trigger`` keys of one MMIO channel entry; each defaults to the
    value of ``MmioSettings``."""
    defaults = MmioSettings()
    name = entry["name"]
    trigger = entry.get("trigger")
    settings = MmioSettings(
        window_base=int(entry.get("window_base", defaults.window_base)),
        window_size=int(entry.get("window_size", defaults.window_size)),
        max_read_size=int(entry.get("max_read_size", defaults.max_read_size)),
        max_write_size=int(entry.get("max_write_size", defaults.max_write_size)),
        regions=tuple(_mmio_region(name, region) for region in entry.get("regions") or ()),
        window_size_error=bool(entry.get("window_size_error", defaults.window_size_error)),
        trigger=None
        if trigger is None
        else (int(trigger["address"]), bytes(trigger.get("data", b"\x01"))),
    )
    if settings.window_size < 1 or settings.max_read_size < 1 or settings.max_write_size < 1:
        raise ValueError(f"channel {name}: the window and the access sizes must be at least 1")
    if settings.window_base + settings.window_size > 1 << 32:
        raise ValueError(f"channel {name}: the window does not fit the 32-bit address space")
    window_end = settings.window_base + settings.window_size
    for region in settings.regions:
        if region.address < settings.window_base or region.address + region.size > window_end:
            raise ValueError(f"channel {name}: region {region.name} is outside the window")
    return settings


@dataclass(frozen=True)
class UartSettings:
    """What a Serial channel's UART accepts, and what its pins are wired to.

    The defaults are what the program assumes of a UART that states nothing: 9600 to 921600 baud,
    8 data bits, 1 stop bit, every parity, no flow control or XON/XOFF.  ``peer`` has no default:
    a test that needs to know how the UART is wired skips when the device config does not say.
    """

    baud_min: int = 9600
    baud_max: int = 921600
    baud_rates: tuple[int, ...] = ()  # when not empty, the only rates accepted
    data_bits: tuple[int, ...] = (8,)
    stop_bits: tuple[int, ...] = (1,)
    parity: tuple[str, ...] = tuple(PARITY)
    flow_control: tuple[str, ...] = ("none", "xon_xoff")
    peer: str | None = None
    # Optional features and sizes.  None of them has a capability bit, so the device config states
    # them; a test that needs one skips when it is missing.
    tx_buffer: int | None = None  # characters the transmit buffer holds
    rx_buffer: int | None = None  # characters the receive buffer holds
    carrier_detect: bool = False  # the Device has a carrier-detect input
    line_override: bool = False  # the Device implements RX and TX override in SERIAL_CONTROL

    def accepts_baud(self, rate: int) -> bool:
        if self.baud_rates:
            return rate in self.baud_rates
        return self.baud_min <= rate <= self.baud_max

    @property
    def lowest_baud(self) -> int:
        """The lowest rate apply accepts."""
        return min(self.baud_rates) if self.baud_rates else self.baud_min

    @property
    def highest_baud(self) -> int:
        """The highest rate apply accepts."""
        return max(self.baud_rates) if self.baud_rates else self.baud_max

    @property
    def supports_flow_control(self) -> bool:
        """True when the UART implements any flow control besides ``none``."""
        return any(name != "none" for name in self.flow_control)

    def accepts(
        self, rate: int, data_bits: int, stop_bits: int, parity_code: int, flow_control_code: int
    ) -> bool:
        """True when apply must accept this UART configuration (values as in Table 78)."""
        parity = next((name for name, code in PARITY.items() if code == parity_code), None)
        flow = next(
            (name for name, code in FLOW_CONTROL.items() if code == flow_control_code), None
        )
        return (
            self.accepts_baud(rate)
            and data_bits in self.data_bits
            and stop_bits in self.stop_bits
            and parity in self.parity
            and flow in self.flow_control
        )


PIN_ROLES = ("A", "B", "C", "D", "E")  # the names the GPIO test cases give their pins


@dataclass(frozen=True)
class GpioWiring:
    """Which pins play which part in the GPIO tests, and how the board is wired.

    ``test_pins`` gives the GPIO_INDEX of the pins the test specification calls A to E:

        A, B   outputs under test
        C, D   inputs under test that can raise interrupts
        E      an input that cannot raise interrupts (optional)

    ``loopback`` lists the wires on the board as ``(output, input)`` pairs: the output pad is
    connected to the input pad.  A bench with wires needs no lab equipment for most cases: a
    test sets an output and reads the input it is wired to, or sets an output to raise an
    interrupt on the input.  A and B each need a wire to an input that reads them back; C and D
    each need a wire from an output that drives them.
    """

    test_pins: dict[str, int]
    loopback: tuple[tuple[int, int], ...] = ()

    def reads_back(self, output: int) -> int | None:
        """The input that the wire from ``output`` goes to; ``None`` when it has no wire."""
        return next((inp for out, inp in self.loopback if out == output), None)

    def driven_by(self, input_pin: int) -> int | None:
        """The output that the wire to ``input_pin`` comes from; ``None`` when it has no wire."""
        return next((out for out, inp in self.loopback if inp == input_pin), None)


CHANNEL_NAME_SIZE = 16  # bytes of CHANNEL_NAME (Core Table 65), NUL padded
GPIO_NAME_SIZE = 32  # bytes of GPIO_NAME (Core Table 77), NUL padded


def gpio_pin_names(entry: dict) -> dict[int, str]:
    """The ``pin_names`` key of one GPIO channel entry: GPIO_NAME by GPIO_INDEX."""
    names = {int(index): str(name) for index, name in (entry.get("pin_names") or {}).items()}
    too_long = [name for name in names.values() if len(name.encode()) > GPIO_NAME_SIZE]
    if too_long:
        raise ValueError(
            f"channel {entry['name']}: pin_names: {too_long[0]!r} is over {GPIO_NAME_SIZE} bytes"
        )
    if len(set(names.values())) != len(names):
        raise ValueError(f"channel {entry['name']}: pin_names gives two pins the same name")
    return names


def gpio_wiring(entry: dict) -> GpioWiring | None:
    """The ``test_pins`` and ``loopback`` keys of one GPIO channel entry; ``None`` without them."""
    roles = entry.get("test_pins")
    wires = entry.get("loopback")
    if roles is None and wires is None:
        return None
    name = entry["name"]
    test_pins = {str(role).upper(): int(pin) for role, pin in (roles or {}).items()}
    unknown = sorted(set(test_pins) - set(PIN_ROLES))
    if unknown:
        raise ValueError(f"channel {name}: test_pins: {', '.join(unknown)} is not one of A to E")
    if test_pins and not set("ABCD") <= set(test_pins):
        raise ValueError(f"channel {name}: test_pins must name A, B, C and D")
    if len(set(test_pins.values())) != len(test_pins):
        raise ValueError(f"channel {name}: test_pins names one pin twice")
    loopback = tuple((int(wire["output"]), int(wire["input"])) for wire in (wires or ()))
    outputs = [out for out, _ in loopback]
    inputs = [inp for _, inp in loopback]
    if len(set(outputs)) != len(outputs) or len(set(inputs)) != len(inputs):
        raise ValueError(f"channel {name}: loopback: a pin is on two wires")
    if set(outputs) & set(inputs):
        raise ValueError(
            f"channel {name}: loopback: a pin is the output of one wire and the input of another"
        )
    return GpioWiring(test_pins=test_pins, loopback=loopback)


@dataclass(frozen=True)
class ExpectedChannel:
    name: str  # CHANNEL_NAME in Channel 0
    type: str  # "mmio", "gpio", "serial", "i2c_controller"
    role: str | None = None  # "producer", "consumer" or "symmetric"; None when not stated
    datagram_notify: bool = False  # gpio: interrupt notifications are command 5, not command 4
    uart: UartSettings | None = None  # serial: what the UART accepts and is wired to
    i2c: I2cSettings | None = None  # i2c_controller: speeds, options and the devices on the bus
    mmio: MmioSettings | None = None  # mmio: the window and the access sizes
    wiring: GpioWiring | None = None  # gpio: the test pins and the wires on the board
    pin_names: dict[int, str] = field(default_factory=dict)  # gpio: GPIO_NAME by GPIO_INDEX
    uses_gpio: tuple[int, ...] = ()  # GPIO_INDEX of the pads this channel takes while enabled


@dataclass(frozen=True)
class AnalyserSettings:
    """The logic analyser on the bench and what it is wired to (read with sigrok-cli).

    Channel names are the analyser's own (``D0`` to ``D7`` on most): sigrok numbers a sample's
    bits by the number in the name, and a sample holds at most eight selected channels.
    """

    driver: str  # sigrok driver, for example "fx2lafw" (sigrok-cli --scan lists them)
    pads: dict[int, str] = field(default_factory=dict)  # GPIO_INDEX -> analyser channel
    scl: str | None = None
    sda: str | None = None
    tx: str | None = None  # the Device's UART TX
    connection: str | None = None  # sigrok "conn=" (a USB bus.address, or a serial port)
    samplerate_hz: int = 4_000_000  # at least ten times the fastest SCL or UART clock
    startup_s: float = 1.0  # how long a recording needs before it is really sampling


@dataclass(frozen=True)
class UsbId:
    """``idVendor`` and ``idProduct`` of the USB device descriptor."""

    vendor_id: int
    product_id: int

    def __str__(self) -> str:
        return f"{self.vendor_id:04x}:{self.product_id:04x}"


@dataclass(frozen=True)
class DeviceConfig:
    name: str  # Channel 0 device name (OBMF_DEVICE_NAME)
    nodes: int  # OBMF-ICP nodes the Device implements
    channels: tuple[ExpectedChannel, ...]  # the layout the Device boots with
    capabilities: tuple[ExpectedChannel, ...] = ()  # superset of every supported layout
    usb_id: UsbId | None = None  # USB VID:PID; None when the config does not state it
    pci_sig_vendor_id: int | None = None  # VENDOR_ID; 0xFFFF when the vendor has no PCI-SIG ID
    vendor_region: bool = False  # the Device has a vendor-defined configuration region
    manufacturing_mode: bool = False  # the Device supports the manufacturing lock
    analyser: AnalyserSettings | None = None  # the bench's logic analyser, if the file says
    usb_hub: bool = False  # the server hub profile requires a bulk-only management interface

    @property
    def sends_datagram_notify(self) -> bool:
        """True when a GPIO channel of the boot layout sends its notifications as datagrams."""
        return any(channel.datagram_notify for channel in self.channels)

    @property
    def smbalert_pin(self) -> int | None:
        """The GPIO input wired to SMBALERT# (a target drives it, not the lab); None if none."""
        pins = (c.i2c.alert_pin for c in self.channels if c.i2c and c.i2c.alert_pin is not None)
        return next(pins, None)  # pin 0 is a pin: test for None, not for truth

    def lab_interrupt_pins(self, interrupt_pins: Sequence[int]) -> list[int]:
        """The pins of ``interrupt_pins`` that the lab drives: all but the SMBALERT# pin."""
        return [pin for pin in interrupt_pins if pin != self.smbalert_pin]

    @property
    def uart(self) -> UartSettings | None:
        """The UART settings of the first Serial channel of the boot layout; None without one."""
        return next((c.uart for c in self.channels if c.uart is not None), None)

    @property
    def mmio(self) -> MmioSettings | None:
        """The MMIO settings of the first MMIO channel of the boot layout; None without one."""
        return next((c.mmio for c in self.channels if c.mmio is not None), None)

    @property
    def gpio_wiring(self) -> GpioWiring | None:
        """The test pins and wires of the first GPIO channel that states them."""
        return next((c.wiring for c in self.channels if c.wiring is not None), None)

    @property
    def gpio_pin_names(self) -> dict[int, str]:
        """GPIO_NAME by GPIO_INDEX of the first GPIO channel that lists pin names; may be empty."""
        return next((c.pin_names for c in self.channels if c.pin_names), {})

    def consumed_channels(self) -> tuple[ExpectedChannel, ...]:
        """The channels whose role says that the Device consumes them."""
        return tuple(channel for channel in self.channels if channel.role == "consumer")


def covers(capability: ExpectedChannel, channel: ExpectedChannel) -> bool:
    """True if ``channel`` is an instance of ``capability``: same name and type, and the same
    role unless one of the two does not state a role."""
    roles_agree = capability.role is None or channel.role is None or capability.role == channel.role
    return capability.name == channel.name and capability.type == channel.type and roles_agree


def channels_outside(
    capabilities: Sequence[ExpectedChannel], layout: Sequence[ExpectedChannel]
) -> list[ExpectedChannel]:
    """The channels of ``layout`` that the capabilities do not cover.

    A capability covers one channel only: a layout with two GPIO channels needs two GPIO
    capabilities.  A capability that states its role is used before one that does not.
    """
    remaining = list(capabilities)
    outside = []
    for channel in layout:
        fitting = [capability for capability in remaining if covers(capability, channel)]
        if not fitting:
            outside.append(channel)
            continue
        remaining.remove(min(fitting, key=lambda capability: capability.role is None))
    return outside


def _names(
    entry: dict, key: str, allowed: dict | tuple, default: tuple[str, ...]
) -> tuple[str, ...]:
    names = tuple(str(name) for name in entry.get(key, default))
    unknown = [name for name in names if name not in allowed]
    if unknown:
        raise ValueError(f"uart {key}: {', '.join(unknown)} is not one of {', '.join(allowed)}")
    return names


def uart_settings(entry: dict) -> UartSettings:
    """The UART keys of one Serial channel entry; what the entry omits keeps its default."""
    defaults = UartSettings()
    rates = entry.get("baud_rates", {})
    if isinstance(rates, list):
        baud_rates, baud_min, baud_max = tuple(int(r) for r in rates), 0, 0
    else:
        baud_rates = ()
        baud_min = int(rates.get("min", defaults.baud_min))
        baud_max = int(rates.get("max", defaults.baud_max))
    flow_control = _names(entry, "flow_control", FLOW_CONTROL, defaults.flow_control)
    if "none" not in flow_control:
        raise ValueError("uart flow_control: 'none' is always supported, list it")
    peer = entry.get("peer")
    if peer is not None and peer not in UART_PEERS:
        raise ValueError(f"uart peer: {peer} is not one of {', '.join(UART_PEERS)}")
    return UartSettings(
        baud_min=baud_min,
        baud_max=baud_max,
        baud_rates=baud_rates,
        data_bits=tuple(int(bits) for bits in entry.get("data_bits", defaults.data_bits)),
        stop_bits=tuple(int(bits) for bits in entry.get("stop_bits", defaults.stop_bits)),
        parity=_names(entry, "parity", PARITY, defaults.parity),
        flow_control=flow_control,
        peer=peer,
        tx_buffer=int(entry["tx_buffer"]) if "tx_buffer" in entry else None,
        rx_buffer=int(entry["rx_buffer"]) if "rx_buffer" in entry else None,
        carrier_detect=bool(entry.get("carrier_detect", False)),
        line_override=bool(entry.get("line_override", False)),
    )


def _channel(entry: dict) -> ExpectedChannel:
    role = entry.get("role")
    if role is not None and role not in ROLES:
        raise ValueError(f"channel {entry['name']}: role must be one of {', '.join(ROLES)}")
    datagram_notify = bool(entry.get("datagram_notify", False))
    if datagram_notify and entry["type"] != "gpio":
        raise ValueError(f"channel {entry['name']}: datagram_notify is a GPIO channel key")
    gpio_keys = {"test_pins", "loopback", "pin_names"}
    if entry["type"] != "gpio" and gpio_keys & entry.keys():
        raise ValueError(f"channel {entry['name']}: {', '.join(sorted(gpio_keys))} are GPIO keys")
    uart_keys = {
        "baud_rates", "data_bits", "stop_bits", "parity", "flow_control", "peer", "tx_buffer",
        "rx_buffer", "carrier_detect", "line_override",
    }  # fmt: skip
    if entry["type"] != "serial" and uart_keys & entry.keys():
        raise ValueError(f"channel {entry['name']}: {', '.join(sorted(uart_keys))} are Serial keys")
    i2c_keys = {
        "speeds_khz", "default_speed_khz", "options", "max_arbitration_retries", "alert_pin",
        "devices",
    }  # fmt: skip
    if entry["type"] != "i2c_controller" and i2c_keys & entry.keys():
        raise ValueError(f"channel {entry['name']}: {', '.join(sorted(i2c_keys))} are I2C keys")
    mmio_keys = {
        "window_base", "window_size", "max_read_size", "max_write_size", "regions",
        "window_size_error", "trigger",
    }  # fmt: skip
    if entry["type"] != "mmio" and mmio_keys & entry.keys():
        raise ValueError(f"channel {entry['name']}: {', '.join(sorted(mmio_keys))} are MMIO keys")
    if len(str(entry["name"]).encode()) > CHANNEL_NAME_SIZE:
        raise ValueError(f"channel {entry['name']}: name is over {CHANNEL_NAME_SIZE} bytes")
    return ExpectedChannel(
        name=str(entry["name"]), type=str(entry["type"]), role=role,
        datagram_notify=datagram_notify,
        uart=uart_settings(entry) if entry["type"] == "serial" else None,
        i2c=i2c_settings(entry) if entry["type"] == "i2c_controller" else None,
        mmio=mmio_settings(entry) if entry["type"] == "mmio" else None,
        wiring=gpio_wiring(entry) if entry["type"] == "gpio" else None,
        pin_names=gpio_pin_names(entry) if entry["type"] == "gpio" else {},
        uses_gpio=tuple(int(pin) for pin in entry.get("uses_gpio", ())),
    )  # fmt: skip


def _capabilities(data: dict, channels: tuple[ExpectedChannel, ...]) -> tuple[ExpectedChannel, ...]:
    """``capabilities.channels``; the boot layout itself when the product states no superset."""
    entries = (data.get("capabilities") or {}).get("channels")
    if entries is None:
        return channels
    return tuple(_channel(entry) for entry in entries)


def _usb_id(data: dict) -> UsbId | None:
    usb = data.get("usb") or {}
    if "vendor_id" not in usb and "product_id" not in usb:
        return None
    if "vendor_id" not in usb or "product_id" not in usb:
        raise ValueError("usb: state both vendor_id and product_id, or neither")
    return UsbId(vendor_id=int(usb["vendor_id"]), product_id=int(usb["product_id"]))


def _analyser(data: dict) -> AnalyserSettings | None:
    """The ``analyser:`` section: ``driver`` and the channels the Device is wired to."""
    entry = data.get("analyser")
    if entry is None:
        return None
    if "driver" not in entry:
        raise ValueError("analyser: state the sigrok 'driver', for example fx2lafw")
    i2c = entry.get("i2c") or {}
    if bool("scl" in i2c) != bool("sda" in i2c):
        raise ValueError("analyser: i2c: state both scl and sda, or neither")
    return AnalyserSettings(
        driver=str(entry["driver"]),
        pads={int(index): str(channel) for index, channel in (entry.get("pads") or {}).items()},
        scl=i2c.get("scl"),
        sda=i2c.get("sda"),
        tx=(entry.get("uart") or {}).get("tx"),
        connection=entry.get("connection"),
        samplerate_hz=int(entry.get("samplerate_hz", AnalyserSettings.samplerate_hz)),
        startup_s=float(entry.get("startup_s", AnalyserSettings.startup_s)),
    )


def load_device_config(path: Path) -> DeviceConfig:
    """Read one device file.  ``nodes`` defaults to 1; ``name`` is required."""
    data = read_device_yaml(path)
    if "name" not in data:
        raise ValueError(f"{path}: the device config needs a 'name'")
    usb_hub = data.get("usb_hub", False)
    if not isinstance(usb_hub, bool):
        raise ValueError(f"{path}: usb_hub must be true or false")
    vendor_id = data.get("pci_sig_vendor_id")
    channels = tuple(_channel(entry) for entry in data.get("channels", ()))
    names = [channel.name for channel in channels]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"{path}: channel names must differ, {', '.join(repeated)} is used twice")
    capabilities = _capabilities(data, channels)
    if outside := channels_outside(capabilities, channels):
        names = ", ".join(channel.name for channel in outside)
        raise ValueError(f"{path}: channels {names} are not covered by 'capabilities'")
    return DeviceConfig(
        name=str(data["name"]),
        nodes=int(data.get("nodes", 1)),
        usb_hub=usb_hub,
        channels=channels,
        capabilities=capabilities,
        usb_id=_usb_id(data),
        pci_sig_vendor_id=None if vendor_id is None else int(vendor_id),
        vendor_region=bool(data.get("vendor_region", False)),
        manufacturing_mode=bool(data.get("manufacturing_mode", False)),
        analyser=_analyser(data),
    )
