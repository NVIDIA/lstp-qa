# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Pytest CLI options, session-scoped fixtures, and suite filtering.
# Per-device outcomes live in ``board_cfg['_results']`` (see ``_device_results``);
# tests loop over devices themselves and report one aggregated line each.

from __future__ import annotations

import os

import pytest

import _deviations
from _device_results import SETUP_ERROR_KEY, report_details
from board_config import BOARDS, read_board_cfg
from test_discovery import TestDiscovery
from test_gpio import TestGpio
from test_i2c import TestI2c
from test_led import TestLed
from test_spi import TestSpi
from test_uart import TestUart

_config = None

_SUITE_CLASS_MAP = {
    "spi": "Spi",
    "gpio": "Gpio",
    "led": "Led",
    "i2c": "I2c",
    "irq": "Irq",
    "uart": "Uart",
    "ipmi": "Ipmi",
}


def pytest_configure(config):
    global _config
    _config = config
    board = config.getoption("--board", default=None)
    _deviations.configure(board, read_board_cfg(board) if board else None)


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report):
    """Print attached detail lines below the test result."""
    report_details(_config, report)


def pytest_addoption(parser):
    parser.addoption(
        "--board", required=True, help="Board name to load expected config for (e.g. HELLOWORLD547)"
    )
    parser.addoption(
        "--usb-path",
        action="store",
        default=None,
        metavar="PATH",
        help=(
            "Optional basename under /sys/bus/usb/devices (e.g. 1-1:1.0); "
            "else first matching device is used."
        ),
    )
    parser.addoption(
        "--suite",
        action="store",
        default=None,
        metavar="NAME",
        choices=list(_SUITE_CLASS_MAP),
        help="Run discovery + one test suite (spi, gpio, led, i2c, irq, uart, ipmi); omit for all.",
    )


def pytest_collection_modifyitems(config, items):
    """Drop UART tests when the board has no loopback config; filter by ``--suite``."""
    board_name = config.getoption("--board")
    cfg = read_board_cfg(board_name)
    if cfg is None:
        avail = ", ".join(sorted(BOARDS)) or "(none)"
        raise pytest.UsageError(f"Unknown board {board_name!r} (available: {avail})")
    if not TestUart.get_loopback_device_labels(cfg):
        kept, deselected = [], []
        for item in items:
            name = item.cls.__name__ if item.cls else ""
            if "Uart" in name:
                deselected.append(item)
            else:
                kept.append(item)
        if deselected:
            config.hook.pytest_deselected(items=deselected)
            items[:] = kept

    suite = config.getoption("--suite", default=None)
    if not suite:
        return
    cls_suffix = _SUITE_CLASS_MAP[suite]
    selected, deselected = [], []
    for item in items:
        name = item.cls.__name__ if item.cls else ""
        if "Discovery" in name:
            selected.append(item)
        elif suite == "irq":
            if any(tag in name for tag in ("Irq", "Gpio")):
                selected.append(item)
            else:
                deselected.append(item)
        elif cls_suffix in name:
            selected.append(item)
        else:
            deselected.append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


@pytest.fixture(scope="session")
def board_name(request):
    return request.config.getoption("--board")


@pytest.fixture(scope="session")
def usb_path(request):
    return request.config.getoption("--usb-path")


@pytest.fixture(scope="session")
def board_cfg(board_name):
    cfg = read_board_cfg(board_name)
    if cfg is None:
        avail = ", ".join(sorted(BOARDS)) or "(none)"
        pytest.skip(f"unknown board {board_name!r} (available: {avail})")
    cfg.setdefault("_results", {})
    TestGpio.get_expected_configs(cfg)
    return cfg


# ------------------------- Discovery -------------------------


@pytest.fixture(scope="session")
def usb_sysfs(board_cfg, usb_path):
    if not TestDiscovery.is_driver_loaded():
        pytest.skip(
            f"lstp kernel module is not loaded (missing {TestDiscovery.LSTP_MODULE_SYSFS}); "
            "load with: sudo modprobe lstp"
        )
    try:
        resolved = TestDiscovery.choose_usb_basename(
            str(board_cfg.get("device_name") or ""), usb_path
        )
    except ValueError as e:
        pytest.fail(f"LSTP device not found: {e}")
    path = os.path.join(TestDiscovery.USB_DEVICES_ROOT, resolved)
    if not os.path.isdir(path):
        pytest.fail(f"LSTP device not found: {path} does not exist")
    return path


