# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Linux-side helpers of the driver run: sysfs, the kernel log, usbmon and stty.

The inputs are authored to follow the formats the kernel documents (sysfs layout of the
auxiliary bus, ``Documentation/usb/usbmon.rst``, GNU ``stty -a``), not captured from a machine
with the driver loaded; the driver's own log texts come from its source.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from utils.driver import channel_number
from utils.obmf.channel0 import ChannelType
from utils.linux.kernel_log import KernelLog, KernelLogError, driver_lines, lines_after, usb_resets
from utils.linux.mmio_window import MmioWindow, find_mmio_channel, find_mmio_window
from utils.linux.sysfs import Sysfs
from utils.linux.usbmon import UsbmonCapture, device_number, in_transfers_of, packets_of, parse_line
from utils.uart.tty import TtySettings, parse_stty
from utils.usb.usb import UsbError, UsbLocation

LOCATION = UsbLocation(bus=1, ports=(2,), sysfs_name="1-2:1.2")


# ---------------------------------------------------------------------------------- sysfs


def lay_out_function(
    root: Path, name: str, *, channel: int | None, children: tuple[str, ...] = ()
) -> Path:
    """Create ``obmf.<kind>.<id>`` below the interface and link it from the auxiliary bus."""
    interface = root / "devices/pci0/usb1/1-2/1-2:1.2"
    function = interface / name
    function.mkdir(parents=True)
    if channel is not None:
        (function / "channel").write_text(f"{channel}\n")
    for child in children:
        (function / child).mkdir(parents=True)
    bus = root / "bus/auxiliary/devices"
    bus.mkdir(parents=True, exist_ok=True)
    (bus / name).symlink_to(function)
    (root / "bus/usb/devices").mkdir(parents=True, exist_ok=True)
    link = root / "bus/usb/devices/1-2:1.2"
    if not link.exists():
        link.symlink_to(interface)
    return function


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    lay_out_function(tmp_path, "obmf.i2c.0", channel=1, children=("i2c-7",))
    lay_out_function(tmp_path, "obmf.serial.0", channel=2, children=("tty/ttyOBMF0",))
    lay_out_function(tmp_path, "obmf.gpio.0", channel=3, children=("gpiochip4",))
    other = tmp_path / "devices/pci0/usb1/1-3/1-3:1.2/obmf.gpio.1"
    other.mkdir(parents=True)
    (tmp_path / "bus/auxiliary/devices/obmf.gpio.1").symlink_to(other)
    return tmp_path


def test_the_function_devices_are_the_ones_below_the_interface(tree: Path) -> None:
    devices = Sysfs(tree).function_devices(LOCATION)

    assert [(d.name, d.kind, d.channel) for d in devices] == [
        ("obmf.gpio.0", "gpio", 3),
        ("obmf.i2c.0", "i2c", 1),
        ("obmf.serial.0", "serial", 2),
    ]  # obmf.gpio.1 belongs to another device (1-3) and is not here


def test_the_channel_number_is_the_one_of_the_function_device_of_that_type(tree: Path) -> None:
    sysfs = Sysfs(tree)

    assert channel_number(LOCATION, ChannelType.I2C_CONTROLLER, sysfs) == 1
    assert channel_number(LOCATION, ChannelType.SERIAL, sysfs) == 2
    assert channel_number(LOCATION, ChannelType.GPIO, sysfs) == 3


def test_a_channel_the_driver_did_not_expose_has_no_number(tree: Path) -> None:
    with pytest.raises(pytest.fail.Exception, match="0 mmio channel"):
        channel_number(LOCATION, ChannelType.MMIO, Sysfs(tree))


def test_each_function_device_says_what_it_became(tree: Path) -> None:
    sysfs = Sysfs(tree)

    assert sysfs.gpiochips(LOCATION) == ["gpiochip4"]
    assert sysfs.i2c_adapters(LOCATION) == [7]
    assert sysfs.ttys(LOCATION) == ["/dev/ttyOBMF0"]


def test_the_mmio_window_is_the_node_below_its_function_device(tmp_path: Path) -> None:
    lay_out_function(tmp_path, "obmf.mmio.3", channel=4, children=("misc/obmf-mmio3",))
    sysfs = Sysfs(tmp_path)

    assert sysfs.mmio_nodes(LOCATION) == ["/dev/obmf-mmio3"]
    assert find_mmio_window(LOCATION, sysfs) == MmioWindow("/dev/obmf-mmio3")
    assert sysfs.exposed_channels(LOCATION) == [4]


