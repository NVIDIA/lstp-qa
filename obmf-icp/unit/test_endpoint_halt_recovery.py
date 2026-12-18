# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""RAS-001 must distinguish an endpoint halt from a successful clear of an idle pipe."""

from __future__ import annotations

import pytest
from simulator.bench import SimulatorBench
from simulator.usb import BULK_OUT_ENDPOINT
from unit.fake_device import FakeTransport
from utils.checks import Checks
from utils.obmf.faults import Fault, inject
from utils.usb.usb import Speed, UsbStall, WireInterface
from wire.reliability import test_usb_faults


def test_oversized_out_uses_the_out_packet_size_including_the_terminating_zlp() -> None:
    transport = FakeTransport(mps=64, out_mps=32, speed=Speed.FULL)
    with WireInterface(transport) as link:
        assert not inject(link, Fault.OVERSIZED_TRANSFER)

    # The fake advertises 1024 bytes: 32 full packets, one too many and a ZLP (USB class §6.1).
    assert [len(packet) for packet in transport.out_packets] == [32] * 33 + [0]


@pytest.mark.parametrize(
    "on_simulator, stalled, halted, should_pass",
    [
        pytest.param(True, False, False, False, id="simulator-silently-dropped"),
        pytest.param(True, False, True, True, id="halt-after-last-ack"),
        pytest.param(False, False, True, True, id="device-halted-after-ack"),
        pytest.param(False, True, False, False, id="stall-without-endpoint-halt"),
    ],
)
def test_observe_the_halt_before_clearing_it(
    monkeypatch: pytest.MonkeyPatch,
    on_simulator: bool,
    stalled: bool,
    halted: bool,
    should_pass: bool,
) -> None:
    bench = SimulatorBench()
    check = Checks()
    with bench.open() as link:
        send = link.send_message
        limit = link.functional().w_max_wr_transfer_size

        def send_message(data: bytes) -> None:
            if len(data) <= limit:
                send(data)
                return
            assert len(data) == limit + link.max_out_packet_size
            if halted:
                bench.current.function.halted.add(BULK_OUT_ENDPOINT)
            if stalled:
                raise UsbStall("Bulk OUT reported STALL")

        monkeypatch.setattr(link, "send_message", send_message)
        monkeypatch.setattr(test_usb_faults, "SILENCE_WINDOW_S", 0.001)
        test_usb_faults.test_endpoint_halt_recovery(link, on_simulator, check)
        assert not link.bulk_out_halted()

    if should_pass:
        check.assert_all()
    else:
        with pytest.raises(pytest.fail.Exception, match="RAS-001: Bulk OUT halted after"):
            check.assert_all()


def test_silent_drop_is_not_evidence_of_halt_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    check = Checks()
    with SimulatorBench().open() as link:
        monkeypatch.setattr(test_usb_faults, "inject", lambda link, fault: False)
        monkeypatch.setattr(test_usb_faults, "SILENCE_WINDOW_S", 0.001)
        with pytest.raises(pytest.skip.Exception, match="no Bulk OUT halt"):
            test_usb_faults.test_endpoint_halt_recovery(link, False, check)
        check.assert_all()
