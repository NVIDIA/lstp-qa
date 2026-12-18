# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run: tests that need equipment on the Device, which an unattended run does not have.

The tests here are written like those of ``wire/`` and use the same Setup fixtures, which this
file takes from ``wire/conftest.py``.  What they add is a tool that sits on the Device's pins,
buses or power: a logic analyser, an I2C bus fixture, a UART peer, a pin driver that times a pulse,
a hub that forces a USB speed.  The simulator has a model of each, so every test runs against it:

    .venv/bin/pytest manual --simulator --device simulator_usb_hub

On a real Device the person running them connects the equipment (README.md, "Manual tests").
A test whose tool the bench lacks skips with "this bench has no ...".  An unattended run does not
use this directory; collecting it (``pytest manual --collect-only``) shows a broken import.

The star import below hands on every fixture of ``wire/conftest.py``.  It would drop them silently
if that file defined ``__all__``; ``unit/test_manual_conftest_fixtures.py`` fails then.
"""

from wire.conftest import *  # noqa: F403  (the fixtures are what is wanted)
