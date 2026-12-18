# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Options and fixtures shared by the driver, wire and system runs of the OBMF-ICP suite."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from requires import REQUIREMENTS, require
from simulator import trace
from simulator.control import ControlClient, SocketLine
from simulator.bench import SimulatorBench
from utils.checks import Checks, KnownIssue, known_requirements
from utils.device_config import DeviceConfig, find_device_file, load_device_config
from utils.inventory import NOT_REQUIRED, header_of
from utils.limitations import Limitations, LimitationsError, load_limitations
from utils.obmf.errors import ObmfError, ObmfUnavailable
from utils.params import SOAK_DURATION_S
from utils.stimulus import I2cFixture, LabPinStimulus, PadMonitor, PinDriver, PowerSwitch, UartPeer
from utils.usb.bench import Bench, HardwareBench
from utils.usb.usb import DeviceSimulator, SpeedControl, UsbError, UsbLocation, find_obmf_interfaces
from utils.vendor import VendorDesign

SIMULATED_DEVICE = "simulator_usb_hub"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--driver-commit",
        help="driver build revision to record in the test suite's JUnit properties",
    )
    parser.addoption(
        "--usb-path",
        default=None,
        help="sysfs name of the OBMF-ICP interface, for example 1-2:1.0 (needed if several match)",
    )
    parser.addoption(
        "--vendor-doc",
        type=Path,
        default=None,
        help="vendor design document, input of the inspection tests",
    )
    parser.addoption(
        "--device",
        default=None,
        help="device config: the stem of a file in devices/ or devices/simulator/ (default with "
        f"--simulator: {SIMULATED_DEVICE}).  "
        "With --simulator the simulated Device is built from this same file",
    )
    parser.addoption(
        "--allow-manufacturing-lock",
        action="store_true",
        help="run the tests that lock the Device's manufacturing configuration (may be permanent)",
    )
    parser.addoption(
        "--run-known-issues",
        action="store_true",
        help="run the tests marked known_issue as ordinary tests: a failure is a failure, and a "
        "pass is not reported as unexpected (default: they are expected to fail)",
    )
    parser.addoption(
        "--run-slow",
        action="store_true",
        help="run the tests marked slow (benchmarks, sweeps, soaks; minutes to an hour each); "
        "without it they are skipped, and -m slow does not run them either",
    )
    parser.addoption(
        "--soak-duration",
        type=float,
        default=None,
        metavar="SECONDS",
        help="how long the soak tests run (default: SOAK_DURATION_S of utils/params.py, 1 hour)",
    )
    parser.addoption(
        "--analyser",
        action="store_true",
        help="use the logic analyser that the device config's analyser: section describes "
        "(read with sigrok-cli); the tests that need to see pads or the I2C bus run on a real "
        "Device only with it",
    )
    parser.addoption(
        "--simulator",
        action="store_true",
        help="run against the simulated USB hub in simulator/ instead of a Device on USB",
    )
    parser.addoption(
        "--simulator-control",
        default=None,
        metavar="HOST[:PORT]",
        help="control channel of a standalone simulator (python -m simulator.serve --control): "
        "the tests that make the Device misbehave send their commands there",
    )
    parser.addoption(
        "--simulator-trace",
        nargs="?",
        const="all",
        choices=("all", "traffic"),
        default=None,
        help="print what the simulated Device receives, answers and decides: 'traffic' is the "
        "requests, responses and resets, 'all' (the default) adds why.  Add -s to see it live",
    )
    parser.addoption(
        "--simulator-trace-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="write the simulator trace to this file, whatever pytest captures (turns the trace "
        "on, 'all' unless --simulator-trace says 'traffic'); each test starts with a ---- line",
    )


def soak_duration(given: float | None) -> float:
    """The soak length in seconds: ``--soak-duration`` when it was given, else ``SOAK_DURATION_S``.

    Compared with ``None`` and not by truth, so that ``--soak-duration 0`` is refused rather than
    taken for "not given" (which would start the one-hour default).
    """
    if given is None:
        return SOAK_DURATION_S
    if given <= 0:
        raise pytest.UsageError(f"--soak-duration must be greater than 0, not {given}")
    return given


def pytest_configure(config: pytest.Config) -> None:
    soak_duration(config.getoption("--soak-duration"))  # refuse a bad value before any test runs
    stem = _selected_device_stem(config)
    if stem is not None:
        try:
            config.stash[LIMITATIONS] = load_limitations(stem)
        except LimitationsError as error:
            raise pytest.UsageError(str(error)) from error
    trace_file = config.getoption("--simulator-trace-file")
    if trace_file is not None:
        trace.write_to_file(trace_file)
    # a trace file with no --simulator-trace asks for the whole trace
    selected = config.getoption("--simulator-trace")
    trace.enable_from_option(selected or ("all" if trace_file is not None else None))


LIMITATIONS = pytest.StashKey[Limitations]()


def pytest_itemcollected(item: pytest.Item) -> None:
    """Record what the test's header says, so that the report can name requirements.

    The id, title, level and requirements go into the XUnit file as properties of the test case.
    A test that the device file's ``not_required`` section lists is skipped as "not required".
    """
    function = getattr(item, "function", None)
    header = header_of(item.path, function.__code__.co_firstlineno) if function else None
    if header is None:
        return
    item.user_properties += [
        ("test_id", header.test_id),
        ("title", header.title),
        ("level", header.level),
        ("requirements", ",".join(header.requirements)),
    ]
    limitations = item.config.stash.get(LIMITATIONS, None)
    if limitations is None:
        return
    reason = limitations.reason_not_required(header.test_id, header.requirements)
    if reason is not None:
        item.add_marker(pytest.mark.skip(reason=f"{NOT_REQUIRED} ({limitations.device}): {reason}"))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Expect only the named exception or a failure of explicitly identified checks.

    It still runs: when the driver gets the feature the test starts to pass, pytest reports it as
    XPASS, and the mark is then taken off.  ``--run-known-issues`` turns the expectation off.
    """
    _check_requirement_names(items)
    _skip_slow_tests(config, items)
    if config.getoption("--run-known-issues"):
        return
    for item in items:
        marker = item.get_closest_marker("known_issue")
        if marker is None:
            continue
        issue = marker.args[0] if marker.args else "known issue"
        reason = marker.kwargs.get("reason", "")
        expected = marker.kwargs.get("raises", KnownIssue)
        item.add_marker(
            pytest.mark.xfail(reason=f"{issue}: {reason}", strict=False, raises=expected)
        )


def _check_requirement_names(items: list[pytest.Item]) -> None:
    """A ``requires`` mark that names nothing in requires.py is a typo, not a skip."""
    for item in items:
        for marker in item.iter_markers("requires"):
            unknown = [name for name in marker.args if name not in REQUIREMENTS]
            if unknown:
                raise pytest.UsageError(f"{item.nodeid}: unknown requirement {unknown}")


@pytest.fixture(scope="session", autouse=True)
def record_driver_commit(
    pytestconfig: pytest.Config, record_testsuite_property: Callable[[str, str], None]
) -> None:
    """Record the driver build revision provided by the bench after reload."""
    commit = pytestconfig.getoption("--driver-commit")
    if commit:
        record_testsuite_property("OBMF_MODULE_COMMIT", commit)


@pytest.fixture(scope="session")
def soak_duration_s(pytestconfig: pytest.Config) -> float:
    """How long the soak runs: ``--soak-duration``, else ``SOAK_DURATION_S``."""
    return soak_duration(pytestconfig.getoption("--soak-duration"))


@pytest.fixture(scope="session")
def on_simulator(pytestconfig: pytest.Config) -> bool:
    """The run is against the simulated hub.  It answers in microseconds, so a rate measured on it
    is the speed of the host loop and not of a Device: tests that compare rates check them on a
    real Device only.  ``--simulator-control`` also means a simulator: the driver run attaches the
    standalone one over USB/IP."""
    return bool(
        pytestconfig.getoption("--simulator") or pytestconfig.getoption("--simulator-control")
    )


def _skip_slow_tests(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip the tests marked ``slow`` unless ``--run-slow`` asks for them."""
    if config.getoption("--run-slow"):
        return
    skip = pytest.mark.skip(reason="slow: add --run-slow to run it")
    for item in items:
        if item.get_closest_marker("slow"):
            item.add_marker(skip)


def pytest_unconfigure(config: pytest.Config) -> None:
    trace.close_file()


def pytest_report_header(config: pytest.Config) -> str | None:
    if trace.tracing():
        trace_file = config.getoption("--simulator-trace-file")
        if trace_file is not None:
            return f"simulator trace: on (written to {trace_file})"
        return "simulator trace: on (written to stderr; use -s to see it live)"
    return None


@pytest.fixture(autouse=True)
def _trace_test_name(request: pytest.FixtureRequest) -> None:
    trace.event("---- %s ----", request.node.nodeid)


@pytest.fixture(autouse=True)
def _requirements_are_met(request: pytest.FixtureRequest) -> None:
    """Skip the test, before anything is set up, if it names a requirement that is not met."""
    for marker in request.node.iter_markers("requires"):
        require(request, *marker.args)


@pytest.fixture(scope="session")
def usb_path(pytestconfig: pytest.Config) -> str | None:
    return pytestconfig.getoption("--usb-path")


@pytest.fixture(scope="session")
def bench(pytestconfig: pytest.Config) -> Iterator[Bench]:
    """What the tests are connected to: the simulator, or the Device found on USB.

    On hardware the kernel driver stays unbound until the session ends.
    """
    if pytestconfig.getoption("--simulator"):
        yield SimulatorBench(_selected_device_path(pytestconfig))  # the same file the tests read
        return
    config = _selected_device_config(pytestconfig)
    usb_id = config.usb_id if config else None
    try:
        found = find_obmf_interfaces(pytestconfig.getoption("--usb-path"), usb_id=usb_id)
    except UsbError as error:
        pytest.exit(str(error), returncode=2)
    if not found:
        wanted = f" of USB device {usb_id}" if usb_id else ""
        pytest.exit(
            f"no OBMF-ICP interface (class 0xEF/0x09/0x01){wanted} found; see --usb-path", 2
        )
    if len(found) > 1:
        names = ", ".join(location.sysfs_name for location in found)
        pytest.exit(f"several OBMF-ICP interfaces found ({names}); choose one with --usb-path", 2)
    analyser = _analyser_settings(pytestconfig, config)
    hardware = HardwareBench(found[0], analyser)
    yield hardware
    hardware.restore_driver()


def _analyser_settings(pytestconfig: pytest.Config, config: DeviceConfig | None):
    """The device config's analyser section when --analyser asks for it; else ``None``."""
    if not pytestconfig.getoption("--analyser"):
        return None
    if config is None or config.analyser is None:
        pytest.exit("--analyser needs a device config with an analyser: section (--device)", 2)
    return config.analyser


@pytest.fixture(scope="session")
def location(bench: Bench) -> UsbLocation:
    """The OBMF-ICP interface under test: the one --usb-path names, else the only one found."""
    return bench.location


# ------------------------------------------------------------------ checks


@contextmanager
def _obmf_outcomes() -> Iterator[None]:
    """Helpers can run in fixtures as well as in the test body."""
    try:
        yield
    except ObmfUnavailable as error:
        pytest.skip(str(error))
    except ObmfError as error:
        pytest.fail(str(error))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup() -> Iterator[None]:
    with _obmf_outcomes():
        yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown() -> Iterator[None]:
    with _obmf_outcomes():
        yield


@pytest.fixture
def check(pytestconfig: pytest.Config) -> Checks:
    """Soft checks: all of them run; the test then fails listing each failed one.

    A check names its requirement, and an id that no test header covers is refused.  A suite
    without test headers (a unit test of this fixture) has no inventory and gets the shape only.
    """
    return Checks(known_requirements(pytestconfig.rootpath) or None)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):
    """After the test body, record every soft check and fail the test if any of them failed.

    Done here and not in the fixture's teardown, so that the test is reported as failed rather
    than as an error at teardown.  A body that stops early (a skip from a setup helper that finds
    the Device cannot do something, a failed assertion, an error) does not hide the checks that
    had already failed: they are reported, with the exception that stopped the body as the cause.

    Each check, passed or failed, becomes a ``check`` property of the test in the XUnit file.
    """
    checks = item.funcargs.get("check")
    try:
        with _obmf_outcomes():
            result = yield
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit, pytest.exit.Exception)):
            raise  # the whole run is ending; there is no test result to report
        if isinstance(checks, Checks):
            _record_checks(item, checks)
            checks.assert_all(stopped_by=error)
        raise
    if isinstance(checks, Checks):
        _record_checks(item, checks)
        checks.assert_all()
    return result


