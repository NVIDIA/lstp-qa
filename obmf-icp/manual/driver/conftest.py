# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Manual run of the driver tests: the Setup of ``driver/conftest.py``, and equipment.

The tests here are written like those of ``driver/`` and run with the driver bound (same
privileges, same module).  What they add is a tool on the Device's buses or lines: an I2C bus
fixture, a logic analyser.  The simulator models them, so every test also runs against it.
An unattended run does not use this directory; see ``manual/conftest.py``.
"""

import pytest
from driver.conftest import *  # noqa: F403  (the fixtures are what is wanted)
from utils.linux.sysfs import Sysfs


@pytest.fixture(scope="session", autouse=True)
def _needs_the_obmf_module() -> None:
    """A manual run on a host without the driver (a laptop, say) skips these tests."""
    if not Sysfs().driver_is_loaded():
        pytest.skip("the obmf kernel module is not loaded: these tests need Linux and the driver")