def test_no_mmio_function_device_means_no_window(tree: Path) -> None:
    assert find_mmio_window(LOCATION, Sysfs(tree)) is None
    assert find_mmio_channel(LOCATION, Sysfs(tree)) is None


def test_the_mmio_channel_is_the_number_in_its_function_device(tmp_path: Path) -> None:
    lay_out_function(tmp_path, "obmf.mmio.3", channel=4, children=("misc/obmf-mmio3",))

    assert find_mmio_channel(LOCATION, Sysfs(tmp_path)) == 4


def test_a_window_is_read_and_written_at_an_offset_from_its_start(tmp_path: Path) -> None:
    node = tmp_path / "window"
    node.write_bytes(bytes(range(32)))
    window = MmioWindow(str(node))

    window.write(4, b"\xaa\xbb")

    assert window.read(2, 6) == bytes([2, 3, 0xAA, 0xBB, 6, 7])


def test_a_write_to_a_node_that_has_gone_is_an_error_not_a_new_file(tmp_path: Path) -> None:
    gone = tmp_path / "obmf-mmio0"

    with pytest.raises(FileNotFoundError):
        MmioWindow(str(gone)).write(0, b"\x01")
    assert not gone.exists()


def test_the_exposed_channels_are_the_numbers_the_devices_name(tree: Path) -> None:
    assert Sysfs(tree).exposed_channels(LOCATION) == [1, 2, 3]


def test_a_function_device_with_no_channel_attribute_is_not_evidence_of_a_channel(
    tmp_path: Path,
) -> None:
    lay_out_function(tmp_path, "obmf.i2c.0", channel=None)

    assert Sysfs(tmp_path).exposed_channels(LOCATION) == []
    assert [d.name for d in Sysfs(tmp_path).function_devices(LOCATION)] == ["obmf.i2c.0"]


def test_the_bound_driver_is_read_from_the_driver_link(tmp_path: Path) -> None:
    lay_out_function(tmp_path, "obmf.i2c.0", channel=1)
    sysfs = Sysfs(tmp_path)
    assert sysfs.bound_driver(LOCATION) is None
    driver = tmp_path / "bus/usb/drivers/obmf"
    driver.mkdir(parents=True)
    (tmp_path / "devices/pci0/usb1/1-2/1-2:1.2/driver").symlink_to(driver)

    assert sysfs.bound_driver(LOCATION) == "obmf"
    assert sysfs.driver_is_bound(LOCATION)


def test_unbind_and_bind_write_the_interface_name_to_the_drivers_files(tmp_path: Path) -> None:
    driver = tmp_path / "bus/usb/drivers/obmf"
    driver.mkdir(parents=True)
    sysfs = Sysfs(tmp_path)

    sysfs.unbind(LOCATION)
    sysfs.bind(LOCATION)

    assert (driver / "unbind").read_text() == "1-2:1.2"
    assert (driver / "bind").read_text() == "1-2:1.2"


def test_the_bulk_packet_size_is_read_in_hex_for_the_asked_direction(tmp_path: Path) -> None:
    interface = lay_out_function(tmp_path, "obmf.i2c.0", channel=1).parent
    for endpoint, kind, way, size in [
        ("ep_82", "Bulk", "in", "0200"),
        ("ep_01", "Bulk", "out", "0040"),
        ("ep_83", "Interrupt", "in", "0010"),
    ]:
        (interface / f"ep_{endpoint[3:]}").mkdir()
        (interface / f"ep_{endpoint[3:]}/type").write_text(kind + "\n")
        (interface / f"ep_{endpoint[3:]}/direction").write_text(way + "\n")
        (interface / f"ep_{endpoint[3:]}/wMaxPacketSize").write_text(size + "\n")
    sysfs = Sysfs(tmp_path)

    assert sysfs.bulk_packet_size(LOCATION, "in") == 512
    assert sysfs.bulk_packet_size(LOCATION, "out") == 64


def test_an_interface_without_bulk_endpoints_has_no_packet_size(tmp_path: Path) -> None:
    lay_out_function(tmp_path, "obmf.i2c.0", channel=1)

    with pytest.raises(LookupError, match="Bulk IN"):
        Sysfs(tmp_path).bulk_packet_size(LOCATION, "in")


# ------------------------------------------------------------------------------ kernel log

