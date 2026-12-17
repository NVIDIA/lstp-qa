# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Rising edges raised on a pin in the background, while the test does something else.

``rising_edges_in_background`` starts the pulses when the ``with`` block starts and always ends
the thread when the block ends, however it ends.  A pulse that fails is reported when the block
ends, not lost in the thread.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from utils.stimulus import PinDriver

JOIN_TIMEOUT_S = 10.0  # a pulse takes far less; a thread that outlives this is stuck


@contextmanager
def rising_edges_in_background(
    pin_driver: PinDriver, pin: int, count: int, spacing_s: float
) -> Iterator[None]:
    """Raise ``count`` rising edges on ``pin``, ``spacing_s`` seconds apart, from a thread.

    On leaving the block the thread is told to stop and is joined, so a test that fails halfway
    does not leave a pin driver pulsing under the next test's fixtures.  Fails the test if a
    pulse raised an error, or if the thread cannot be joined.  Waits for the pulses that are
    still due when the block ends normally.
    """
    stop = threading.Event()
    errors: list[BaseException] = []

    def raise_edges() -> None:
        try:
            for _ in range(count):
                if stop.wait(spacing_s):
                    return
                pin_driver.pulse(pin)
        except Exception as error:  # reported after the join, with the test's own result
            errors.append(error)

    thread = threading.Thread(target=raise_edges, name=f"edges-on-{pin}", daemon=True)
    thread.start()
    try:
        yield
        thread.join(JOIN_TIMEOUT_S + count * spacing_s)  # the edges still due
    finally:
        stop.set()
        thread.join(JOIN_TIMEOUT_S)
    if thread.is_alive():
        pytest.fail(f"the thread that raises edges on pin {pin} did not stop")
    if errors:
        pytest.fail(f"raising edges on pin {pin} failed: {type(errors[0]).__name__}: {errors[0]}")
