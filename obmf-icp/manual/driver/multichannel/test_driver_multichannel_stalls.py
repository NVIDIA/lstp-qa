# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual driver run, multichannel: a blocked I2C bus or a full tty buffer does not stall Linux.

Test spec: TS-DRV-MLTI-005, 006.

PROTOTYPE.  The bodies are the readable pseudo-code of the final tests; the helpers are named and
documented and not yet written.  Each test is skipped with ``reason="not implemented"``.

It is a manual test because it needs an instrument on the Device's pins or buses (see
``unit/test_no_instruments_outside_manual.py``).
"""

from __future__ import annotations


import pytest
from utils.checks import Checks
from utils.device_config import DeviceConfig
from utils.linux.clients import Clients
from utils.params import ROUND_COUNT
from utils.stimulus import I2cFixture, PinDriver, UartPeer

PATTERN = bytes(range(16))
MEMORY_OFFSET = 0
LOOP_TIMEOUT_S = 600.0
TTY_BLOCKED_WRITE_BYTES = 64 * 1024
KNOWN_LEVEL = 1
HELD_FOR_S = 2.0
HEAD_START_S = 0.1


# TS-DRV-MLTI-005  Blocked I2C bus through Linux  [Mandatory when present]
# Covers: MLTI-003
# Needs: linux-driver, gpio-tools, i2c-tools, tty-tools, i2c-fixture
# Run: manual
# Gate: Channel: I2C Controller.
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires("i2c_controller_channel", "bus_override")
def test_blocked_i2c_bus_through_linux(
    clients: Clients,
    device: DeviceConfig,
    pin_driver: PinDriver,
    i2c_fixture: I2cFixture,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back. The I2C fixture can hold SDA low, and automatic bus
    #   recovery is off.
    pin, line = clients.driven_input(device)
    pin_driver.set_level(pin, KNOWN_LEVEL)
    clients.memory_pattern_written(PATTERN)
    gpio_and_tty_problems: list[str] = []

    # Steps
    # 1. Hold SDA low with the I2C fixture. Run i2ctransfer to read the EEPROM.
    i2c_fixture.hold_sda_low(recoverable=False)
    blocked_read = clients.read_memory(MEMORY_OFFSET, len(PATTERN))

    # 2. While SDA stays held, for ROUND_COUNT rounds run gpioget of a driven pin and write 16
    #    characters to the tty, read back through the loopback.
    for round_number in range(ROUND_COUNT):
        gpio = clients.read_gpio_line(line)
        tty = clients.tty_loopback(PATTERN)
        if gpio.data != str(KNOWN_LEVEL).encode() or tty.data != PATTERN:
            gpio_and_tty_problems.append(f"round {round_number}")

    # 3. Release SDA and run the i2ctransfer again.
    i2c_fixture.release_sda()
    recovered_read = clients.read_memory(MEMORY_OFFSET, len(PATTERN))

    # Checks
    check.equal("MLTI-003", blocked_read.succeeded, False, "step 1 i2ctransfer succeeded")
    check.equal(
        "MLTI-003", gpio_and_tty_problems, [], "rounds where gpioget or the tty readback were wrong"
    )
    check.equal("MLTI-003", recovered_read.succeeded, True, "step 3 i2ctransfer succeeded")


# TS-DRV-MLTI-006  Full tty buffer through Linux  [Mandatory when present]
# Covers: MLTI-007
# Needs: linux-driver, gpio-tools, i2c-tools, tty-tools, uart-peer
# Run: manual
# Gate: Channel: Serial.
@pytest.mark.skip(reason="not implemented")
@pytest.mark.requires("serial_channel", "flow_control")
def test_full_tty_buffer_through_linux(
    clients: Clients,
    device: DeviceConfig,
    pin_driver: PinDriver,
    uart_peer: UartPeer,
    check: Checks,
):
    # Setup
    #   The driver is bound and has registered a gpiochip, an I2C adapter with an EEPROM and a
    #   tty. The UART is looped back. The UART peer holds the transmitter, so a large write fills
    #   the buffer.
    pin, line = clients.driven_input(device)
    pin_driver.set_level(pin, KNOWN_LEVEL)
    clients.memory_pattern_written(PATTERN)
    wrong_answers: list[str] = []

    # Steps
    # 1. Hold the UART peer's transmitter. Start a tty write of 64 KiB in the background.
    uart_peer.hold_transmitter()
    big_write = clients.start_tty_write(TTY_BLOCKED_WRITE_BYTES)

    # 2. While the write is blocked, for ROUND_COUNT rounds run gpioget of a driven pin and read
    #    the EEPROM with i2ctransfer.
    blocked_during_step_2 = True
    for round_number in range(ROUND_COUNT):
        blocked_during_step_2 &= big_write.is_blocked()
        gpio = clients.read_gpio_line(line)
        eeprom = clients.read_memory(MEMORY_OFFSET, len(PATTERN))
        if gpio.data != str(KNOWN_LEVEL).encode() or eeprom.data != PATTERN:
            wrong_answers.append(f"round {round_number}")

    # 3. Release the peer and wait for the write to end.
    uart_peer.release_transmitter()
    finished = big_write.wait(LOOP_TIMEOUT_S)

    # Checks
    check.true("MLTI-007", blocked_during_step_2, "the tty write is still blocked during step 2")
    check.equal("MLTI-007", wrong_answers, [], "rounds where gpioget or i2ctransfer failed")
    check.equal(
        "MLTI-007",
        (finished.succeeded, len(uart_peer.received())),
        (True, TTY_BLOCKED_WRITE_BYTES),
        "(the write ended, bytes the peer received) after the release",
    )