LOG = [
    "usb 1-2: new high-speed USB device number 5 using xhci_hcd",
    "obmf-qa mark 1 7f",
    "obmf 1-2:1.2: malformed message: size 5 does not match the header",
    "obmf 1-3:1.2: transport failed: -71, device stopped",
    "usb 1-2: reset high-speed USB device number 5 using xhci_hcd",
    "usb 1-23: reset high-speed USB device number 6 using xhci_hcd",
    "obmf 1-2:1.2: transport failed: -108, device stopped",
]


def test_the_lines_after_a_mark_are_cut_at_its_last_occurrence() -> None:
    assert lines_after(LOG, "obmf-qa mark 1") == LOG[2:]


def test_lines_after_a_missing_mark_is_every_line_and_the_log_refuses_that() -> None:
    assert lines_after(LOG, "obmf-qa mark 9") == LOG


def test_since_a_mark_that_is_not_in_the_log_fails_instead_of_returning_old_lines(
    tmp_path: Path,
) -> None:
    dmesg = tmp_path / "dmesg"
    dmesg.write_text("#!/bin/sh\nprintf 'an old line\\n'\n")
    dmesg.chmod(0o755)
    log = KernelLog(dmesg=[str(dmesg)], kmsg=tmp_path / "kmsg")

    with pytest.raises(KernelLogError, match="not in the kernel log"):
        log.since("obmf-qa mark 9 ff")


def test_dmesg_is_run_in_the_c_locale_so_that_its_errors_can_be_read(tmp_path: Path) -> None:
    dmesg = tmp_path / "dmesg"
    dmesg.write_text('#!/bin/sh\necho "locale is $LC_ALL"\n')
    dmesg.chmod(0o755)

    assert KernelLog(dmesg=[str(dmesg)]).lines() == ["locale is C"]


def test_the_driver_lines_of_one_interface_lose_their_prefix() -> None:
    assert driver_lines(LOG, "1-2:1.2") == [
        "malformed message: size 5 does not match the header",
        "transport failed: -108, device stopped",
    ]


def test_a_reset_of_one_device_is_not_a_reset_of_a_device_with_the_same_prefix() -> None:
    assert usb_resets(LOG, "1-2") == [LOG[4]]


def test_the_kernel_log_marks_with_unique_lines_and_reads_after_them(tmp_path: Path) -> None:
    # A regular file stands in for /dev/kmsg, so it only holds the mark; the stand-in dmesg
    # prints a log with that mark in the middle, the way the kernel would have it.
    kmsg = tmp_path / "kmsg"
    dmesg = tmp_path / "dmesg"
    log = KernelLog(dmesg=[str(dmesg)], kmsg=kmsg)

    first = log.mark()
    second = log.mark()
    dmesg.write_text(f"#!/bin/sh\nprintf 'before\\n{first}\\nafter\\n{second}\\n'\n")
    dmesg.chmod(0o755)

    assert first != second
    assert kmsg.read_text() == second + "\n"
    assert log.since(first) == ["after", second]


# ------------------------------------------------------------------------------- usbmon

DEVICE = 5
SAMPLE = """\
ffff8a1c3b2d1a80 1000000 S Co:1:005:0 s 02 01 0000 0081 0000 0
ffff8a1c3b2d1a80 1000050 C Co:1:005:0 0 0
ffff8a1c3b2d1b00 1000100 S Bo:1:005:1 -115 12 = 01000800 00000600
ffff8a1c3b2d1b00 1000200 C Bo:1:005:1 0 12 >
ffff8a1c3b2d1b40 1000300 S Bi:1:005:2 -115 512 <
ffff8a1c3b2d1b40 1002300 C Bi:1:005:2 0 8 = 01800400 00000000
ffff8a1c3b2d1b80 1002400 S Bi:1:005:2 -115 512 <
ffff8a1c3b2d1bc0 1002500 C Ii:1:005:3 0 4 = 12000000
ffff8a1c3b2d1c00 1002600 S Bo:1:009:1 -115 4 = deadbeef
not a usbmon line
"""


def events():
    return [event for line in SAMPLE.splitlines() if (event := parse_line(line))]


def test_lines_that_are_not_events_are_dropped() -> None:
    assert len(events()) == 9


def test_a_control_setup_is_decoded_into_its_eight_bytes() -> None:
    setup = events()[0]

    assert (setup.transfer, setup.direction, setup.event) == ("C", "o", "S")
    assert setup.setup == b"\x02\x01\x00\x00\x81\x00\x00\x00"


def test_a_data_line_gives_its_bytes_and_its_real_length() -> None:
    out = events()[2]

    assert (out.event, out.length, out.data) == ("S", 12, bytes.fromhex("0100080000000600"))


