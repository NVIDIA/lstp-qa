# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a test may need from the Device or the bench: the one table of skips.

A test says what it needs in a decorator, so the condition is the first thing a reader sees:

    @pytest.mark.requires("interrupt_endpoint", "datagram_notify")

and is skipped, with the reason written below, when the Device or the bench lacks it.  Every name
is a function in this file.  It returns ``None`` when the need is met and the reason for the skip
when it is not.  Its parameters are fixtures, which pytest provides by name (``device``, ``link``,
``uart`` and so on), so a requirement that only reads the device config never opens the Device.

``after=`` lists the requirements that must hold first, and are checked first.  A fixture that
needs one asks with ``require(request, "name")``.

The names are shared by the driver, wire and manual runs.  ``unit/test_requires.py`` fails
when a test names a requirement that is not here, or a requirement here is used by no test.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from utils.obmf.channel0 import MANUF_CONFIG_LOCKED, ChannelType
from utils.obmf.configuration import RUNTIME_CONFIG_SUPPORTED
from utils.obmf.defects import long_read_request
from utils.obmf.discovery import read_channel_headers, read_config_status
from utils.obmf.gpio import find_gpio_channel
from utils.obmf.gpio_config import DEFAULT_HI_Z, GPIO_DEFAULT_OUTPUT
from utils.obmf.i2c import find_i2c_controller_channel
from utils.obmf.messages import Status, send_request
from utils.obmf.serial import find_serial_channel
from utils.usb.descriptors import Direction, TransferType
from utils.usb.usb import Speed

if TYPE_CHECKING:
    from utils.device_config import DeviceConfig, MmioSettings, UartSettings
    from utils.device_i2c import I2cSettings
    from utils.obmf.gpio_config import GpioConfiguration
    from utils.obmf.gpio_pins import PinRoles
    from utils.obmf.serial_line import UartLine
    from utils.usb.descriptors import FunctionalDescriptor, InterfaceBlock
    from utils.usb.usb import WireInterface


@dataclass(frozen=True)
class Requirement:
    name: str
    unmet_reason: Callable[..., str | None]
    after: tuple[str, ...]

    def fixtures(self) -> list[str]:
        """The fixtures it reads, and those of the requirements that must hold before it."""
        names = list(inspect.signature(self.unmet_reason).parameters)
        for earlier in self.after:
            names += REQUIREMENTS[earlier].fixtures()
        return names


REQUIREMENTS: dict[str, Requirement] = {}


def requirement(*, after: tuple[str, ...] = ()) -> Callable[[Callable[..., str | None]], Callable]:
    """Add the decorated function to the table, under its own name."""

    def add(unmet_reason: Callable[..., str | None]) -> Callable[..., str | None]:
        REQUIREMENTS[unmet_reason.__name__] = Requirement(
            unmet_reason.__name__, unmet_reason, after
        )
        return unmet_reason

    return add


def unmet_reason(name: str, request: pytest.FixtureRequest) -> str | None:
    """Why the test cannot run for lack of ``name``; ``None`` when it can."""
    wanted = REQUIREMENTS[name]
    for earlier in wanted.after:
        reason = unmet_reason(earlier, request)
        if reason is not None:
            return reason
    fixtures = {
        parameter: request.getfixturevalue(parameter)
        for parameter in inspect.signature(wanted.unmet_reason).parameters
    }
    return wanted.unmet_reason(**fixtures)


def require(request: pytest.FixtureRequest, *names: str) -> None:
    """Skip the test unless every one of ``names`` is met."""
    for name in names:
        reason = unmet_reason(name, request)
        if reason is not None:
            pytest.skip(reason)


# ------------------------------------------------------------------ device file: layout and spec


@requirement()
def one_node(device: DeviceConfig) -> str | None:
    """The Device implements one OBMF-ICP node."""
    if device.nodes != 1:
        return f"the device config says {device.nodes} OBMF-ICP nodes, not 1"
    return None


@requirement()
def several_nodes(device: DeviceConfig) -> str | None:
    """The Device implements more than one OBMF-ICP node."""
    if device.nodes <= 1:
        return "the device config says the Device implements one OBMF-ICP node"
    return None


