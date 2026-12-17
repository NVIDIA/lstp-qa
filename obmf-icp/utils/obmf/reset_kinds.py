# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which Device Resets a bench can do, for the tests that try each kind of reset in turn.

A test that resets the Device by port reset, bus reset and power cycle needs a power switch for
the last one only.  The test takes ``optional_power_switch`` (``None`` on a bench with no switch),
runs the kinds ``resets_available`` returns, and ends with ``skip_when_power_cycle_was_left_out``.
The checks of the kinds that did run are reported first: a failed check fails the test, and only
a test whose checks all passed is skipped (with the reason), so it is not reported as passed.
"""

from __future__ import annotations

from utils.obmf.errors import ObmfUnavailable
from utils.obmf.faults import Reset
from utils.stimulus import PowerSwitch


def resets_available(power_switch: PowerSwitch | None) -> tuple[Reset, ...]:
    """The kinds of ``Reset`` the bench can do, in order: the power cycle only with a switch."""
    has_switch = power_switch is not None
    return tuple(kind for kind in Reset if kind is not Reset.POWER_CYCLE or has_switch)


def skip_when_power_cycle_was_left_out(power_switch: PowerSwitch | None) -> None:
    """Skip the test (after its checks) when the power-cycle part could not run."""
    if power_switch is None:
        raise ObmfUnavailable(
            "the power-cycle part did not run: this bench has no switch for the power"
        )