def test_the_packets_of_one_device_are_sorted_into_lists() -> None:
    lists = packets_of(events(), bus=1, device=DEVICE, start_us=1_000_000)

    assert [p.data for p in lists["control"]] == [b"\x02\x01\x00\x00\x81\x00\x00\x00"]
    assert [(p.length, p.data[:4]) for p in lists["bulk_out"]] == [(12, b"\x01\x00\x08\x00")]
    assert [p.length for p in lists["bulk_in"]] == [8]
    assert [p.data for p in lists["interrupt_in"]] == [bytes.fromhex("12000000")]
    assert lists["bulk_in"][0].timestamp_s == pytest.approx(0.0023)


def test_a_bulk_out_longer_than_what_usbmon_kept_still_reports_its_length() -> None:
    long = parse_line(
        "ffff8a1c3b2d1b00 1000100 S Bo:1:005:1 -115 600 = "
        + " ".join(["01020304"] * 8)  # usbmon keeps 32 bytes
    )

    (packet,) = packets_of([long], 1, DEVICE)["bulk_out"]

    assert (packet.length, len(packet.data)) == (600, 32)


def test_the_bulk_in_transfers_pair_a_submit_with_its_completion_by_tag() -> None:
    first, second = in_transfers_of(events(), 1, DEVICE, start_us=1_000_000)

    assert (first.submitted_s, first.completed_s, first.status) == (0.0003, 0.0023, 0)
    assert (second.submitted_s, second.completed_s, second.status) == (0.0024, None, None)


def test_the_capture_says_it_cannot_see_a_zero_length_packet() -> None:
    assert UsbmonCapture.shows_zero_length_packets is False


def test_the_device_number_is_the_devnum_of_the_usb_device(tmp_path: Path) -> None:
    (tmp_path / "1-2").mkdir()
    (tmp_path / "1-2/devnum").write_text("5\n")

    assert device_number(LOCATION, tmp_path) == 5
    with pytest.raises(UsbError, match="cannot read the device number"):
        device_number(UsbLocation(1, (3,), "1-3:1.2"), tmp_path)


def test_a_capture_without_usbmon_says_how_to_get_it(tmp_path: Path) -> None:
    with (
        pytest.raises(UsbError, match="debugfs"),
        UsbmonCapture(LOCATION, root=tmp_path, binary_root=tmp_path),
    ):
        pass


# ---------------------------------------------------------------------------------- stty

STTY_8N1 = """\
speed 115200 baud; rows 0; columns 0; line = 0;
intr = ^C; quit = ^\\; erase = ^?;
-parenb -parodd -cmspar cs8 -hupcl -cstopb cread clocal -crtscts
-ignbrk -brkint -ignpar -parmrk -inpck -istrip -inlcr -igncr -icrnl -ixon -ixoff
"""

STTY_7E2_RTSCTS = """\
speed 9600 baud; rows 0; columns 0; line = 0;
parenb -parodd -cmspar cs7 -hupcl cstopb cread clocal crtscts
-ixon -ixoff
"""


def test_stty_8n1_without_flow_control() -> None:
    assert parse_stty(STTY_8N1) == TtySettings(115200, 8, 1, "none", "none")


def test_stty_7e2_with_rts_cts() -> None:
    assert parse_stty(STTY_7E2_RTSCTS) == TtySettings(9600, 7, 2, "even", "rts_cts")


@pytest.mark.parametrize(
    ("flags", "parity"),
    [
        ("parenb parodd -cmspar", "odd"),
        ("parenb -parodd -cmspar", "even"),
        ("parenb parodd cmspar", "mark"),
        ("parenb -parodd cmspar", "space"),
    ],
)
def test_stty_parity_flags(flags: str, parity: str) -> None:
    assert parse_stty(f"speed 9600 baud;\n{flags} cs8 -cstopb\n").parity == parity


def test_stty_xon_xoff_is_software_flow_control() -> None:
    assert parse_stty("speed 9600 baud;\ncs8 -crtscts ixon ixoff\n").flow_control == "xon_xoff"


def test_output_with_no_speed_is_refused() -> None:
    with pytest.raises(ValueError, match="no 'speed N baud'"):
        parse_stty("cs8 -cstopb")


def test_the_driver_is_loaded_when_the_kernel_has_a_usb_driver_of_that_name(tmp_path) -> None:
    sysfs = Sysfs(tmp_path)
    assert not sysfs.driver_is_loaded()

    (tmp_path / "bus/usb/drivers/obmf").mkdir(parents=True)

    assert sysfs.driver_is_loaded()