@requirement()
def pci_sig_vendor_id(device: DeviceConfig) -> str | None:
    """The device config states the PCI-SIG Vendor ID the Device reports."""
    if device.pci_sig_vendor_id is None:
        return "the device config has no pci_sig_vendor_id"
    return None


@requirement()
def vendor_region(device: DeviceConfig) -> str | None:
    """The device config says the Device has a vendor-defined configuration region."""
    if not device.vendor_region:
        return "the device config says the Device has no vendor-defined region"
    return None


@requirement()
def no_vendor_region(device: DeviceConfig) -> str | None:
    """The device config says the Device has no vendor-defined region."""
    if device.vendor_region:
        return "the device config says the Device has a vendor-defined region"
    return None


@requirement()
def consumer_channel(device: DeviceConfig) -> str | None:
    """The device config marks a channel as consumed by the Device."""
    if not device.consumed_channels():
        return "the device config marks no channel as consumed by the Device"
    return None


@requirement()
def acknowledged_notify(device: DeviceConfig) -> str | None:
    """The Device sends interrupt notifications that the host answers.

    A datagram needs no response, so a test that answers (or withholds the answer to) a Device
    request has nothing to work with.
    """
    if device.sends_datagram_notify:
        return "the device config says the Device sends GPIO notifications as datagrams"
    return None


@requirement()
def datagram_notify(device: DeviceConfig) -> str | None:
    """The device config says the GPIO channel sends notifications as datagrams.

    There is no capability bit for it (OQ-31), so the device config file declares it.
    """
    if not device.sends_datagram_notify:
        return "the device config does not set datagram_notify for the GPIO channel"
    return None


# ------------------------------------------------------------------ USB descriptors


@requirement()
def full_or_high_speed(claimed_speeds: list[Speed]) -> str | None:
    """The Device claims full speed or high speed."""
    if not {Speed.FULL, Speed.HIGH} & set(claimed_speeds):
        return "the Device claims neither full speed nor high speed"
    return None


@requirement()
def interrupt_endpoint(obmf_interface_block: InterfaceBlock) -> str | None:
    """The interface has an interrupt endpoint."""
    if not obmf_interface_block.endpoints(TransferType.INTERRUPT):
        return "the interface has no interrupt endpoint"
    return None


@requirement()
def interrupt_in(obmf_interface_block: InterfaceBlock) -> str | None:
    """The interface has an Interrupt IN endpoint."""
    if not obmf_interface_block.endpoints(TransferType.INTERRUPT, Direction.IN):
        return "the interface has no Interrupt IN endpoint"
    return None


@requirement()
def messages_longer_than_a_packet(
    functional_descriptor: FunctionalDescriptor, obmf_interface_block: InterfaceBlock
) -> str | None:
    """At least one bulk transfer limit exceeds its own endpoint's wMaxPacketSize."""
    out_size = obmf_interface_block.endpoints(TransferType.BULK, Direction.OUT)[0].w_max_packet_size
    in_size = obmf_interface_block.endpoints(TransferType.BULK, Direction.IN)[0].w_max_packet_size
    if (
        functional_descriptor.w_max_wr_transfer_size <= out_size
        and functional_descriptor.w_max_rd_transfer_size <= in_size
    ):
        return f"no message exceeds wMaxPacketSize (Bulk OUT {out_size}, Bulk IN {in_size})"
    return None


# ------------------------------------------------------------------ channels the Device lists


def _has_channel(link: WireInterface, find: Callable) -> bool:
    """True when ``find`` (a ``find_*_channel`` function) locates the channel."""
    try:
        find(link)
    except LookupError:
        return False
    return True


def _lists_channel_type(link: WireInterface, channel_type: ChannelType) -> bool:
    return any(header.type == channel_type for header in read_channel_headers(link))


def _gpio_interrupt_pins(link: WireInterface) -> tuple[int, ...]:
    try:
        return find_gpio_channel(link).interrupt_pins
    except LookupError:
        return ()


@requirement()
def gpio_channel(link: WireInterface) -> str | None:
    """The Device lists a GPIO channel."""
    if not _has_channel(link, find_gpio_channel):
        return "the Device lists no GPIO channel"
    return None


@requirement()
def serial_channel(link: WireInterface) -> str | None:
    """The Device lists a Serial channel."""
    if not _has_channel(link, find_serial_channel):
        return "the Device lists no Serial channel"
    return None


