# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OBMF-ICP message framing, the soft checks, the device config and the sysfs scan."""

from __future__ import annotations

from pathlib import Path

import pytest
from utils.checks import Checks
from utils.device_config import ExpectedChannel, UsbId, channels_outside, load_device_config
from utils.obmf.gpio import GpioChannel, count_interrupt_notifies
from utils.obmf.messages import (
    SHORT_READ_RESPONSE_OVERHEAD,
    SHORT_WRITE_OVERHEAD,
    byte_pattern,
    parse_message,
    short_read,
    short_write,
)
from utils.obmf.notifications import is_producer_initiated
from utils.usb.usb import Packet, UsbError, find_obmf_interfaces
from utils.vendor import VendorDesign

DEVICES = Path(__file__).parent.parent / "devices"
SIMULATORS = DEVICES / "simulator"


# ---- messages
def test_short_write_overhead_is_ten_bytes() -> None:
    assert len(short_write(0x10, bytes(5))) == 5 + SHORT_WRITE_OVERHEAD


def test_short_read_request_layout() -> None:
    # channel 0, request, Size 8; MMIO type 0, reserved, address 0x1234, length 2
    assert short_read(0x1234, 2).hex() == "000008000000341200000200"


def test_response_overhead_is_header_plus_mmio_header() -> None:
    response = parse_message(bytes([0, 0x80, 4, 0, 0, 0, 1, 2]))
    assert (response.rq_resp, response.status, response.data) == (1, 0, b"\x01\x02")
    assert SHORT_READ_RESPONSE_OVERHEAD == 6


def test_status_is_the_low_seven_bits() -> None:
    assert parse_message(bytes([1, 0x86, 0, 0])).status == 6


def test_a_message_shorter_than_its_header_is_refused() -> None:
    with pytest.raises(ValueError, match="header"):
        parse_message(b"\x00\x00")


def test_byte_pattern_does_not_repeat_every_256_bytes() -> None:
    pattern = byte_pattern(600)
    assert pattern[:256] != pattern[256:512]
    assert byte_pattern(10) == pattern[:10]


# ---- gpio notifications
def test_only_gpio_notifications_of_the_channel_are_counted() -> None:
    gpio = GpioChannel(1, 4, (1, 3), 0x200, (1, 3), 64, 64)
    transfers = [
        Packet(bytes([1, 0, 3, 0, 4, 1, 0]), 0.0),  # Interrupt Notify, channel 1
        Packet(bytes([1, 0, 3, 0, 5, 3, 0]), 0.0),  # Datagram, channel 1
        Packet(bytes([2, 0, 3, 0, 4, 1, 0]), 0.0),  # another channel
        Packet(bytes([1, 0, 3, 0, 0, 1, 0]), 0.0),  # Get Values, not a notification
        Packet(b"", 0.0),  # a zero-length packet
    ]
    assert count_interrupt_notifies(transfers, gpio) == 2


@pytest.mark.parametrize(
    ("channel_type", "command", "expected"),
    [(2, 4, True), (2, 5, True), (2, 0, False), (4, 4, True), (4, 0, False), (3, 0, True)],
)
def test_producer_initiated_commands(channel_type, command, expected) -> None:
    assert is_producer_initiated(channel_type, command) is expected


# ---- checks
def test_failed_checks_are_all_reported_together() -> None:
    check = Checks()
    check.equal("USB-001", 1, 2, "first")
    check.at_least("USB-011", 74, 74)
    check.one_of("USB-005", 5, (2, 3, 4), "bNumEndpoints")
    assert len(check.failures()) == 2
    with pytest.raises(pytest.fail.Exception) as raised:
        check.assert_all()
    assert "USB-001" in str(raised.value) and "USB-005" in str(raised.value)
    assert "2 of 3" in str(raised.value)


def test_passing_checks_do_not_fail() -> None:
    check = Checks()
    check.in_range("USB-025", 5, 1, 16)
    check.at_most("USB-026", 64, 64)
    check.true("USB-001", True, "ok")
    check.assert_all()
    assert [line.split(":")[0] for line in check.report_lines()] == [
        "USB-025 pass",
        "USB-026 pass",
        "USB-001 pass",
    ]