def _record_checks(item: pytest.Item, checks: Checks) -> None:
    item.user_properties += [("check", line) for line in checks.report_lines()]


# ------------------------------------------------------------------ bench


@pytest.fixture
def speed_control(bench: Bench) -> SpeedControl:
    """Port that limits the link to full or high speed.  Skips when the bench has none."""
    control = bench.speed_control()
    if control is None:
        pytest.skip("this bench has no port that limits the link speed")
    return control


@pytest.fixture
def pin_driver(bench: Bench) -> Iterator[PinDriver]:
    """Equipment that drives the Device's input pins.  Skips when the bench has none."""
    driver = bench.pin_driver()
    if driver is None:
        pytest.skip("this bench has no equipment that drives the Device's input pins")
    with closing(LabPinStimulus(driver)) as stimulus:
        yield stimulus


@pytest.fixture
def pad_monitor(bench: Bench) -> PadMonitor:
    """Reads the level of the Device's output pads.  Skips when the bench has none."""
    monitor = bench.pad_monitor()
    if monitor is None:
        pytest.skip("this bench has nothing that reads the Device's output pads")
    return monitor


@pytest.fixture
def uart_peer(bench: Bench) -> UartPeer:
    """A UART peer on the Device's serial pins.  Skips when the bench has none."""
    peer = bench.uart_peer()
    if peer is None:
        pytest.skip("this bench has no UART peer on the Device's serial pins")
    return peer