@requirement()
def i2c_controller_channel(link: WireInterface) -> str | None:
    """The Device lists an I2C Controller channel."""
    if not _has_channel(link, find_i2c_controller_channel):
        return "the Device lists no I2C Controller channel"
    return None


@requirement()
def mmio_channel(link: WireInterface) -> str | None:
    """The Device lists an MMIO channel."""
    if not _lists_channel_type(link, ChannelType.MMIO):
        return "the Device lists no MMIO channel"
    return None


@requirement()
def no_mmio_channel(link: WireInterface) -> str | None:
    """The Device lists no MMIO channel."""
    if _lists_channel_type(link, ChannelType.MMIO):
        return "the Device lists an MMIO channel"
    return None


@requirement()
def mmio_scratch_region(mmio_config: MmioSettings) -> str | None:
    """The device config has a region of the MMIO window that can be written and read back
    (no regions listed means the whole window can)."""
    if mmio_config.scratch_address is None:
        return "no read/write region of at least 512 bytes in the device config"
    return None


@requirement()
def mmio_readable_region(mmio_config: MmioSettings) -> str | None:
    """The device config has a stable region that a Host can read (the whole window when no
    region is listed)."""
    if not mmio_config.readable_regions:
        return "no stable, readable region in the device config"
    return None


@requirement()
def mmio_window_size_error(mmio_config: MmioSettings) -> str | None:
    """The part implements MMIO_WINDOW_SIZE_ERROR (device config ``window_size_error``)."""
    if not mmio_config.window_size_error:
        return "the device config says the part does not implement MMIO_WINDOW_SIZE_ERROR"
    return None


@requirement()
def mmio_privileged_regions(mmio_config: MmioSettings) -> str | None:
    """The device config lists a region that a Host at normal privilege is refused."""
    if not mmio_config.privileged_regions:
        return "the device config lists no privileged MMIO region"
    return None


@requirement()
def mmio_request_trigger(mmio_config: MmioSettings) -> str | None:
    """The device config names a write that makes the Device send an MMIO request."""
    if mmio_config.trigger is None:
        return "the device config names no trigger for a Device-initiated MMIO request"
    return None


@requirement()
def several_channels(link: WireInterface) -> str | None:
    """The Device lists at least two channels."""
    if len(read_channel_headers(link)) < 2:
        return "the Device lists fewer than two channels"
    return None


@requirement()
def producer_only_layout(link: WireInterface) -> str | None:
    """Every listed channel has DEVICE_ROLE 0 (Producer)."""
    if any(header.role != 0 for header in read_channel_headers(link)):
        return "the Device lists a channel that is not a Producer"
    return None


@requirement()
def channel0_without_long_transactions(link: WireInterface) -> str | None:
    """Channel 0 does not implement MMIO Long Read (it answers it with an error)."""
    if send_request(link, long_read_request()).status == Status.SUCCESS:
        return "Channel 0 implements MMIO Long Read"
    return None


# ------------------------------------------------------------------ Channel 0 and manufacturing


@requirement()
def manufacturing_mode(device: DeviceConfig) -> str | None:
    """The device config says the Device supports the manufacturing lock."""
    if not device.manufacturing_mode:
        return "the device config says the Device has no manufacturing lock"
    return None


@requirement()
def no_manufacturing_mode(device: DeviceConfig) -> str | None:
    """The device config says the Device has no manufacturing lock."""
    if device.manufacturing_mode:
        return "the device config says the Device supports the manufacturing lock"
    return None


@requirement(after=("manufacturing_mode",))
def unlocked_device(link: WireInterface) -> str | None:
    """MANUF_CONFIG_LOCKED reads 0.

    The Device has no way back into manufacturing mode (decision 2026-11-26), so a unit that was
    locked by an earlier run stays locked.  The simulator builds a new Device for every test and
    always passes.
    """
    if read_config_status(link) & MANUF_CONFIG_LOCKED:
        return "MANUF_CONFIG_LOCKED reads 1: the Device cannot be unlocked"
    return None


@requirement(after=("manufacturing_mode",))
def manufacturing_lock_allowed(pytestconfig: pytest.Config) -> str | None:
    """The run may lock the Device: the simulator, or --allow-manufacturing-lock.

    The lock may be permanent on a Device that persists it, so a bench run has to ask for it.
    """
    if not run_may_lock_the_device(pytestconfig):
        return "this test locks the Device; pass --allow-manufacturing-lock to run it"
    return None


