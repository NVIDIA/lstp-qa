# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""conftest.py: ``--soak-duration`` is the default only when it was not given."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from utils.params import SOAK_DURATION_S

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def root_conftest() -> ModuleType:
    spec = importlib.util.spec_from_file_location("obmf_root_conftest_soak", ROOT / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_without_the_option_the_soak_is_the_default_length(root_conftest: ModuleType) -> None:
    assert root_conftest.soak_duration(None) == SOAK_DURATION_S


def test_a_given_length_is_used_as_it_is(root_conftest: ModuleType) -> None:
    assert root_conftest.soak_duration(300.0) == 300.0
    assert root_conftest.soak_duration(0.5) == 0.5


@pytest.mark.parametrize("given", [0.0, -1.0])
def test_a_length_that_is_not_positive_is_refused(root_conftest: ModuleType, given: float) -> None:
    # 0 used to read as "not given" and start the one-hour default.
    with pytest.raises(pytest.UsageError, match="must be greater than 0"):
        root_conftest.soak_duration(given)