# ---- device config, vendor design
def test_simulator_usb_hub_device_config() -> None:
    device = load_device_config(SIMULATORS / "simulator_usb_hub.yaml")
    assert (device.name, device.nodes) == ("OBMF-ICP USB Hub App Node", 1)
    assert [c.type for c in device.channels] == ["gpio", "i2c_controller", "serial", "mmio"]
    assert device.pci_sig_vendor_id == 0xFFFF
    assert device.vendor_region


def test_example_device_config() -> None:
    device = load_device_config(DEVICES / "example_device.yaml")
    assert (device.name, device.nodes) == ("Example Device", 1)
    assert [(c.name, c.type) for c in device.channels] == [
        ("I2C", "i2c_controller"),
        ("UART", "serial"),
        ("GPIO", "gpio"),
        ("MMIO", "mmio"),
    ]
    assert device.pci_sig_vendor_id == 0xFFFF
    assert device.usb_id == UsbId(0x1234, 0xCF11)
    assert [(c.name, c.type, c.role) for c in device.capabilities] == [
        (c.name, c.type, c.role) for c in device.channels
    ]
    assert not device.vendor_region
    assert not device.manufacturing_mode
    assert all(c.role == "producer" for c in device.channels)


def test_example_device_bench_wiring() -> None:
    device = load_device_config(DEVICES / "example_device.yaml")
    assert device.uart is not None and device.uart.peer == "loopback"
    assert next(c for c in device.channels if c.type == "i2c_controller").i2c.devices == ()
    assert device.gpio_pin_names == {index: f"GPIO{index}" for index in range(12)}
    assert device.gpio_wiring is None  # nothing is wired to the pins


def test_a_channel_name_over_16_bytes_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: ABCDEFGHIJKLMNOPQ, type: gpio}\n")
    with pytest.raises(ValueError, match="over 16 bytes"):
        load_device_config(path)


def test_two_channels_with_the_same_name_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: gpio}\n  - {name: A, type: serial}\n")
    with pytest.raises(ValueError, match="must differ"):
        load_device_config(path)