def run_may_lock_the_device(pytestconfig: pytest.Config) -> bool:
    return bool(
        pytestconfig.getoption("--simulator")
        or pytestconfig.getoption("--allow-manufacturing-lock")
    )


@requirement()
def runtime_config_supported(link: WireInterface) -> str | None:
    """CONFIG_STATUS says the Device takes runtime configuration (bit 2 is 1)."""
    if not read_config_status(link) & RUNTIME_CONFIG_SUPPORTED:
        return "CONFIG_STATUS says the Device does not support runtime configuration"
    return None


@requirement()
def no_runtime_config_support(link: WireInterface) -> str | None:
    """CONFIG_STATUS says the Device takes no runtime configuration (bit 2 is 0)."""
    if read_config_status(link) & RUNTIME_CONFIG_SUPPORTED:
        return "CONFIG_STATUS says the Device supports runtime configuration"
    return None


# ------------------------------------------------------------------ GPIO


@requirement(after=("interrupt_in",))
def gpio_interrupts(link: WireInterface) -> str | None:
    """A GPIO channel has an input that can raise interrupts."""
    if not _gpio_interrupt_pins(link):
        return "no GPIO channel has an input that can raise interrupts"
    return None


@requirement(after=("gpio_interrupts",))
def more_interrupt_pins_than_one_transfer(
    link: WireInterface, functional_descriptor: FunctionalDescriptor, device: DeviceConfig
) -> str | None:
    """A GPIO channel has more interrupt pins than one Interrupt IN transfer names, not counting
    the SMBALERT# pin, which the lab does not drive."""
    pins_per_transfer = (functional_descriptor.w_max_rd_interrupt_size - 5) // 2
    if len(device.lab_interrupt_pins(_gpio_interrupt_pins(link))) <= pins_per_transfer:
        return f"the GPIO channel has no more than {pins_per_transfer} interrupt pins to drive"
    return None


@requirement()
def input_without_interrupts(pins: PinRoles) -> str | None:
    """The Device has an input pin (E) that cannot raise interrupts."""
    if pins.e is None:
        return "every input pin of the Device can raise an interrupt"
    return None


@requirement()
def hi_z_default(configuration: GpioConfiguration, pins: PinRoles) -> str | None:
    """The Device accepts GPIO_DEFAULT_OUTPUT 0x02 (Hi-Z).

    There is no capability bit for it in the specification, so the requirement tries the value
    and reads CONFIGURATION_VALID.  The shipped configuration is put back by ``configuration``.
    """
    configuration.set(pins.a, GPIO_DEFAULT_OUTPUT, DEFAULT_HI_Z)
    configuration.apply()
    if not configuration.configuration_valid():
        return "the Device rejects GPIO_DEFAULT_OUTPUT 0x02 (Hi-Z)"
    return None


# ------------------------------------------------------------------ Serial


@requirement()
def serial_line_override(device: DeviceConfig) -> str | None:
    """The device config says the Serial channel offers RX and TX line override."""
    if device.uart is None or not device.uart.line_override:
        return "the device config does not set line_override for the Serial channel"
    return None


@requirement()
def agent_peer(uart: UartSettings) -> str | None:
    """TX goes to another party (device config ``peer: agent``)."""
    if uart.peer != "agent":
        return "the device config does not say peer: agent"
    return None


@requirement()
def loopback_peer(uart: UartSettings) -> str | None:
    """TX is wired back to RX (device config ``peer: loopback``)."""
    if uart.peer != "loopback":
        return "the device config does not say peer: loopback"
    return None


@requirement(after=("agent_peer",))
def receive_buffer(uart: UartSettings) -> str | None:
    """``rx_buffer`` is set.  The peer is an agent because a loopback can only put characters on
    RX by transmitting, and a test cannot then tell what it sent from what it received."""
    if uart.rx_buffer is None:
        return "the device config does not set rx_buffer, so the buffer size is unknown"
    return None


