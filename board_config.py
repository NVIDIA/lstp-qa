# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Shared board-YAML loader for the LSTP QA suites (driver + wire).
#
# Dependency-light on purpose (pathlib + yaml only): the wire suite imports this
# directly rather than via lstp_test, so its raw-libusb path stays free of the
# driver-integration deps (spidev/smbus2/pyserial). Both suites use this as the
# single source of board truth.

from __future__ import annotations

from pathlib import Path

import yaml

BOARDS_DIR = Path(__file__).resolve().parent / "boards"


def load_boards(boards_dir: Path = BOARDS_DIR) -> dict[str, dict]:
    """Load ``boards/<stem>.yaml`` into ``{stem_lower: cfg}`` (empty if absent)."""
    boards: dict[str, dict] = {}
    if not boards_dir.is_dir():
        return boards
    for path in sorted(boards_dir.iterdir()):
        if path.suffix.lower() not in (".yaml", ".yml"):
            continue
        boards[path.stem.lower()] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return boards


BOARDS: dict[str, dict] = load_boards()


def read_board_cfg(board_name: str) -> dict | None:
    """Board dict from ``boards/<stem>.yaml``, or ``None`` if unknown."""
    return BOARDS.get(board_name.strip().lower())
