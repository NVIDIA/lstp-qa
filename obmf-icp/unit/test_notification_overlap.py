# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Both the GPIO pulse and its notification must precede the first Bulk IN response."""

from __future__ import annotations

import pytest
from simulator.bench import DEFAULT_CONFIG, SimulatorBench
from utils.checks import Checks
from utils.device_config import load_device_config
from utils.obmf.messages import parse_message
from utils.obmf.multichannel import find_data_channels
from utils.usb.usb import Packet
from wire.multichannel import test_channel_stalls as stalls


@pytest.mark.parametrize("profile", ["simulator_interrupt_in", "simulator_interrupt_in_out"])
def test_notification_arrives_with_all_three_requests_outstanding(
    profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = DEFAULT_CONFIG.with_name(f"{profile}.yaml")
    device = load_device_config(path)
    bench = SimulatorBench(path)
    monkeypatch.setattr(stalls, "ROUND_COUNT", 1)
    monkeypatch.setattr(stalls, "EDGES_IN_THE_RUN", 1)
    monkeypatch.setattr(stalls, "SILENCE_WINDOW_S", 0.01)
    pending: set[int] = set()
    observations: list[tuple[str, set[int]]] = []

    def observe(kind: str, packet: Packet) -> None:
        if kind == "interrupt_in":
            observations.append(("notification", pending.copy()))
        elif kind in ("bulk_out", "bulk_in"):
            message = parse_message(packet.data)
            if kind == "bulk_out" and not message.rq_resp:
                pending.add(message.channel)
            elif kind == "bulk_in" and message.rq_resp:
                pending.remove(message.channel)

    with bench.open() as link:
        channels = find_data_channels(link, device)
        driver = bench.pin_driver()
        assert driver is not None
        pulse = driver.pulse

        def record_pulse(pin: int) -> None:
            observations.append(("pulse", pending.copy()))
            pulse(pin)

        monkeypatch.setattr(driver, "pulse", record_pulse)
        link.add_tap(observe)
        check = Checks()
        stalls.test_interrupt_traffic_during_bulk_traffic(link, channels, device, driver, check)
        check.assert_all()

    requested = {channels.gpio.number, channels.i2c.number, channels.serial.number}
    assert observations == [("pulse", requested), ("notification", requested)]
    assert not pending
