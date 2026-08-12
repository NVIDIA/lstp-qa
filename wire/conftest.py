# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Pytest wiring for the raw (libusb) LSTP QA extension.
#
# CLI:
#   --board <name>        reuse the board YAML from the driver suite
#   --usb-path <name>     optional sysfs basename to disambiguate devices
#   --transport {libusb}  wire transport (driver path stays in the parent suite)
#   --target {real}       device under test (emulated target lands in a later phase)
#
# Run from this directory:
#   sudo .venv/bin/pytest wire -v --board HELLOWORLD547
#
# The wire path detaches the kernel ``lstp`` driver to claim the interface, so
# it MUST NOT run concurrently with the driver suite on the same device. A udev
# rule granting access to the claimed interface avoids running pytest as root.

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

# The wire extension shares the board-YAML loader with the driver suite
# (board_config lives one directory up). It's imported directly -- not via
# lstp_test -- so the wire path stays dependency-light and never pulls in the
# driver-integration deps (spidev/smbus2/pyserial). Put the parent dir on the
# path so the shared module resolves when the suite runs from wire/.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _device_results import report_details  # noqa: E402
from board_config import BOARDS, read_board_cfg  # noqa: E402

_config = None


def _add(parser, *args, **kwargs) -> None:
    """addoption that tolerates the parent suite already registering it."""
    try:
        parser.addoption(*args, **kwargs)
    except ValueError:
        pass


def pytest_configure(config):
    global _config
    _config = config
    for marker in (
        "transport(name): wire transport this test targets (libusb)",
        "target(name): device under test (real, emulated)",
        "faults: device->host fault injection (requires the emulated target)",
        "destructive: mutates persistent/OTP device state; needs --allow-destructive",
        "slow: long-running (soak/stress) test",
        "stress: high-volume stress/fuzz test",
    ):
        config.addinivalue_line("markers", marker)


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report):
    """Print attached detail lines below the test result."""
    report_details(_config, report)


def pytest_addoption(parser):
    _add(parser, "--board", required=False, help="Board name for expected config")
    _add(
        parser,
        "--usb-path",
        action="store",
        default=None,
        metavar="PATH",
        help="Optional sysfs basename to disambiguate multiple LSTP devices",
    )
    _add(
        parser,
        "--transport",
        action="store",
        default="libusb",
        choices=["libusb"],
        metavar="NAME",
        help="Wire transport (driver path is covered by the parent suite)",
    )
    _add(
        parser,
        "--deviations-report",
        action="store",
        default=None,
        metavar="PATH",
        help="Write this run's per-finding deviation record to PATH as JSON",
    )
    _add(
        parser,
        "--target",
        action="store",
        default="real",
        choices=["real"],
        metavar="NAME",
        help="Device under test (emulated target arrives in a later phase)",
    )
    _add(
        parser,
        "--wire-vid",
        action="store",
        default=None,
        metavar="HEX",
        help="Override the USB vendor id used to find the LSTP interface "
        "(e.g. 0955 or 0424). Defaults to the board YAML's usb_vid; if neither "
        "is set, matches by interface descriptor across any vendor",
    )
    _add(
        parser,
        "--allow-destructive",
        action="store_true",
        default=False,
        help="Opt in to tests that mutate persistent or one-time-programmable "
        "device state (e.g. config lock). Off by default; such tests skip.",
    )
    _add(
        parser,
        "--stress-iters",
        action="store",
        type=int,
        default=200,
        metavar="N",
        help="Iteration count for stress/soak/fuzz tests (default: 200)",
    )
    _add(
        parser,
        "--soak-seconds",
        action="store",
        type=int,
        default=0,
        metavar="SECS",
        help="Wall-clock duration for the SADD 'soak' profile of parametrized "
        "soak tests (e.g. MLTI-001 concurrent, STRS-004 fuzz). 0 (default) uses "
        "each test's SADD figure (e.g. 30 min / 1 h); the unmarked 'smoke' "
        "profile stays short and ignores this.",
    )
    _add(
        parser,
        "--soak-cycles",
        action="store",
        type=int,
        default=0,
        metavar="N",
        help="Cycle count for the SADD 'soak' profile of STRS-002 reset cycling. "
        "0 (default) uses the SADD figure (500).",
    )
    _add(
        parser,
        "--allow-i2c-data-path",
        action="store_true",
        default=False,
        help="Force the I2C data-path tests to run on a firmware revision whose "
        "I2C data path is known to hang the whole LSTP link (see "
        "I2C_DATA_PATH_WEDGE_BCD). Off by default: on such a revision one I2C "
        "transaction wedges the device for every later test until a power cycle, "
        "so those tests skip and are reported BLOCKED.",
    )
    _add(
        parser,
        "--uart-loopback-raw",
        action="store_true",
        default=False,
        help="Assert the UART TX/RX pair is a real hardware short (no console on "
        "the line), enabling byte-exact BINARY loopback. Off by default: the UART "
        "is driven as a SOFT loopback via a serial-console peer, which only "
        "round-trips printable, newline-free bytes (never submits to the login).",
    )


