# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# LSTP QA regression suite entry point.
#
# Usage examples:
#   .venv/bin/pytest lstp_test.py -v --tb=short --board HELLOWORLD547
#   .venv/bin/pytest lstp_test.py -v --tb=short --board HELLOWORLD547 --usb-path 1-1:1.0
#   .venv/bin/pytest lstp_test.py -v --tb=short --board HELLOWORLD547 --suite spi

from __future__ import annotations

from test_discovery import TestDiscovery
from test_spi import TestSpi
from test_gpio import TestGpio
from test_irq import TestIrq
from test_led import TestLed
from test_i2c import TestI2c
from test_uart import TestUart
from test_ipmi import TestIpmi
from test_multichannel import TestMultichannel


class LstpTestDiscovery(TestDiscovery):
    """Collected suite; logic in :class:`test_discovery.TestDiscovery`."""


class LstpTestSpi(TestSpi):
    """Collected suite; logic in :class:`test_spi.TestSpi`."""


class LstpTestGpio(TestGpio):
    """Collected suite; logic in :class:`test_gpio.TestGpio`."""


class LstpTestIrq(TestIrq):
    """Collected suite; logic in :class:`test_irq.TestIrq`."""


class LstpTestLed(TestLed):
    """Collected suite; logic in :class:`test_led.TestLed`."""


class LstpTestI2c(TestI2c):
    """Collected suite; logic in :class:`test_i2c.TestI2c`."""


class LstpTestUart(TestUart):
    """Collected suite; logic in :class:`test_uart.TestUart`."""


class LstpTestIpmi(TestIpmi):
    """Collected suite; logic in :class:`test_ipmi.TestIpmi`."""


class LstpTestMultichannel(TestMultichannel):
    """Collected suite; logic in :class:`test_multichannel.TestMultichannel`."""
