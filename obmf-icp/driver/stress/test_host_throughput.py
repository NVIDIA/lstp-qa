# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run, stress: what loading every Linux interface costs each of them.

Test spec: TS-DRV-STRS-004 (Host driver, requirement STRS-018).

The Host's view of TS-WIRE-STRS-013: the driver, not the Device, may serialise the channels, for
example behind one lock, so a slow tty write would stall the pin and bus access of every other
client.  The share is a placeholder (``utils/params.py``, open question OQ-17).
"""

from __future__ import annotations

import pytest
from driver.eeprom import EepromClients
from utils.checks import Checks
from utils.i2c.adapter import I2cLimits
from utils.params import LOADED_RATE_SHARE, MEASUREMENT_TIME_S


# TS-DRV-STRS-004  Driver throughput alone and under combined load  [Mandatory]
# Covers: STRS-018
# Needs: linux-driver, gpio-tools, i2c-tools, tty-tools, pin-driver
# Run: nightly
@pytest.mark.slow
def test_driver_throughput_alone_and_under_combined_load(
    eeprom_clients: EepromClients,
    i2c_limits: I2cLimits,
    on_simulator: bool,
    check: Checks,
    record_property,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back.
    eeprom_clients.prepare_rate_reads(i2c_limits.max_read_length)
    record_property("i2c_read_bytes", i2c_limits.max_read_length)

    # Steps
    # 1. For MEASUREMENT_TIME each, run one client on its own: libgpiod reads of a driven pin,
    #    i2ctransfer reads of the largest size, and tty writes read back through the loopback.
    alone = eeprom_clients.rates(together=False, seconds=MEASUREMENT_TIME_S)

    # 2. For MEASUREMENT_TIME, run the three clients together and count the same.
    loaded = eeprom_clients.rates(together=True, seconds=MEASUREMENT_TIME_S)

    # 3. Record the rates alone and loaded, and their ratio, for each client.
    for name in alone.rates:
        record_property(f"{name}_alone_ops_per_second", alone.rates[name].operations_per_second)
        record_property(f"{name}_loaded_ops_per_second", loaded.rates[name].operations_per_second)
        record_property(f"{name}_alone_bytes_per_second", alone.rates[name].bytes_per_second)
        record_property(f"{name}_loaded_bytes_per_second", loaded.rates[name].bytes_per_second)
        baseline = alone.rates[name]
        if baseline.operations_per_second:
            ratio = loaded.rates[name].operations_per_second / baseline.operations_per_second
            record_property(f"{name}_loaded_ops_share", ratio)
        if baseline.bytes_per_second:
            ratio = loaded.rates[name].bytes_per_second / baseline.bytes_per_second
            record_property(f"{name}_loaded_bytes_share", ratio)

    # Checks
    #   The shares compare rates, so they are checked on a real Device only (on_simulator).
    for name in alone.rates if not on_simulator else ():
        # A client that completed nothing alone has a rate of 0, and every share of 0 is met.
        check.true(
            "STRS-018",
            alone.rates[name].operations_per_second > 0,
            f"{name} completed at least one operation when run alone",
        )
        check.at_least(
            "STRS-018",
            loaded.rates[name].operations_per_second,
            LOADED_RATE_SHARE * alone.rates[name].operations_per_second,
            f"{name} operations per second when all three run",
        )
        check.at_least(
            "STRS-018",
            loaded.rates[name].bytes_per_second,
            LOADED_RATE_SHARE * alone.rates[name].bytes_per_second,
            f"{name} bytes per second when all three run",
        )
    check.equal("STRS-018", alone.problems + loaded.problems, [], "failed or wrong client calls")