@pytest.fixture(scope="session")
def lstp_channels(usb_sysfs):
    return TestDiscovery.walk_channels(usb_sysfs)


@pytest.fixture(scope="session")
def spi_masters(lstp_channels):
    """SPI channel label -> sysfs master name (``spiN``)."""
    return {
        ch["name"]: ch["dev_name"]
        for ch in lstp_channels
        if ch["type"] == "spi" and ch.get("name") and ch.get("dev_name")
    }


@pytest.fixture(scope="session")
def gpio_chips(lstp_channels):
    return {
        ch["name"]: ch["dev_name"] for ch in lstp_channels if ch["type"] == "gpio" and ch["name"]
    }


@pytest.fixture(scope="session")
def led_devices(board_cfg):
    """Return LED sysfs names from ``gpio.devices`` rows tagged ``led``."""
    return list(TestLed.get_expected_configs(board_cfg)["led_devices"])


@pytest.fixture(scope="session")
def usb_leds(usb_sysfs):
    """Return LED names discovered under ``<usb>/leds/``."""
    return TestLed.discover_usb_leds(usb_sysfs)


@pytest.fixture
def led_reset(led_devices):
    """Clear patterns and park every configured LED around each test."""
    if not led_devices:
        pytest.skip(TestLed.NO_DEVICES)
    present = [name for name in led_devices if os.path.isdir(os.path.join(TestLed.LEDS_ROOT, name))]
    TestLed.clear_pattern_all(present)
    for name in present:
        TestLed.reset_led(name)
    yield
    TestLed.clear_pattern_all(present)
    for name in present:
        TestLed.reset_led(name)


@pytest.fixture(scope="session")
def i2c_buses(lstp_channels):
    return {
        ch["name"]: int(ch["dev_name"].removeprefix("i2c-"))
        for ch in lstp_channels
        if ch["type"] == "i2c" and ch["name"]
    }


@pytest.fixture(scope="session")
def uart_devices(lstp_channels):
    return {
        ch["name"]: ch["dev_name"] for ch in lstp_channels if ch["type"] == "uart" and ch["name"]
    }


@pytest.fixture(scope="session")
def ipmi_devices(lstp_channels):
    return {
        ch["name"]: ch["dev_name"] for ch in lstp_channels if ch["type"] == "ipmi" and ch["name"]
    }


# ------------------------- Device Setup / Teardown -------------------------


@pytest.fixture(scope="session")
def spidev_devices(spi_masters, board_cfg, lstp_channels, request):
    """Bind spidev, or return ``{_error: reason}`` when the bind could not run.

    Raising here would be reported as ERROR on every test requesting this
    session fixture, bypassing the per-device dependency map; ``pytest.skip``
    still propagates, since a skipped suite is the intended outcome.
    """
    try:
        ctx = TestSpi.spidev_install(spi_masters, board_cfg, lstp_channels)
    except pytest.fail.Exception as e:
        return {SETUP_ERROR_KEY: str(e) or "spidev install failed"}
    except Exception as e:  # noqa: BLE001 — surfaced per device by the SPI tests
        return {SETUP_ERROR_KEY: f"{e.__class__.__name__}: {e}"}
    request.addfinalizer(lambda: TestSpi.spidev_teardown(ctx))
    return ctx


@pytest.fixture(scope="session")
def i2c_eeproms(board_cfg, i2c_buses, request):
    """Instantiate at24 EEPROMs, or return ``{_error: reason}`` on setup failure."""
    i2c_cfg = board_cfg.get("i2c", {})
    try:
        contexts = TestI2c.i2c_eeprom_install(i2c_cfg, i2c_buses)
    except pytest.fail.Exception as e:
        return {SETUP_ERROR_KEY: str(e) or "EEPROM install failed"}
    except Exception as e:  # noqa: BLE001 — surfaced per device by the I2C tests
        return {SETUP_ERROR_KEY: f"{e.__class__.__name__}: {e}"}
    request.addfinalizer(lambda: TestI2c.i2c_eeprom_teardown(contexts))
    return contexts
