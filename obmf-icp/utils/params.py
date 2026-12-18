# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Program thresholds of the test specification (``requirements/test_spec/params.py``).

They are placeholders chosen by the program, not values from the OBMF-ICP specification (open
question OQ-17). A test uses the name, so changing a value here changes every test.
"""

from __future__ import annotations

# IDLE_WINDOW: how long Bulk IN is read to prove it is idle.  Defined here, and not in
# ``utils/usb/usb.py`` with the other timings, because ``usb.py`` takes RESPONSE_BOUND_S from here.
IDLE_WINDOW_S = 0.1

# RESPONSE_BOUND: longest time from the last byte of a request to the first byte of its response.
RESPONSE_BOUND_S = 1.0
# SILENCE_WINDOW: how long a test waits to prove that no response or message arrives.
SILENCE_WINDOW_S = 0.5

# APPLY_DEADLINE: longest time a test waits for the result of an apply or a channel reset to show.
APPLY_DEADLINE_S = 1.0
# APPLY_SETTLE: how long a utility waits after an apply that it does not poll. The apply bit reads
# 0 at once, and Errata 1 reports the result in CHANNEL_STATUS CONFIGURATION_VALID, which can
# already read 1 from the earlier configuration; a test that knows the value it expects polls it
# (`wait_for_configuration_valid`) up to the deadline.  Setup helpers and the Channel 0 apply,
# which has no status bit of its own, wait this fixed time, a program choice shorter than the
# deadline.
APPLY_SETTLE_S = 0.1

# HARNESS_WAIT: longest time a test waits for the Host driver to return an error.
HARNESS_WAIT_S = 5.0

# CAPTURE_WINDOW: how long the Host driver is captured with no request outstanding.
CAPTURE_WINDOW_S = 10.0
# RESUBMIT_GAP: longest time the Host driver may leave no Bulk IN read submitted, between one
# read ending and the next being submitted.  A program choice: the driver resubmits from the
# completion handler, so the gap is a few scheduler ticks (open question OQ-17).
RESUBMIT_GAP_S = 0.01

# BAUD_TOLERANCE: largest accepted error of a measured UART bit time, as a fraction (2 percent).
BAUD_TOLERANCE = 0.02

# I2C_THROUGHPUT_SHARE: smallest share of the I2C line rate (SCL kHz divided by 9 clocks per byte)
# that the largest requests must reach. The line rate is the ceiling; the address byte, the
# pointer and the USB round trip take the rest. A placeholder (open question OQ-17).
I2C_THROUGHPUT_SHARE = 0.4

# MIN_REQUESTS_PER_S: least request rate of a channel or of an I2C transfer size (STRS-006,
# I2CC-072).  A program placeholder (open question OQ-17).
MIN_REQUESTS_PER_S = 20
# LOADED_RATE_SHARE: least share of the rate a channel reaches alone that it keeps while the other
# channels are saturated (STRS-016, STRS-018).  A program placeholder (OQ-17).
LOADED_RATE_SHARE = 0.25
# I2C_SPEED_GAIN: least ratio of the largest-transfer read rate at 400 kHz to the rate at 100 kHz
# (I2CC-072).  A program placeholder (OQ-17).
I2C_SPEED_GAIN = 1.5

# CHANNEL_RESET_DEADLINE: the longest a channel reset may take (RAS-025: 500 ms).
CHANNEL_RESET_DEADLINE_S = 0.5
# ROUND_COUNT: rounds of a repeated multi-channel, fault or abuse check.
ROUND_COUNT = 100
# CYCLE_COUNT: cycles of a repeated reset, reconnect, rebind or enable check.
CYCLE_COUNT = 50
# SAMPLE_COUNT: timed requests behind one latency percentile or median.
SAMPLE_COUNT = 1000
# SOAK_DURATION: how long a soak runs, in seconds (1 h).
SOAK_DURATION_S = 3600.0
# MEASUREMENT_TIME: how long a bandwidth measurement runs, in seconds.
MEASUREMENT_TIME_S = 10.0
# FUZZ_COUNT: iterations of the packet fuzz soak.
FUZZ_COUNT = 1000
# EDGE_COUNT and EDGE_RATE: the notification burst, in edges and edges per second.
EDGE_COUNT = 200
EDGE_RATE_HZ = 100
# ANALYSER_RATE: lowest sample rate of the logic analyser, in samples per second.
ANALYSER_RATE_HZ = 1_000_000

# IDLE_WINDOW (how long Bulk IN is read to show it is idle) lives with the USB layer.
__all__ = [
    "ANALYSER_RATE_HZ",
    "APPLY_DEADLINE_S",
    "APPLY_SETTLE_S",
    "BAUD_TOLERANCE",
    "CAPTURE_WINDOW_S",
    "CHANNEL_RESET_DEADLINE_S",
    "CYCLE_COUNT",
    "EDGE_COUNT",
    "EDGE_RATE_HZ",
    "FUZZ_COUNT",
    "HARNESS_WAIT_S",
    "I2C_SPEED_GAIN",
    "I2C_THROUGHPUT_SHARE",
    "IDLE_WINDOW_S",
    "LOADED_RATE_SHARE",
    "MEASUREMENT_TIME_S",
    "MIN_REQUESTS_PER_S",
    "RESPONSE_BOUND_S",
    "RESUBMIT_GAP_S",
    "ROUND_COUNT",
    "SAMPLE_COUNT",
    "SILENCE_WINDOW_S",
    "SOAK_DURATION_S",
]