@pytest.fixture
def i2c_fixture(bench: Bench) -> I2cFixture:
    """An I2C bus the test can block (SCL held low).  Skips when the bench has none."""
    fixture = bench.i2c_fixture()
    if fixture is None:
        pytest.skip("this bench has no I2C bus fixture that can hold SCL low")
    return fixture


@pytest.fixture
def power_switch(bench: Bench) -> PowerSwitch:
    """Switch for the Device's power.  Skips when the bench has none."""
    switch = bench.power_switch()
    if switch is None:
        pytest.skip("this bench has no switch for the Device's power")
    return switch


@pytest.fixture
def device_simulator(bench: Bench, pytestconfig: pytest.Config) -> DeviceSimulator:
    """A Device that misbehaves on request (fault injection), through the control channel.

    With ``--simulator-control`` the commands go over TCP to a standalone simulator
    (``python -m simulator.serve --control``); with ``--simulator`` they go to the one in this
    process.  Skips on a real Device.
    """
    address = pytestconfig.getoption("--simulator-control")
    if address:
        return ControlClient(SocketLine.parse(address))
    simulator = bench.device_simulator()
    if simulator is None:
        pytest.skip("this bench is a real Device, which cannot be made to misbehave")
    return simulator


# ---------------------------------------------------------------- vendor info