@requirement(after=("agent_peer",))
def flow_control(uart: UartSettings, uart_line: UartLine) -> str | None:
    """A flow control is listed, ``tx_buffer`` is set, and the peer can hold TX."""
    if not uart.supports_flow_control:
        return "the device config lists no flow control other than none"
    if uart.tx_buffer is None:
        return "the device config does not set tx_buffer, so the buffer size is unknown"
    if not hasattr(uart_line.agent, "hold_transmitter"):
        return "this bench's UART peer cannot hold the transmitter"
    return None


@requirement(after=("agent_peer",))
def carrier_detect(uart: UartSettings, uart_line: UartLine) -> str | None:
    """The Device supports carrier detect and the peer can drop the carrier."""
    if not uart.carrier_detect:
        return "the device config does not set carrier_detect"
    if not hasattr(uart_line.agent, "drop_carrier"):
        return "this bench's UART peer cannot drop the carrier"
    return None


@requirement(after=("agent_peer",))
def line_override(uart: UartSettings, uart_line: UartLine) -> str | None:
    """The Device offers line override and the peer can sample the lines."""
    if not uart.line_override:
        return "the device config does not set line_override"
    if not hasattr(uart_line.agent, "line_is_high"):
        return "this bench's UART peer cannot sample the UART lines"
    return None


# ------------------------------------------------------------------ I2C Controller


@requirement()
def bus_recovery(i2c_settings: I2cSettings) -> str | None:
    """``options.bus_recovery`` is set (I2C_CONTROLLER_OPTIONS bit 0)."""
    if not i2c_settings.bus_recovery:
        return "the device config does not set options.bus_recovery"
    return None


@requirement()
def auto_bus_recovery(i2c_settings: I2cSettings) -> str | None:
    """``options.auto_bus_recovery`` is set (I2C_CONTROLLER_OPTIONS bit 1)."""
    if not i2c_settings.auto_bus_recovery:
        return "the device config does not set options.auto_bus_recovery"
    return None


@requirement()
def bus_override(i2c_settings: I2cSettings) -> str | None:
    """``options.bus_override`` is set (I2C_CONTROLLER_OPTIONS bit 2)."""
    if not i2c_settings.bus_override:
        return "the device config does not set options.bus_override"
    return None


@requirement()
def host_notify(i2c_settings: I2cSettings) -> str | None:
    """``options.host_notify`` is set (I2C_CONTROLLER_OPTIONS bit 3)."""
    if not i2c_settings.host_notify:
        return "the device config does not set options.host_notify"
    return None


@requirement()
def bus_timeouts(i2c_settings: I2cSettings) -> str | None:
    """``options.bus_timeouts`` is set (SCL and SDA low timeout fields)."""
    if not i2c_settings.bus_timeouts:
        return "the device config does not set options.bus_timeouts"
    return None


@requirement()
def glitch_filter(i2c_settings: I2cSettings) -> str | None:
    """``options.glitch_filter`` is set (GLITCH_FILTER_WIDTH_NS field)."""
    if not i2c_settings.glitch_filter:
        return "the device config does not set options.glitch_filter"
    return None


@requirement()
def multi_controller(i2c_settings: I2cSettings) -> str | None:
    """``max_arbitration_retries`` is above 0: other controllers can share the bus."""
    if not i2c_settings.multi_controller:
        return "the device config sets max_arbitration_retries to 0: a single controller"
    return None


@requirement()
def smbalert(i2c_settings: I2cSettings) -> str | None:
    """``alert_pin`` names the GPIO input wired to SMBALERT#."""
    if i2c_settings.alert_pin is None:
        return "the device config has no alert_pin: SMBALERT# is not wired"
    return None


# ------------------------------------------------------------------ equipment (manual runs)


@requirement()
def pulse_generator(lab_pin_driver) -> str | None:
    """The lab's pin driver can make a pulse of a given width."""
    if not hasattr(lab_pin_driver, "pulse_high"):
        return "the pin driver cannot make a pulse of a given width"
    return None


@requirement()
def timed_pulses(pin_driver) -> str | None:
    """The pin driver of a driver run can make a pulse of a given width."""
    if not hasattr(pin_driver, "pulse_high"):
        return "the pin driver cannot make a pulse of a given width: a gpioset start is too slow"
    return None


@requirement()
def timed_faults(i2c_fixture) -> str | None:
    """The I2C fixture's faults take time, so a wait for a timeout can be measured."""
    if not i2c_fixture.faults_take_time:
        return "the simulated bus times out at once; no time passes on it"
    return None