def test_nodes_default_to_one(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\n")
    assert load_device_config(path).nodes == 1


def test_optional_device_config_keys_default_to_off(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\n")
    device = load_device_config(path)
    assert device.pci_sig_vendor_id is None
    assert not device.vendor_region
    assert not device.manufacturing_mode


def test_consumed_channels_are_the_ones_with_role_consumer(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text(
        "name: X\nchannels:\n"
        "  - {name: A, type: gpio, role: producer}\n"
        "  - {name: B, type: serial, role: consumer}\n"
    )
    assert [c.name for c in load_device_config(path).consumed_channels()] == ["B"]


def test_unknown_channel_role_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: gpio, role: boss}\n")
    with pytest.raises(ValueError, match="role"):
        load_device_config(path)


def test_usb_id_needs_both_halves(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nusb: {vendor_id: 0x1234}\n")
    with pytest.raises(ValueError, match="both vendor_id and product_id"):
        load_device_config(path)


def test_usb_id_is_printed_like_lsusb() -> None:
    assert str(UsbId(0x1234, 0xCF11)) == "1234:cf11"


def test_capabilities_default_to_the_boot_layout(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: gpio}\n")
    device = load_device_config(path)
    assert device.capabilities == device.channels


def test_boot_layout_outside_the_capabilities_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text(
        "name: X\nchannels:\n  - {name: A, type: gpio}\n  - {name: B, type: serial}\n"
        "capabilities:\n  channels:\n    - {name: A, type: gpio}\n"
    )
    with pytest.raises(ValueError, match="B are not covered"):
        load_device_config(path)


GPIO = ExpectedChannel("GPIO", "gpio", "producer")
UART = ExpectedChannel("UART", "serial", "producer")
I2C = ExpectedChannel("I2C", "i2c_controller", "producer")


def test_a_subset_of_the_capabilities_is_a_supported_layout() -> None:
    assert channels_outside([GPIO, UART, I2C], [I2C, GPIO]) == []


def test_a_channel_that_is_no_capability_is_reported() -> None:
    renamed = ExpectedChannel("UART2", "serial", "producer")
    assert channels_outside([GPIO, UART], [GPIO, renamed]) == [renamed]


def test_a_capability_covers_one_channel_only() -> None:
    assert channels_outside([GPIO, UART], [GPIO, GPIO]) == [GPIO]


def test_a_different_role_is_not_covered() -> None:
    consumer = ExpectedChannel("GPIO", "gpio", "consumer")
    assert channels_outside([GPIO], [consumer]) == [consumer]


def test_a_capability_without_a_role_covers_any_role() -> None:
    anything = ExpectedChannel("GPIO", "gpio")
    assert channels_outside([anything], [GPIO]) == []


def test_device_config_needs_a_name(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("nodes: 2\n")
    with pytest.raises(ValueError, match="name"):
        load_device_config(path)


def test_vendor_design_finds_an_endpoint_by_address(tmp_path: Path) -> None:
    path = tmp_path / "v.yaml"
    path.write_text("interrupt_endpoints:\n  0x83: {channel: HUB_GPIO, message: GPIO Notify}\n")
    design = VendorDesign(path)
    assert design.interrupt_endpoint_entry(0x83).channel_name == "HUB_GPIO"
    assert design.interrupt_endpoint_entry(0x84) is None


# ---- sysfs scan
def _interface(root: Path, name: str, triple: tuple[str, str, str]) -> None:
    directory = root / name
    directory.mkdir()
    for file, value in zip(("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"), triple):
        (directory / file).write_text(value + "\n")


def test_sysfs_scan_finds_only_obmf_interfaces(tmp_path: Path) -> None:
    _interface(tmp_path, "1-2.5:1.0", ("ef", "09", "01"))
    _interface(tmp_path, "1-2:1.0", ("09", "00", "00"))  # the hub itself
    (tmp_path / "usb1").mkdir()
    (found,) = find_obmf_interfaces(root=tmp_path)
    assert (found.bus, found.ports, found.interface_number) == (1, (2, 5), 0)


def _device_id(root: Path, device: str, vendor: str, product: str) -> None:
    (root / device).mkdir(exist_ok=True)
    (root / device / "idVendor").write_text(vendor + "\n")
    (root / device / "idProduct").write_text(product + "\n")


def test_sysfs_scan_keeps_only_the_device_with_the_wanted_usb_id(tmp_path: Path) -> None:
    _interface(tmp_path, "1-2:1.0", ("ef", "09", "01"))
    _interface(tmp_path, "1-3:1.0", ("ef", "09", "01"))
    _device_id(tmp_path, "1-2", "1234", "cf11")
    _device_id(tmp_path, "1-3", "1209", "0001")
    (found,) = find_obmf_interfaces(root=tmp_path, usb_id=UsbId(0x1234, 0xCF11))
    assert found.ports == (2,)
    assert find_obmf_interfaces(root=tmp_path, usb_id=UsbId(0x1234, 0x0001)) == []


def test_a_named_interface_of_another_usb_device_is_refused(tmp_path: Path) -> None:
    _interface(tmp_path, "1-3:1.0", ("ef", "09", "01"))
    _device_id(tmp_path, "1-3", "1209", "0001")
    with pytest.raises(UsbError, match=r"is device 1209:0001, .* expects 1234:cf11"):
        find_obmf_interfaces("1-3:1.0", root=tmp_path, usb_id=UsbId(0x1234, 0xCF11))


def test_sysfs_path_is_used_as_given(tmp_path: Path) -> None:
    _interface(tmp_path, "3-1:1.2", ("ef", "09", "01"))
    (found,) = find_obmf_interfaces("3-1:1.2", root=tmp_path)
    assert (found.bus, found.ports, found.interface_number) == (3, (1,), 2)
    with pytest.raises(UsbError, match="no USB interface"):
        find_obmf_interfaces("3-9:1.0", root=tmp_path)


def test_datagram_notify_is_read_from_a_gpio_channel(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text(
        "name: X\nchannels:\n"
        "  - {name: A, type: gpio, datagram_notify: true}\n"
        "  - {name: B, type: serial}\n"
    )
    assert load_device_config(path).sends_datagram_notify


def test_datagram_notify_defaults_to_off(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: gpio}\n")
    assert not load_device_config(path).sends_datagram_notify


def test_datagram_notify_on_a_channel_that_is_not_gpio_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: serial, datagram_notify: true}\n")
    with pytest.raises(ValueError, match="datagram_notify"):
        load_device_config(path)


# ---- the UART keys of a Serial channel
def serial_device(tmp_path: Path, keys: str = "") -> Path:
    path = tmp_path / "d.yaml"
    path.write_text(f"name: X\nchannels:\n  - {{name: U, type: serial{keys}}}\n")
    return path


def test_uart_defaults_are_the_programs_assumption(tmp_path: Path) -> None:
    uart = load_device_config(serial_device(tmp_path)).channels[0].uart
    assert (uart.baud_min, uart.baud_max) == (9600, 921600)
    assert uart.data_bits == (8,) and uart.stop_bits == (1,)
    assert uart.parity == ("none", "odd", "even", "mark", "space")
    assert uart.flow_control == ("none", "xon_xoff")
    assert uart.peer is None  # a test that needs the wiring skips


def test_the_simulated_hub_uart_lists_every_parity_and_flow_control_and_is_looped_back() -> None:
    uart = load_device_config(SIMULATORS / "simulator_usb_hub.yaml").channels[2].uart
    assert uart.parity == ("none", "odd", "even", "mark", "space")
    assert uart.flow_control == ("none", "xon_xoff", "rts_cts", "dsr_dtr")
    assert uart.peer == "loopback"


def test_uart_equipment_keys_default_to_absent(tmp_path: Path) -> None:
    uart = load_device_config(serial_device(tmp_path)).channels[0].uart
    assert uart.tx_buffer is None and uart.rx_buffer is None
    assert not uart.carrier_detect and not uart.line_override  # a test that needs them skips


def test_uart_equipment_keys_are_read(tmp_path: Path) -> None:
    keys = ", tx_buffer: 64, rx_buffer: 128, carrier_detect: true, line_override: true"
    device = load_device_config(serial_device(tmp_path, keys))
    uart = device.uart
    assert (uart.tx_buffer, uart.rx_buffer) == (64, 128)
    assert uart.carrier_detect and uart.line_override


def test_the_lowest_and_highest_rate_come_from_the_list_or_the_range(tmp_path: Path) -> None:
    listed = load_device_config(serial_device(tmp_path, ", baud_rates: [38400, 9600, 115200]"))
    assert (listed.uart.lowest_baud, listed.uart.highest_baud) == (9600, 115200)
    ranged = load_device_config(serial_device(tmp_path))
    assert (ranged.uart.lowest_baud, ranged.uart.highest_baud) == (9600, 921600)


def test_a_device_without_a_serial_channel_has_no_uart(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: gpio}\n")
    assert load_device_config(path).uart is None


def test_uart_baud_rates_can_be_a_list(tmp_path: Path) -> None:
    path = serial_device(tmp_path, ", baud_rates: [9600, 115200]")
    uart = load_device_config(path).channels[0].uart
    assert uart.accepts_baud(115200) and not uart.accepts_baud(19200)


def test_uart_baud_rates_can_be_a_range(tmp_path: Path) -> None:
    path = serial_device(tmp_path, ", baud_rates: {min: 1200, max: 3000000}")
    uart = load_device_config(path).channels[0].uart
    assert uart.accepts_baud(1200) and uart.accepts_baud(3000000) and not uart.accepts_baud(1199)


def test_uart_flow_control_support_follows_the_list(tmp_path: Path) -> None:
    none_only = serial_device(tmp_path, ", flow_control: [none]")
    assert not load_device_config(none_only).channels[0].uart.supports_flow_control
    hardware = serial_device(tmp_path, ", flow_control: [none, rts_cts]")
    assert load_device_config(hardware).channels[0].uart.supports_flow_control


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        (", parity: [sideways]", "parity"),
        (", flow_control: [xon_xoff]", "none"),
        (", flow_control: [none, magic]", "flow_control"),
        (", peer: console", "peer"),
    ],
)
def test_bad_uart_keys_are_refused(tmp_path: Path, keys: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load_device_config(serial_device(tmp_path, keys))


def test_uart_keys_on_a_channel_that_is_not_serial_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "d.yaml"
    path.write_text("name: X\nchannels:\n  - {name: A, type: gpio, peer: loopback}\n")
    with pytest.raises(ValueError, match="Serial keys"):
        load_device_config(path)
