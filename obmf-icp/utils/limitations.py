# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a Device does not have to pass, as its device file says.

The tests are written for the whole specification, and a Device is expected to comply with as
much of it as it can.  Where it cannot, the device file lists the tests and the requirements that
do not apply, each with the reason, in a ``not_required`` section:

    not_required:
      tests:
        TS-WIRE-USB-011: the Device has no pad that the bench can drive
      requirements:
        GPIO-010: the Device does not implement drive strength

A test then reports "not required" instead of running when

* its test id is listed, or
* it covers requirements, and every one of them is listed.

A test that covers a listed requirement and another one still runs: the other requirement needs it.
The report (``tools/results_report.py --device <stem>``) shows a listed requirement as "not
required" in any case.  ``devices/example_device.yaml`` shows the section.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import yaml

from .device_config import find_device_file, read_device_yaml


class LimitationsError(ValueError):
    """The device file is missing, or its ``not_required`` section is not as expected."""


@dataclass(frozen=True)
class Limitations:
    device: str
    tests: dict[str, str] = field(default_factory=dict)  # test id -> reason
    requirements: dict[str, str] = field(default_factory=dict)  # requirement id -> reason

    def reason_not_required(self, test_id: str, covers: tuple[str, ...]) -> str | None:
        """Why the test does not apply to this Device, or ``None`` when it does."""
        if test_id in self.tests:
            return self.tests[test_id]
        if covers and all(requirement in self.requirements for requirement in covers):
            reasons = dict.fromkeys(self.requirements[requirement] for requirement in covers)
            return "; ".join(reasons)
        return None


def _reasons(section: object, where: str) -> dict[str, str]:
    if section is None:
        return {}
    if not isinstance(section, dict) or not all(
        isinstance(key, str) and isinstance(reason, str) and reason.strip()
        for key, reason in section.items()
    ):
        raise LimitationsError(f"{where}: a mapping of id to a reason, with no empty reason")
    return {str(key): str(reason).strip() for key, reason in section.items()}


def load_limitations(stem: str) -> Limitations:
    """The ``not_required`` section of ``devices/<stem>.yaml`` (empty when it has none)."""
    path = find_device_file(stem)
    if path is None:
        raise LimitationsError(f"no device file {stem}.yaml in devices/ or devices/simulator/")
    try:
        data = read_device_yaml(path)
    except (OSError, ValueError, yaml.YAMLError) as error:  # e.g. ``extends:`` of a missing file
        raise LimitationsError(f"{path}: {error}") from error
    section = data.get("not_required") or {}
    if not isinstance(section, dict):
        raise LimitationsError(
            f"{path}: not_required is a mapping with tests: and requirements:, not {section!r}"
        )
    unknown = set(section) - {"tests", "requirements"}
    if unknown:
        raise LimitationsError(
            f"{path}: not_required has {sorted(unknown)}; use tests: and requirements:"
        )
    return Limitations(
        device=str(data.get("name", stem)),
        tests=_reasons(section.get("tests"), f"{path}: not_required.tests"),
        requirements=_reasons(section.get("requirements"), f"{path}: not_required.requirements"),
    )