@pytest.fixture(scope="session")
def board_cfg(request):
    board_name = request.config.getoption("--board", default=None)
    if not board_name:
        # No board at all is a valid hardware-free/collection mode: skip.
        pytest.skip("no --board given")
    cfg = read_board_cfg(board_name)
    if cfg is None:
        # A board *was* named but does not exist -- almost always a typo. Fail
        # hard (not skip) so the mistake is not silently swallowed as a skip.
        avail = ", ".join(sorted(BOARDS)) or "(none)"
        raise pytest.UsageError(f"Unknown board {board_name!r} (available: {avail})")
    cfg.setdefault("_results", {})
    return cfg


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Summarise the target's deviations: what is accepted, what is still broken.

    A plain xfail count cannot answer the question that matters while a part is
    stabilising -- how many of these are waivers and how many are open defects
    riding along so CI stays unblocked -- so spell it out, and flag declarations
    this run never reproduced as candidates for deletion.
    """
    import _deviations

    rows = _deviations.report_rows()
    if not rows:
        return

    tr = terminalreporter
    tr.write_sep("=", f"LSTP deviations: {_deviations.target()}")
    for row in rows:
        mark = "seen" if row["observed"] else "not seen"
        ticket = f" [{row['ticket']}]" if row["ticket"] else ""
        tr.write_line(
            "  %-5s %-11s %-9s %s%s"
            % (row["finding"], row["status"], mark, row["note"][:88], ticket)
        )

    opens = [r for r in rows if r["status"] == _deviations.OPEN]
    accepted = [r for r in rows if r["status"] == _deviations.ACCEPTED]
    undeclared = _deviations.undeclared_ids()
    tr.write_line(
        "  totals: %d open defect(s) xfailed, %d accepted waiver(s), %d undeclared"
        % (len(opens), len(accepted), len(undeclared))
    )
    if undeclared:
        tr.write_line(
            "  UNDECLARED (hard failures): %s -- triage, then declare or fix"
            % ", ".join(undeclared)
        )
    stale = _deviations.unobserved_ids()
    if stale:
        tr.write_line(
            "  never reproduced this run: %s -- either the covering test did not "
            "run (marker/layout skip), or the device no longer deviates and the "
            "declaration should be deleted" % ", ".join(stale)
        )

    dest = config.getoption("--deviations-report", default=None)
    if dest:
        import json

        payload = {
            "target": _deviations.target(),
            "exitstatus": int(exitstatus),
            "findings": list(rows),
        }
        with open(dest, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
        tr.write_line(f"  deviation record written to {dest}")


@pytest.fixture(scope="session", autouse=True)
def wire_deviations(request):
    """Load the target's declared deviations before any test runs.

    Every deviation site consults this registry: a deviation the board YAML lists
    under ``known_deviations`` is an expected xfail, and one it does not list is a
    hard failure. Loading it once per session is what keeps a finding recorded for
    one part from silently excusing another part.
    """
    import _deviations

    board = request.config.getoption("--board", default=None)
    cfg = read_board_cfg(board) if board else None
    _deviations.configure(board, cfg)
    yield _deviations


@pytest.fixture(scope="session")
def usb_path(request):
    return request.config.getoption("--usb-path", default=None)


def _select_interface(tr, interfaces, usb_path_opt):
    """Pick one LSTP interface, honoring ``--usb-path`` (sysfs basename) selection.

    Without ``--usb-path``: return the sole interface, or skip when several are
    present (ambiguous, no way to choose). With ``--usb-path`` -- e.g.
    ``1-1.1.5`` or ``1-1.1.5:1.0`` (the ``:config.intf`` suffix is ignored) --
    return the interface on the device whose sysfs ``<bus>-<port...>`` basename
    matches, and raise ``UsageError`` when it matches none or is ambiguous, so a
    stale/typo'd path fails loudly instead of silently opening the wrong DUT.
    """
    if usb_path_opt:
        want = usb_path_opt.split(":", 1)[0]
        named = [(tr.sysfs_usb_name(i.device), i) for i in interfaces]
        matches = [i for name, i in named if name == want]
        avail = ", ".join(sorted(n for n, _ in named if n)) or "(none)"
        if not matches:
            raise pytest.UsageError(
                f"--usb-path {usb_path_opt!r} matched no LSTP device (available: {avail})"
            )
        if len(matches) > 1:
            raise pytest.UsageError(
                f"--usb-path {usb_path_opt!r} is ambiguous ({len(matches)} matching "
                "LSTP interfaces)"
            )
        return matches[0]
    if len(interfaces) > 1:
        avail = (
            ", ".join(sorted(n for n in (tr.sysfs_usb_name(i.device) for i in interfaces) if n))
            or "(unknown)"
        )
        pytest.skip(f"{len(interfaces)} LSTP interfaces found ({avail}); pass --usb-path to select")
    return interfaces[0]


@pytest.fixture(scope="session")
def wire_transport(request, board_cfg):
    """Claim one LSTP interface over libusb for the whole session.

    Skips (rather than fails) when pyusb/libusb is unavailable or no LSTP
    device is attached, so a hardware-free checkout collects cleanly.
    """
    if request.config.getoption("--transport", default="libusb") != "libusb":
        pytest.skip("wire suite requires --transport libusb")

    try:
        import transport as tr
    except ImportError as e:
        pytest.skip(f"pyusb/libusb not available: {e}")

    # VID precedence: --wire-vid override > board YAML usb_vid > match any vendor.
    vid_opt = request.config.getoption("--wire-vid", default=None)
    if vid_opt:
        try:
            vid = int(vid_opt, 16)
        except ValueError:
            raise pytest.UsageError(
                f"--wire-vid must be a hex USB vendor id (e.g. 0955), got {vid_opt!r}"
            ) from None
    elif board_cfg.get("usb_vid") is not None:
        vid = int(board_cfg["usb_vid"])
    else:
        vid = None
    interfaces = tr.find_lstp_interfaces(vid)
    if not interfaces:
        pytest.skip("no LSTP USB interface found (class 0xFF/0x3F/proto 1)")

    chosen = _select_interface(tr, interfaces, request.config.getoption("--usb-path", default=None))

    try:
        conn = tr.HostUsbTransport(chosen).open()
    except tr.TransportError as e:
        pytest.skip(f"could not claim LSTP interface: {e}")

    request.addfinalizer(conn.close)
    return conn


@pytest.fixture(scope="session", autouse=True)
def wire_volatile_mode(wire_transport, request):
    """Put the device in VOLATILE (To-RAM) config mode for the whole wire session.

    This is the single, authoritative "make writes non-destructive" step: every
    WRITE_CONFIG issued anywhere in the session lands in RAM only, so nothing is
    written to Flash/OTP and a power cycle fully reverts any config mutation.
    Set once up front (and verified by read-back so a device that refuses is
    surfaced immediately rather than silently persisting writes), then the entry
    mode is restored at session teardown. Per-test ``ch0.config_restored`` also
    requests VOLATILE, which is a no-op while this session default is in effect.

    Yields ``None`` instead of failing when the device cannot be put in VOLATILE
    -- either it does not implement READ/WRITE_CONFIG_MODE, or it answers the
    switch with an error (some targets support only the To-Flash default). That is
    a per-device capability, not a suite error: aborting the session here would
    take down every read-only and data-path test too. Config writes then guard
    themselves instead -- :func:`ops.ch0.config_restored` skips unless VOLATILE is
    verified, and the few tests that write a descriptor directly take the
    ``volatile_writes`` fixture -- so nothing can land in Flash/OTP unnoticed.
    Never writes FUSED_LOCKED.

    So when VOLATILE cannot be set, every config-write test skips and nothing can
    land in Flash/OTP -- but the skip is per write site rather than session-wide,
    because this fixture is session-scoped and autouse: skipping in here would
    take the read-only, discovery and data-path tests down with it, which on a
    part that has no To-RAM mode at all is the whole suite.

    A board YAML may set ``UNSAFE_ignore_write_config_mode_result: true`` to run
    the config-write tests anyway on a target that refuses the mode switch. That
    accepts possibly-persistent (Flash/OTP) writes, so it is only for bringup /
    development silicon -- never a production part.
    """
    import warnings

    import lstp_proto as proto
    from ops import ch0

    board = request.config.getoption("--board", default=None)
    cfg = read_board_cfg(board) if board else None
    unsafe = bool((cfg or {}).get("UNSAFE_ignore_write_config_mode_result", False))
    ch0.IGNORE_CONFIG_MODE_RESULT = unsafe

    entry = ch0.read_config_mode(wire_transport)
    if entry is None:
        warnings.warn(
            "device does not report a config mode (READ_CONFIG_MODE); config "
            "writes cannot be forced To-RAM -- treating write tests as potentially "
            "persistent.",
            stacklevel=2,
        )
        yield None
        return

    switched = False
    if entry != proto.ConfigMode.VOLATILE:
        status = ch0.write_config_mode(wire_transport, proto.ConfigMode.VOLATILE)
        got = ch0.read_config_mode(wire_transport)
        switched = status == proto.Status.SUCCESS and got == proto.ConfigMode.VOLATILE
        if not switched:
            warnings.warn(
                "device refused VOLATILE config mode (WRITE_CONFIG_MODE "
                f"status={proto.Status(status).name}, still {got!r}); config-write "
                "tests "
                + (
                    "RUN ANYWAY and may persist to Flash/OTP because the board "
                    "YAML sets UNSAFE_ignore_write_config_mode_result."
                    if unsafe
                    else "skip rather than risk a persistent Flash/OTP write."
                )
                + " Read-only and data-path tests are unaffected.",
                stacklevel=2,
            )
            yield entry if unsafe else None
            return
    try:
        yield proto.ConfigMode.VOLATILE
    finally:
        if switched:
            # A test may have left unsolicited traffic in the bulk-IN pipe (e.g.
            # asynchronous UART console echo from a soak); drain it so this
            # restore reads its own response rather than a stale frame.
            wire_transport.drain()
            ch0.write_config_mode(wire_transport, entry)


@pytest.fixture(scope="session")
def wire_discovery(wire_transport):
    """Session-cached ch0 channel enumeration."""
    from ops import ch0

    return ch0.discover(wire_transport)


@pytest.fixture
def wire_mux(wire_transport, wire_discovery):
    """Start a channel-multiplexing reader over the session transport.

    Depends on ``wire_discovery`` so the serial ch0 enumeration (which reads the
    endpoint directly) completes *before* the background reader takes over
    bulk-IN. The mux is stopped and the transport drained on teardown, so serial
    tests that run afterwards see a clean endpoint.
    """
    import mux

    m = mux.ChannelMux(wire_transport).start()
    try:
        yield m
    finally:
        m.stop()


@pytest.fixture
def volatile_writes(wire_volatile_mode, request):
    """Skip a config write that bypasses :func:`ops.ch0.config_restored` unless
    the session verified VOLATILE (To-RAM) config mode.

    Tests that mutate config through ``ch0.config_restored`` already carry that
    helper's own verified-VOLATILE guard. This covers the few that write a
    descriptor directly: on a device that refuses the mode switch their write
    would go to Flash/OTP, so they skip instead. ``--allow-destructive`` opts back
    in for a target where persisting is acceptable.
    """
    if wire_volatile_mode is None and not request.config.getoption(
        "--allow-destructive", default=False
    ):
        pytest.skip(
            "device is not in VOLATILE config mode, so this config write could "
            "persist to Flash/OTP; pass --allow-destructive to run anyway"
        )
    return wire_volatile_mode


@pytest.fixture
def allow_destructive(request):
    """Skip the test unless --allow-destructive was passed."""
    if not request.config.getoption("--allow-destructive", default=False):
        pytest.skip("destructive test; pass --allow-destructive to run")
    return True


@pytest.fixture
def gpio_channel(wire_discovery):
    """First enumerated GPIO channel; skips when the layout has none."""
    import lstp_proto as proto

    for ch in wire_discovery.channels:
        if ch.ch_type == proto.ChannelType.GPIO:
            return ch
    pytest.skip("device layout exposes no GPIO channel")


@pytest.fixture
def gpio_config(wire_transport, gpio_channel):
    """Decoded per-pin GPIO config table for the GPIO channel."""
    from ops import gpio

    return gpio.read_gpio_config(wire_transport, gpio_channel.ch_id)


@pytest.fixture
def mmio_channel(wire_discovery):
    """First enumerated MMIO channel; skips when the layout has none."""
    import lstp_proto as proto

    for ch in wire_discovery.channels:
        if ch.ch_type == proto.ChannelType.MMIO:
            return ch
    pytest.skip("device layout exposes no MMIO channel")


@pytest.fixture
def i2c_channel(wire_discovery, request):
    """The I2C channel the board YAML describes; else the first enumerated one.

    A layout may expose several I2C buses (e.g. a management bus plus a
    peripheral bus). ``i2c_targets`` takes its addresses from the first YAML bus
    that declares devices, so blindly picking the first *enumerated* channel
    would drive one bus with another bus's addresses. Match the channel whose
    qualified name (``<intf_name>_<ch_name>``, as the driver labels it) is that
    YAML bus, and fall back to the first channel when nothing matches.
    """
    import lstp_proto as proto

    chans = [c for c in wire_discovery.channels if c.ch_type == proto.ChannelType.I2C]
    if not chans:
        pytest.skip("device layout exposes no I2C channel")

    board = request.config.getoption("--board", default=None)
    cfg = read_board_cfg(board) if board else None
    devices = ((cfg or {}).get("i2c") or {}).get("devices") or {}
    declared = next((str(bus) for bus, lst in devices.items() if lst), None)
    if declared:
        for ch in chans:
            if declared in (ch.name, f"{wire_discovery.intf_name}_{ch.name}"):
                return ch
    return chans[0]


@pytest.fixture
def spi_channel(wire_discovery):
    """First enumerated SPI channel; skips when the layout has none."""
    import lstp_proto as proto

    for ch in wire_discovery.channels:
        if ch.ch_type == proto.ChannelType.SPI:
            return ch
    pytest.skip("device layout exposes no SPI channel")


@pytest.fixture
def uart_channel(wire_discovery):
    """First enumerated UART channel; skips when the layout has none."""
    import lstp_proto as proto

    for ch in wire_discovery.channels:
        if ch.ch_type == proto.ChannelType.UART:
            return ch
    pytest.skip("device layout exposes no UART channel")


@dataclass(frozen=True)
class UartLoopback:
    """A confirmed UART echo path.

    ``binary_safe`` is True only when ``--uart-loopback-raw`` asserts a real
    hardware TX<->RX short (no console on the line); otherwise the peer is a
    live serial console driven as a printable-only *soft* loopback.
    """

    ch_id: int
    binary_safe: bool


@pytest.fixture
def uart_loopback(request, wire_transport, uart_channel):
    """Confirm the UART TX->RX path echoes, and return a :class:`UartLoopback`.

    Default (soft) path: the far end is treated as a live serial console. The
    fixture drives it *safely* via :mod:`softloop` -- it clears the console line
    with Ctrl-U (VKILL), never transmits CR/LF (so nothing is ever submitted to
    the login), and requires a printable nonce back byte-for-byte. No getty or
    system state is touched. Skips when no echo path is present so a layout
    without UART loopback still collects cleanly.

    Raw path (``--uart-loopback-raw``): the operator asserts a real hardware
    short, so a full-range *binary* nonce is required back and ``binary_safe``
    is set, unlocking byte-exact binary loopback tests.
    """
    import os

    import lstp_proto as proto
    import softloop
    from ops import uart

    cid = uart_channel.ch_id
    raw = bool(request.config.getoption("--uart-loopback-raw", default=False))

    if raw:
        # Real hardware short: drain, then require a full-range binary nonce back.
        wire_transport.drain(timeout_ms=100)
        nonce = os.urandom(32)
        uart.request_write(wire_transport, cid, nonce)
        got = uart.read_rx_until(wire_transport, cid, len(nonce), timeout_ms=1500)
        if got.data != nonce:
            pytest.skip(
                "--uart-loopback-raw set but TX/RX is not a byte-exact binary "
                "loopback (is a hardware short actually fitted?)"
            )
        return UartLoopback(ch_id=cid, binary_safe=True)

    # Soft path: printable-only nonce via the console peer, Ctrl-U bracketed.
    nonce = softloop.printable(16, seed=os.urandom(1)[0])
    echoed = softloop.soft_loopback(wire_transport, cid, nonce, timeout_ms=1500)
    softloop.clear_line(wire_transport, cid)
    if echoed != nonce:
        pytest.skip("UART peer is not a byte-exact echo path for printable data")
    # Best-effort at teardown: raising from a finalizer would mask whatever the
    # test was actually reporting.
    request.addfinalizer(lambda: softloop.clear_line(wire_transport, cid, strict=False))
    return UartLoopback(ch_id=cid, binary_safe=False)


# EEPROM write page size (bytes) implied by the AT24Cxx family type string in
# the board YAML ``i2c_eeprom`` map. A single WRITE never crosses a page, so the
# integrity tests derive the write granularity from the declared chip type
# instead of hard-coding it. Falls back to the smallest common page (8) for an
# unknown type.
_EEPROM_PAGE_BY_TYPE = {
    "24c01": 8,
    "24c02": 8,
    "24c04": 16,
    "24c08": 16,
    "24c16": 16,
    "24c32": 32,
    "24c64": 32,
    "24c128": 64,
    "24c256": 64,
    "24c512": 128,
}


def _eeprom_page_for(type_str: str) -> int:
    return _EEPROM_PAGE_BY_TYPE.get(str(type_str).strip().lower(), 8)


@pytest.fixture
def i2c_targets(board_cfg):
    """I2C target addresses derived from the board YAML ``i2c`` section.

    Returns a dict ``{present, absent, eeprom, eeprom_size, eeprom_page,
    eeproms, bus_name, all}``. ``eeprom`` is None when the board declares no
    EEPROM. ``eeprom_page`` is the write-page granularity implied by the chip
    type, ``eeproms`` maps every declared EEPROM addr -> (type, size,
    page_size), and ``bus_name`` is the YAML bus label the channel should
    enumerate as. Skips when the board defines no I2C devices at all, so a
    bus-only layout still collects cleanly.
    """
    i2c = (board_cfg or {}).get("i2c") or {}
    devices = i2c.get("devices") or {}
    addrs = sorted({int(a) for lst in devices.values() for a in lst})
    if not addrs:
        pytest.skip("board YAML defines no I2C devices")

    # The bus label the channel is expected to enumerate as (first bus that
    # actually declares devices).
    bus_name = next((str(bus) for bus, lst in devices.items() if lst), None)

    eeprom_map: dict[int, list] = {}
    for bus_map in (i2c.get("i2c_eeprom") or {}).values():
        for addr, spec in bus_map.items():
            eeprom_map[int(addr)] = spec
    eeproms = {
        addr: (str(spec[0]), int(spec[1]), _eeprom_page_for(spec[0]))
        for addr, spec in eeprom_map.items()
    }
    eeprom_addr = sorted(eeprom_map)[0] if eeprom_map else None
    eeprom_size = eeprom_map[eeprom_addr][1] if eeprom_addr is not None else None
    eeprom_page = eeproms[eeprom_addr][2] if eeprom_addr is not None else None

    # ``present`` must ACK a bare read. Prefer the EEPROM; otherwise use the
    # first configured address.
    present = eeprom_addr if eeprom_addr is not None else addrs[0]
    absent = next(a for a in range(0x10, 0x78) if a not in addrs)
    return {
        "present": present,
        "absent": absent,
        "eeprom": eeprom_addr,
        "eeprom_size": eeprom_size,
        "eeprom_page": eeprom_page,
        "eeproms": eeproms,
        "bus_name": bus_name,
        "all": tuple(addrs),
    }


@pytest.fixture
def i2c_bus_key(wire_discovery, i2c_channel, i2c_targets):
    """Result key for the active I2C bus: the YAML label, else ``<intf>_<ch>``.

    One name for the bus across every I2C test, so per-address result keys
    (``<bus>@0x50``) line up and dependencies resolve.
    """
    return i2c_targets.get("bus_name") or f"{wire_discovery.intf_name}_{i2c_channel.name}"


# Firmware revisions (USB ``bcdDevice``) whose I2C *data* path is known to hang
# the entire LSTP bulk link -- finding F21. On such a revision a single I2C bus
# transaction (read or write, present or absent address) is never answered and
# takes ch0 and every other channel down with it; only a power cycle recovers.
# Running an I2C data-path test there therefore wedges the device for every test
# after it, so those tests skip (reported BLOCKED) unless forced with
# ``--allow-i2c-data-path``.
#
# This is an explicit set of *known-bad* revisions rather than a floor, so a
# later firmware (e.g. 0x0328) re-runs the tests by default instead of silently
# inheriting the block. The I2C *config* path is unaffected on these revisions
# and its tests keep running.
I2C_DATA_PATH_WEDGE_BCD = frozenset({0x0327})


@pytest.fixture
def i2c_data_path_ok(wire_transport, request):
    """Whether I2C bus transactions are safe to issue on this firmware.

    False on a revision listed in :data:`I2C_DATA_PATH_WEDGE_BCD` (finding F21)
    unless ``--allow-i2c-data-path`` is given. Tests whose I2C leg is optional
    (the stress/latency/throughput mixes) use this to drop just that leg and
    keep covering the remaining channels; tests that exist *to* exercise the I2C
    data path should depend on :func:`i2c_data_path` instead so they skip
    outright."""
    if request.config.getoption("--allow-i2c-data-path", default=False):
        return True
    return wire_transport.bcd_device not in I2C_DATA_PATH_WEDGE_BCD


# Channels observed answering every I2C transaction LSTP_BUSY, keyed by ch_id.
# Some firmware never leaves BUSY once an I2C error occurs, so this is latched for
# the rest of the session instead of re-probed per test.
_I2C_BUS_LATCHED: dict[int, bool] = {}


@pytest.fixture
def i2c_bus_healthy(wire_transport, i2c_channel, i2c_data_path_ok):
    """Skip when the I2C bus has latched ``LSTP_BUSY``.

    On some firmware a single I2C error condition puts the controller in BUSY
    permanently: ``BUS_RECOVERY`` answers ``NOT_SUPP`` and the state survives a
    host USB reset, so only a power cycle clears it. Every later I2C test would
    then report BUSY and fail for a reason unrelated to what it checks, turning
    one defect into a cascade of misleading failures. Probe the bus once, latch
    the verdict, and skip with an explicit reason instead.
    """
    import lstp_proto as proto
    from ops import i2c

    if not i2c_data_path_ok:
        # On a firmware whose data path is gated (F21) a single I2C transaction
        # hangs the whole link, so this probe must not run: let i2c_data_path skip.
        return

    cid = i2c_channel.ch_id
    if not _I2C_BUS_LATCHED.get(cid):
        try:
            # 0x08 is reserved, so a healthy bus answers NACK/TIMEOUT here; any
            # answer other than BUSY proves the controller is still arbitrating.
            status, _ = i2c.request_read(wire_transport, cid, 0x08, 1)
        except Exception:
            # Transport-level trouble is the test's own business to report.
            return
        if status == proto.Status.BUSY:
            _I2C_BUS_LATCHED[cid] = True
    if _I2C_BUS_LATCHED.get(cid):
        pytest.skip(
            f"I2C channel {i2c_channel.name!r} has latched LSTP_BUSY: every "
            "transaction is answered BUSY and BUS_RECOVERY is NOT_SUPP, so the "
            "bus cannot be cleared in band -- the device needs a power cycle. "
            "Skipped rather than reported as this test's own failure."
        )


@pytest.fixture
def i2c_data_path(i2c_data_path_ok, wire_transport, i2c_bus_healthy):
    """Skip a test that requires a working I2C data path (finding F21).

    Guards the whole I2C bus-transaction family so a run on an affected firmware
    cannot brick the rig for every later test. Pass ``--allow-i2c-data-path`` to
    run them anyway (expect to power cycle afterwards). Also inherits the
    ``i2c_bus_healthy`` latched-BUSY guard, so one gate covers both ways a bus can
    be unusable."""
    if not i2c_data_path_ok:
        pytest.skip(
            f"I2C data path hangs the whole LSTP link on firmware bcdDevice "
            f"0x{wire_transport.bcd_device:04x} (finding F21): one I2C bus "
            "transaction is never answered and ch0 plus every other channel "
            "stop responding until a power cycle. BLOCKED pending a firmware "
            "fix -- pass --allow-i2c-data-path to run anyway."
        )


@pytest.fixture
def smbus_target(board_cfg, wire_discovery, i2c_channel):
    """A *true* SMBus-block-compliant target for the SMBus command family.

    SMBus block read (I2C-014), PEC transport (I2C-008) and malformed-block
    handling (RAS-017) can only be validated against a device that actually
    speaks the SMBus block protocol (leading count byte, 32-byte cap, optional
    PEC). A plain EEPROM is *not* such a device -- it has no length byte and
    cannot be told to emit an over-length block.

    Declare a real target under the board YAML ``i2c.smbus`` section, keyed by
    the same bus label the I2C channel enumerates as, once one is wired, e.g.::

        i2c:
          smbus:
            BOARD_I2C:
              addr: 0x2a
              command: 0x00     # block-read command byte
              pec: true         # target supports PEC (enables I2C-008)
              malformed: over_length   # bench fault injector (enables RAS-017)

    The spec is selected by the bus that :func:`i2c_channel` resolves to (not
    the first bus in the map), so a multi-bus board can't accidentally test one
    bus's target through another bus's channel. When no such target is declared
    on that bus the SMBus tests skip and are reported as BLOCKED (bench).
    Returns ``{addr, command, pec, malformed}``.
    """
    i2c = (board_cfg or {}).get("i2c") or {}
    smb = i2c.get("smbus") or {}
    bus_label = f"{wire_discovery.intf_name}_{i2c_channel.name}"
    spec = smb.get(bus_label)
    if not (isinstance(spec, dict) and spec.get("addr") is not None):
        pytest.skip(
            "no true SMBus-block-compliant target declared under board YAML "
            f"i2c.smbus[{bus_label!r}] -- SMBus-block compliance (I2C-014 / "
            "I2C-008 / RAS-017) is BLOCKED until such a device is wired to this "
            "bus"
        )
    return {
        "addr": int(spec["addr"]),
        "command": int(spec.get("command", 0)),
        "pec": bool(spec.get("pec", False)),
        "malformed": spec.get("malformed"),
    }


@pytest.fixture
def uart_expected(board_cfg):
    """Expected UART framing from the board YAML ``uart`` section.

    Returns ``{name, baud, console}`` for the first declared UART device -- the
    "supported config" the enumerated channel and its ch0 config should match.
    Skips when the board declares no UART device.
    """
    uart = (board_cfg or {}).get("uart") or {}
    devices = uart.get("devices") or {}
    name = next((str(n) for n in devices), None)
    if name is None:
        pytest.skip("board YAML declares no UART device")
    spec = devices[name] or {}
    return {
        "name": name,
        "baud": int(spec.get("baud")) if spec.get("baud") is not None else None,
        "console": spec.get("console"),
    }


@pytest.fixture
def stress_iters(request):
    """Iteration count for stress/soak/fuzz tests (--stress-iters)."""
    return int(request.config.getoption("--stress-iters", default=200))


@pytest.fixture
def soak_seconds(request):
    """Duration override (s) for the SADD 'soak' profile (--soak-seconds).

    0 means "use each soak test's own SADD figure"; a positive value caps the
    soak profile to that wall-clock budget (e.g. for a shorter-than-spec slow run).
    """
    return int(request.config.getoption("--soak-seconds", default=0))


@pytest.fixture
def soak_cycles(request):
    """Cycle-count override for the SADD 'soak' profile (--soak-cycles).

    0 means "use the test's SADD figure" (STRS-002: 500 reset cycles).
    """
    return int(request.config.getoption("--soak-cycles", default=0))