@pytest.fixture(scope="session")
def vendor_design(pytestconfig: pytest.Config) -> VendorDesign:
    """The vendor design document given with --vendor-doc.  Skips when there is none."""
    path = pytestconfig.getoption("--vendor-doc")
    if path is None:
        pytest.skip("no vendor design document (--vendor-doc)")
    return VendorDesign(path)


def _selected_device_stem(config: pytest.Config) -> str | None:
    """Select the default hub only for an in-process simulator run."""
    stem = config.getoption("--device")
    if stem is None and config.getoption("--simulator"):
        return SIMULATED_DEVICE
    return stem


def _selected_device_path(pytestconfig: pytest.Config) -> Path | None:
    """The file that --device names (the simulator's by default); None if none is given."""
    stem = _selected_device_stem(pytestconfig)
    if stem is None:
        return None
    path = find_device_file(stem)
    if path is None:
        pytest.exit(f"no device config {stem}.yaml in devices/ or devices/simulator/", 2)
    return path


def _selected_device_config(pytestconfig: pytest.Config) -> DeviceConfig | None:
    """What --device says the Device is: its config file, read for the tests."""
    path = _selected_device_path(pytestconfig)
    if path is None:
        return None
    try:
        return load_device_config(path)
    except ValueError as error:
        pytest.exit(str(error), 2)


@pytest.fixture(scope="session")
def device(pytestconfig: pytest.Config) -> DeviceConfig:
    """What the tests expect of the Device: name, USB ID, channels, capabilities (--device)."""
    config = _selected_device_config(pytestconfig)
    if config is None:
        pytest.exit("--device is required: the stem of a file in devices/, e.g. example_device", 2)
    return config
