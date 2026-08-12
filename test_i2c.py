# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# I2C bus validation, i2cdetect, EEPROM, and bandwidth tests.
#
# Board config: ``i2c`` section in boards/<board>.yaml
#   devices:            bus_name -> [7-bit addresses]
#   fail_on_unexpected: bus_name -> bool; fail i2cdetect on extra addresses
#   i2c_eeprom:         bus_name -> {addr: [eeprom_type, size]}
#   bandwidth:          bus_name -> {addr, cases: [[read_bytes, min_mean_bps], ...]}; {} skips
#
# Usage: --suite i2c

from __future__ import annotations

import os
import re
import statistics
import struct
import subprocess
import time
import warnings

import pytest

import _priv
from _device_results import DeviceRunner, SETUP_ERROR_KEY, SUITE

try:
    import smbus2
except ImportError:
    smbus2 = None


class TestI2c:
    """I2C buses, address detection, and optional at24 EEPROM vs board YAML."""

    NO_DEVICES = "no i2c.devices in board YAML"
    DISCOVERY_SKIP = "I2C device not discovered (see test_expected_buses)"
    NO_EEPROM = "no i2c.i2c_eeprom in board YAML"
    NO_BANDWIDTH = "no i2c.bandwidth in board YAML"

    BW_CYCLES = 100
    BW_SLOW_CHECK_INTERVAL = 5
    BW_SLOW_THRESHOLD_FACTOR = 2.5
    EEPROM_WRITE_CYCLE_S = 0.05
    EEPROM_RANDOM_OFFSET = 0
    I2C_M_RECV_LEN = 0x0400
    I2C_CLIENT_PEC = 0x04
    I2C_SMBUS_BLOCK_MAX = 32
    SMBUS_BLOCK_LEN = 32
    SMBUS_BLOCK_OFFSET = 0

    # Pure I2C read wire bits: start (1) + addr/R/ACK (9) + stop (1) overhead,
    # plus 9 bits per data byte (8 data + ACK).
    I2C_READ_OVERHEAD_BITS = 11
    I2C_BITS_PER_READ_BYTE = 9

    AT24_PAGE_SIZES = {
        "24c01": 8,
        "24c02": 8,
        "24c04": 16,
        "24c08": 16,
        "24c16": 16,
        "24c32": 32,
        "24c64": 32,
        "24c128": 64,
        "24c256": 64,
        "24c512": 128,
    }

    @classmethod
    def _run(cls, cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, capture_output=True, text=True, check=True, **kwargs)

    @classmethod
    def get_expected_configs(cls, cfg: dict) -> dict[str, list[int]]:
        """Return ``i2c.devices`` as ``{bus_name: [addrs]}``."""
        return cfg.get("i2c", {}).get("devices", {})

    @staticmethod
    def _parent_bus_key(child_id: str) -> str:
        """Map ``bus@...`` child ids (EEPROM / BW cases) to the parent I2C bus name."""
        return child_id.split("@", 1)[0]

    @classmethod
    def discovery_mismatch_reason(cls, cfg: dict, i2c_buses: dict[str, int]) -> str | None:
        """Return a concise reason when discovered I2C buses differ from YAML."""
        expected = set(cls.get_expected_configs(cfg))
        discovered = set(i2c_buses)
        if discovered == expected:
            return None
        return (
            "I2C discovery failed; see test_expected_buses. "
            f"Missing I2C: {sorted(expected - discovered)!r}; "
            f"Unexpected I2C: {sorted(discovered - expected)!r}"
        )

    @classmethod
    def fail_on_unexpected_addresses(cls, i2c_cfg: dict, bus_name: str) -> bool:
        """Return whether ``i2cdetect`` must fail when extra addresses are detected."""
        cfg = (i2c_cfg.get("fail_on_unexpected") or {}).get(bus_name)
        return bool(cfg)

    @classmethod
    def parse_i2cdetect_addresses(cls, output: str) -> set[int]:
        """Parse ``i2cdetect -y`` output into a set of detected 7-bit addresses."""
        addrs: set[int] = set()
        cols, col_width = 16, 3  # each cell is two chars plus a separator space
        for line in output.splitlines():
            m = re.match(r"^([0-9a-f]{2}):(.*)$", line.rstrip())
            if not m:
                continue
            row_base = int(m.group(1), 16)
            # Fixed 16x3 grid; do not split() or strip leading spaces (omitted cols are blank).
            cells = m.group(2).ljust(cols * col_width)
            for col in range(cols):
                cell = cells[col * col_width : (col + 1) * col_width].strip()
                if not cell or cell == "--":
                    continue
                if cell == "UU":
                    addrs.add(row_base + col)
                    continue
                try:
                    addrs.add(int(cell, 16))
                except ValueError:
                    continue
        return addrs

    @classmethod
    def bits_per_read(cls, read_len: int) -> int:
        """I2C wire bits for a pure read of ``read_len`` bytes (incl. protocol overhead)."""
        return cls.I2C_READ_OVERHEAD_BITS + cls.I2C_BITS_PER_READ_BYTE * read_len

    @classmethod
    def parse_bandwidth_cfg(cls, i2c_cfg: dict) -> list[dict]:
        """Return ``[{bus_name, addr, cases: [(read_bytes, min_bps), ...]}, ...]``."""
        raw = i2c_cfg.get("bandwidth")
        if not raw:
            return []
        if not isinstance(raw, dict):
            raise ValueError("i2c.bandwidth must be a mapping of bus_name -> {addr, cases}")

        out: list[dict] = []
        for bus_name, entry in raw.items():
            if not isinstance(entry, dict):
                raise ValueError(f"i2c.bandwidth[{bus_name!r}] must be {{addr, cases}}: {entry!r}")
            if "addr" not in entry or "cases" not in entry:
                raise ValueError(f"i2c.bandwidth[{bus_name!r}] must include addr and cases")
            addr = int(entry["addr"])
            cases: list[tuple[int, int]] = []
            for case in entry["cases"] or []:
                if not isinstance(case, (list, tuple)) or len(case) != 2:
                    raise ValueError(
                        f"i2c.bandwidth[{bus_name!r}] case must be [read_bytes, bps]: {case!r}"
                    )
                read_len, min_bps = int(case[0]), int(case[1])
                if read_len < 0:
                    raise ValueError(f"invalid read size {read_len}")
                if min_bps < 0:
                    raise ValueError(f"invalid min bps {min_bps}")
                cases.append((read_len, min_bps))
            out.append({"bus_name": bus_name, "addr": addr, "cases": cases})
        return out

    @staticmethod
    def _bw_case_key(bus_name: str, addr: int, read_len: int) -> str:
        """Synthetic DeviceRunner key for one bandwidth case."""
        return f"{bus_name}@{addr:#x} len={read_len}"

    @classmethod
    def _format_bw_stats(cls, stats: dict, min_bps: int = 0) -> str:
        """Bandwidth stats suffix (no device label) for PASSED:/FAILED: folding."""
        bps = stats["mean_bps"]
        expected = f", expected >= {min_bps} bps" if min_bps else ""
        return f"{bps:.0f} bps ({bps / 1000:.1f} kbps), {stats['mean_ops']:.0f} ops/s{expected}"

    @classmethod
    def _format_bw_summary(cls, label: str, stats: dict, min_bps: int = 0) -> str:
        """Compact labeled bandwidth line (multichannel / legacy callers)."""
        return f"{label}: {cls._format_bw_stats(stats, min_bps)}"

    @classmethod
    def _i2c_pure_read(cls, bus: smbus2.SMBus, addr: int, buf: bytearray) -> None:
        """Perform a pure I2C read (no register/command write) via ``I2C_RDWR``."""
        msg = smbus2.i2c_msg.read(addr, len(buf))
        bus.i2c_rdwr(msg)
        if buf:
            buf[:] = bytes(msg)

    @classmethod
    def _write_eeprom_bytes(
        cls, bus_num: int, addr: int, offset: int, data: bytes, page_size: int
    ) -> None:
        pos = 0
        while pos < len(data):
            page_remaining = page_size - ((offset + pos) % page_size)
            chunk = data[pos : pos + page_remaining]
            with smbus2.SMBus(bus_num) as bus:
                bus.i2c_rdwr(smbus2.i2c_msg.write(addr, list(bytes([offset + pos]) + chunk)))
            time.sleep(cls.EEPROM_WRITE_CYCLE_S)
            pos += len(chunk)

    @classmethod
    def _smbus_block_read(cls, bus_num: int, addr: int, command: int, pec: bool) -> bytes:
        extra_len = 2 if pec else 1
        read_msg = smbus2.i2c_msg.read(addr, cls.I2C_SMBUS_BLOCK_MAX + extra_len)
        read_msg.flags |= cls.I2C_M_RECV_LEN | (cls.I2C_CLIENT_PEC if pec else 0)
        read_msg.buf[0] = bytes([extra_len])
        with smbus2.SMBus(bus_num) as bus:
            # SMBus block read writes the command byte, then reads a variable-length response.
            bus.i2c_rdwr(smbus2.i2c_msg.write(addr, [command]), read_msg)
        raw = bytes(read_msg)
        count = raw[0]
        return raw[1 : 1 + count]

    @classmethod
    def _crc8_pec(cls, data: bytes) -> int:
        crc = 0
        for byte in data:
            crc ^= byte
            for _ in range(8):
                if crc & 0x80:
                    crc = ((crc << 1) ^ 0x07) & 0xFF
                else:
                    crc = (crc << 1) & 0xFF
        return crc

    @classmethod
    def _smbus_block_pec(cls, addr: int, command: int, payload: bytes) -> int:
        count = len(payload)
        return cls._crc8_pec(bytes([(addr << 1) | 0, command, (addr << 1) | 1, count]) + payload)

    @classmethod
    def _prepare_smbus_block(cls, ctx: dict) -> bytes:
        payload = os.urandom(cls.SMBUS_BLOCK_LEN)
        frame = (
            bytes([len(payload)])
            + payload
            + bytes([cls._smbus_block_pec(ctx["_addr"], cls.SMBUS_BLOCK_OFFSET, payload)])
        )
        cls._write_eeprom_bytes(
            ctx["bus_num"], ctx["_addr"], cls.SMBUS_BLOCK_OFFSET, frame, ctx["page_size"]
        )
        return payload

    @classmethod
    def exercise_basic_transaction_paths(cls, ctx: dict) -> list[str]:
        """Exercise read, write, write-read, and no-stop LSTP I2C paths."""
        failures: list[str] = []
        bus_num = ctx["bus_num"]
        addr = ctx["_addr"]
        offset = cls.EEPROM_RANDOM_OFFSET
        random_bytes = os.urandom(2)

        try:
            with smbus2.SMBus(bus_num) as bus:
                # Write the EEPROM offset first to set its internal read pointer.
                bus.i2c_rdwr(smbus2.i2c_msg.write(addr, [offset]))
                bus.i2c_rdwr(smbus2.i2c_msg.read(addr, 1))
        except OSError as e:
            failures.append(f"read: {e}")

        try:
            cls._write_eeprom_bytes(bus_num, addr, offset, random_bytes[:1], ctx["page_size"])
        except OSError as e:
            failures.append(f"write: {e}")

        try:
            read_msg = smbus2.i2c_msg.read(addr, 1)
            with smbus2.SMBus(bus_num) as bus:
                # Combined write/read keeps the EEPROM offset write and data read in one transfer.
                bus.i2c_rdwr(smbus2.i2c_msg.write(addr, [offset]), read_msg)
            got = bytes(read_msg)
            if got != random_bytes[:1]:
                failures.append(f"write-read: expected {random_bytes[:1].hex()}, got {got.hex()}")
        except OSError as e:
            failures.append(f"write-read: {e}")

        try:
            cls._write_eeprom_bytes(bus_num, addr, offset, random_bytes, ctx["page_size"])
            read_msg = smbus2.i2c_msg.read(addr, 1)
            with smbus2.SMBus(bus_num) as bus:
                # Two writes before the read exercise the driver's no-stop path.
                bus.i2c_rdwr(
                    smbus2.i2c_msg.write(addr, [offset]),
                    smbus2.i2c_msg.write(addr, [offset + 1]),
                    read_msg,
                )
            got = bytes(read_msg)
            if got != random_bytes[1:]:
                failures.append(f"no-stop: expected {random_bytes[1:].hex()}, got {got.hex()}")
        except OSError as e:
            failures.append(f"no-stop: {e}")

        return failures

    @classmethod
    def exercise_emulated_smbus_block_read(cls, ctx: dict) -> list[str]:
        """Exercise SMBus block read with and without PEC using EEPROM contents."""
        failures: list[str] = []
        payload = cls._prepare_smbus_block(ctx)
        bus_num = ctx["bus_num"]
        addr = ctx["_addr"]

        try:
            got = cls._smbus_block_read(bus_num, addr, cls.SMBUS_BLOCK_OFFSET, pec=False)
            if got != payload:
                failures.append(f"smbus-block-read: expected {payload.hex()}, got {got.hex()}")
        except OSError as e:
            failures.append(f"smbus-block-read: {e}")

        payload = cls._prepare_smbus_block(ctx)
        try:
            got = cls._smbus_block_read(bus_num, addr, cls.SMBUS_BLOCK_OFFSET, pec=True)
            if got != payload:
                failures.append(f"smbus-block-read-pec: expected {payload.hex()}, got {got.hex()}")
        except OSError as e:
            failures.append(f"smbus-block-read-pec: {e}")

        return failures

    @classmethod
    def measure_read_bw(
        cls, bus_num: int, addr: int, read_len: int, cycles: int, expected_bps: int = 0
    ) -> dict | None:
        """Repeated pure I2C read; stats in effective wire bps; return ``None`` on setup failure."""
        bits = cls.bits_per_read(read_len)
        buf = bytearray(read_len)

        def stats(samples: list[int]) -> dict:
            return {
                "min_bps": bits * 1_000_000_000 / max(samples),
                "max_bps": bits * 1_000_000_000 / min(samples),
                "mean_bps": bits * 1_000_000_000 / statistics.mean(samples),
                "mean_ops": 1_000_000_000 / statistics.mean(samples),
                "n": len(samples),
            }

        try:
            bus = smbus2.SMBus(bus_num)
        except OSError:
            return None
        try:
            cls._i2c_pure_read(bus, addr, buf)
            samples: list[int] = []
            for cycle in range(1, cycles + 1):
                t0 = time.perf_counter_ns()
                cls._i2c_pure_read(bus, addr, buf)
                samples.append(time.perf_counter_ns() - t0)
                if (
                    expected_bps > 0
                    and cycle >= cls.BW_SLOW_CHECK_INTERVAL
                    and cycle % cls.BW_SLOW_CHECK_INTERVAL == 0
                ):
                    if stats(samples)["mean_bps"] < expected_bps / cls.BW_SLOW_THRESHOLD_FACTOR:
                        break
        except OSError:
            return None
        finally:
            bus.close()

        return stats(samples)

    @classmethod
    def get_eeprom_ids(cls, cfg: dict) -> list[str]:
        """Return EEPROM IDs from ``i2c.i2c_eeprom`` as ``bus_name@0xNN`` strings."""
        eeprom_cfg = cfg.get("i2c", {}).get("i2c_eeprom") or {}
        return [
            f"{bus_name}@{addr:#x}"
            for bus_name, devs in eeprom_cfg.items()
            if devs
            for addr in devs
        ]

    @classmethod
    def get_eeprom_transaction_targets(
        cls, cfg: dict, i2c_buses: dict[str, int]
    ) -> tuple[list[dict], list[str]]:
        """Return EEPROM targets without instantiating kernel at24 clients."""
        eeprom_cfg = cfg.get("i2c", {}).get("i2c_eeprom") or {}
        expected_buses = set(cls.get_expected_configs(cfg))
        targets: list[dict] = []
        failures: list[str] = []
        for bus_name, devs in eeprom_cfg.items():
            if not devs:
                continue
            bus_num = i2c_buses.get(bus_name)
            if bus_num is None:
                # A missing but expected bus is already reported by
                # test_expected_buses; only flag buses absent from i2c.devices.
                if bus_name not in expected_buses:
                    failures.append(f"{bus_name}: bus not in i2c.devices config")
                continue
            for addr, (dev_type, size) in devs.items():
                if dev_type not in cls.AT24_PAGE_SIZES:
                    failures.append(f"{bus_name} addr {addr:#x}: unknown AT24 type {dev_type!r}")
                    continue
                targets.append(
                    {
                        "bus_name": bus_name,
                        "bus_num": bus_num,
                        "_addr": addr,
                        "expected_size": size,
                        "page_size": cls.AT24_PAGE_SIZES[dev_type],
                    }
                )
        return targets, failures

    @classmethod
    def i2c_eeprom_install(cls, i2c_cfg: dict, i2c_buses: dict[str, int]) -> dict[str, dict]:
        """Instantiate all EEPROM devices via sysfs ``new_device``.

        Returns a dict keyed by eeprom_id (``bus_name@0xNN``).
        """
        eeprom_cfg = i2c_cfg.get("i2c_eeprom") or {}
        if not eeprom_cfg:
            return {}

        _priv.sudo_run(["modprobe", "at24"])
        contexts: dict[str, dict] = {}
        for bus_name, devs in eeprom_cfg.items():
            if not devs or bus_name not in i2c_buses:
                continue
            bus_num = i2c_buses[bus_name]
            bus_sysfs = f"/sys/bus/i2c/devices/i2c-{bus_num}"
            for addr, (dev_type, size) in devs.items():
                if dev_type not in cls.AT24_PAGE_SIZES:
                    raise ValueError(f"{bus_name} addr {addr:#x}: unknown AT24 type {dev_type!r}")
                dev_sysfs = f"{bus_sysfs}/{bus_num}-{addr:04x}"
                eeprom_path = f"{dev_sysfs}/eeprom"

                already = os.path.isdir(dev_sysfs)
                if not already:
                    _priv.sysfs_write(f"{bus_sysfs}/new_device", f"{dev_type} {addr:#x}\n")
                    time.sleep(0.5)

                # The at24 eeprom sysfs node is created mode 0600 root:root.
                # Hand it to the i2c group so test_eeprom_write_read can
                # os.pread/pwrite it without running pytest as root.
                if os.path.exists(eeprom_path):
                    _priv.sudo_run(["chgrp", "i2c", eeprom_path])
                    _priv.sudo_run(["chmod", "g+rw", eeprom_path])

                eeprom_id = f"{bus_name}@{addr:#x}"
                contexts[eeprom_id] = {
                    "bus_name": bus_name,
                    "bus_num": bus_num,
                    "dev_sysfs": dev_sysfs,
                    "eeprom_path": eeprom_path,
                    "expected_size": size,
                    "page_size": cls.AT24_PAGE_SIZES[dev_type],
                    "_remove_after": not already,
                    "_bus_sysfs": bus_sysfs,
                    "_addr": addr,
                }
        return contexts

    @classmethod
    def i2c_eeprom_teardown(cls, contexts: dict[str, dict]) -> None:
        """Remove all EEPROM devices that were created during install."""
        for ctx in contexts.values():
            if not ctx["_remove_after"] or not os.path.isdir(ctx["dev_sysfs"]):
                continue
            _priv.sysfs_write(f"{ctx['_bus_sysfs']}/delete_device", f"{ctx['_addr']:#x}\n")

    # ------------------------- I2C Tests -------------------------

    def test_expected_buses(self, board_cfg, i2c_buses) -> None:
        """Discovered I2C bus names must match board YAML exactly."""
        reason = self.discovery_mismatch_reason(board_cfg, i2c_buses)
        assert reason is None, "I2C bus names must match board YAML exactly.\n" + reason

    def test_i2cdetect_runs_cleanly(self, board_cfg, i2c_buses, request) -> None:
        """i2cdetect must exit 0 and produce a valid scan table for every bus."""
        runner = DeviceRunner(
            board_cfg, "i2c", "i2cdetect_runs_cleanly", skip=self.NO_DEVICES, request=request
        )
        expected = self.get_expected_configs(board_cfg)
        for device_label in expected:

            def _one(label=device_label) -> None:
                bus_num = i2c_buses[label]
                result = _priv.sudo_run(["i2cdetect", "-y", str(bus_num)])
                assert "0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f" in result.stdout, (
                    "Invalid i2cdetect scan table"
                )

            runner.run(device_label, _one, when=device_label in i2c_buses, skip=self.DISCOVERY_SKIP)
        runner.finish()

    def test_i2cdetect_expected_addresses(self, board_cfg, i2c_buses, request) -> None:
        """All YAML-expected addresses must ack; extras warn or fail per ``fail_on_unexpected``."""
        runner = DeviceRunner(
            board_cfg,
            "i2c",
            "i2cdetect_expected_addresses",
            requires=[("i2c", "i2cdetect_runs_cleanly")],
            skip=self.NO_DEVICES,
            request=request,
        )
        i2c_cfg = board_cfg.get("i2c", {})
        expected_cfgs = self.get_expected_configs(board_cfg)
        for device_label in expected_cfgs:

            def _one(label=device_label) -> None:
                addrs = expected_cfgs[label] or []
                bus_num = i2c_buses[label]
                result = _priv.sudo_run(["i2cdetect", "-y", str(bus_num)])
                detected = self.parse_i2cdetect_addresses(result.stdout)
                expected = set(addrs)
                unexpected = detected - expected
                strict = self.fail_on_unexpected_addresses(i2c_cfg, label)
                if unexpected:
                    msg = (
                        f"Unexpected I2C addresses on i2c-{bus_num}: "
                        f"{sorted(f'0x{a:02x}' for a in unexpected)!r}"
                    )
                    if strict:
                        pytest.fail(msg)
                    warnings.warn(msg, UserWarning, stacklevel=2)
                assert expected <= detected, (
                    "Missing expected I2C addresses: "
                    f"{sorted(f'0x{a:02x}' for a in expected - detected)!r}"
                )

            runner.run(device_label, _one, when=device_label in i2c_buses, skip=self.DISCOVERY_SKIP)
        runner.finish()

    def test_i2c_transaction_paths(self, board_cfg, i2c_buses, request) -> None:
        """Exercise LSTP I2C read, write, write-read, and no-stop paths."""
        if smbus2 is None:
            pytest.skip("smbus2 not installed")

        targets, failures = self.get_eeprom_transaction_targets(board_cfg, i2c_buses)
        if not targets and not failures:
            pytest.skip(self.NO_EEPROM)

        runner = DeviceRunner(
            board_cfg,
            "i2c",
            "i2c_transaction_paths",
            requires=[("i2c", "i2cdetect_expected_addresses")],
            request=request,
        )
        # Config / discovery errors are suite-level failures (not per bus).
        for msg in failures:
            runner.failed(SUITE, msg)

        by_bus: dict[str, list[dict]] = {}
        for target in targets:
            by_bus.setdefault(target["bus_name"], []).append(target)

        for bus_name, bus_targets in by_bus.items():

            def _one(name=bus_name, group=bus_targets) -> None:
                bus_failures: list[str] = []
                for target in group:
                    bus_failures.extend(
                        f"{target['bus_name']} (i2c-{target['bus_num']}) "
                        f"@{target['_addr']:#x}: {failure}"
                        for failure in self.exercise_basic_transaction_paths(target)
                    )
                assert not bus_failures, "\n".join(bus_failures)

            runner.run(bus_name, _one)
        runner.finish()

    def test_emulated_smbus_block_read(self, board_cfg, i2c_buses, request) -> None:
        """Exercise LSTP SMBus block read paths using EEPROM-backed random data."""
        if smbus2 is None:
            pytest.skip("smbus2 not installed")

        targets, failures = self.get_eeprom_transaction_targets(board_cfg, i2c_buses)
        if not targets and not failures:
            pytest.skip(self.NO_EEPROM)

        runner = DeviceRunner(
            board_cfg,
            "i2c",
            "emulated_smbus_block_read",
            requires=[("i2c", "i2cdetect_expected_addresses")],
            request=request,
        )
        for msg in failures:
            runner.failed(SUITE, msg)

        by_bus: dict[str, list[dict]] = {}
        for target in targets:
            by_bus.setdefault(target["bus_name"], []).append(target)

        for bus_name, bus_targets in by_bus.items():

            def _one(name=bus_name, group=bus_targets) -> None:
                bus_failures: list[str] = []
                for target in group:
                    bus_failures.extend(
                        f"{target['bus_name']} (i2c-{target['bus_num']}) "
                        f"@{target['_addr']:#x}: {failure}"
                        for failure in self.exercise_emulated_smbus_block_read(target)
                    )
                assert not bus_failures, "\n".join(bus_failures)

            runner.run(bus_name, _one)
        runner.finish()

    def test_i2c_bandwidth(self, board_cfg, i2c_buses, request) -> None:
        """Each ``i2c.bandwidth`` case must meet effective wire bps (one row per case)."""
        if smbus2 is None:
            pytest.skip("smbus2 not installed")

        i2c_cfg = board_cfg.get("i2c", {})
        targets = self.parse_bandwidth_cfg(i2c_cfg)
        if not targets:
            pytest.skip(self.NO_BANDWIDTH)

        runner = DeviceRunner(
            board_cfg,
            "i2c",
            "i2c_bandwidth",
            requires=[("i2c", "i2cdetect_expected_addresses", self._parent_bus_key)],
            finding="F22",
            request=request,
        )
        expected_buses = set(self.get_expected_configs(board_cfg))
        for target in targets:
            bus_name = target["bus_name"]
            addr = target["addr"]
            for read_len, min_bps in target["cases"]:
                case_key = self._bw_case_key(bus_name, addr, read_len)
                if bus_name not in expected_buses:
                    runner.failed(case_key, "bus not in i2c.devices config")
                    continue

                def _one(
                    name=bus_name, a=addr, length=read_len, floor=min_bps, key=case_key
                ) -> None:
                    stats = self.measure_read_bw(i2c_buses[name], a, length, self.BW_CYCLES, floor)
                    if stats is None:
                        pytest.fail("bus.read failed")
                    summary = self._format_bw_stats(stats, floor)
                    if stats["mean_bps"] < floor:
                        pytest.fail(summary)
                    runner.add_detail(key, summary)

                runner.run(case_key, _one, when=bus_name in i2c_buses, skip=self.DISCOVERY_SKIP)

        runner.finish()

    # ------------------------- EEPROM Tests -------------------------

    @staticmethod
    def _eeprom_targets(runner: DeviceRunner, i2c_eeproms: dict) -> dict[str, dict]:
        """Return per-EEPROM contexts; record a suite failure when setup could not run."""
        if err := i2c_eeproms.get(SETUP_ERROR_KEY):
            runner.failed(SUITE, f"EEPROM setup failed: {err}")
            return {}
        return {k: v for k, v in i2c_eeproms.items() if not k.startswith("_")}

    def test_eeprom_sysfs(self, board_cfg, i2c_eeproms: dict, request) -> None:
        """at24 device directory and eeprom attribute must exist in sysfs."""
        if not i2c_eeproms:
            pytest.skip(self.NO_EEPROM)
        runner = DeviceRunner(
            board_cfg,
            "i2c",
            "eeprom_sysfs",
            requires=[("i2c", "i2cdetect_expected_addresses", self._parent_bus_key)],
            request=request,
        )
        for eeprom_id, ctx in self._eeprom_targets(runner, i2c_eeproms).items():

            def _one(c=ctx) -> None:
                assert os.path.isdir(c["dev_sysfs"]), f"Missing {c['dev_sysfs']}"
                assert os.path.exists(c["eeprom_path"]), f"Missing {c['eeprom_path']}"

            runner.run(eeprom_id, _one)
        runner.finish()

    def test_eeprom_size(self, board_cfg, i2c_eeproms: dict, request) -> None:
        """EEPROM file size must match the expected capacity from board YAML."""
        if not i2c_eeproms:
            pytest.skip(self.NO_EEPROM)
        runner = DeviceRunner(
            board_cfg, "i2c", "eeprom_size", requires=[("i2c", "eeprom_sysfs")], request=request
        )
        for eeprom_id, ctx in self._eeprom_targets(runner, i2c_eeproms).items():

            def _one(c=ctx) -> None:
                size = os.path.getsize(c["eeprom_path"])
                exp = c["expected_size"]
                assert size == exp, f"EEPROM size: {size}, expected {exp}"

            runner.run(eeprom_id, _one)
        runner.finish()

    def test_eeprom_write_read(self, board_cfg, i2c_eeproms: dict, request) -> None:
        """Write incrementing 32-bit values across the full EEPROM, then verify."""
        if not i2c_eeproms:
            pytest.skip(self.NO_EEPROM)
        runner = DeviceRunner(
            board_cfg,
            "i2c",
            "eeprom_write_read",
            requires=[("i2c", "eeprom_size")],
            request=request,
        )
        for eeprom_id, ctx in self._eeprom_targets(runner, i2c_eeproms).items():

            def _one(c=ctx) -> None:
                ep = c["eeprom_path"]
                size = c["expected_size"]
                num_words = size // 4
                base = int(time.time()) & 0xFFFFFFFF

                pattern = struct.pack(
                    f"<{num_words}I", *(((base + i) & 0xFFFFFFFF) for i in range(num_words))
                )
                tail = size % 4
                if tail:
                    pattern += bytes(tail)

                page_size = c["page_size"]
                fd = os.open(ep, os.O_RDWR)
                try:
                    for off in range(0, len(pattern), page_size):
                        chunk = pattern[off : off + page_size]
                        nw = os.pwrite(fd, chunk, off)
                        assert nw == len(chunk), (
                            f"EEPROM pwrite at 0x{off:04x} wrote {nw}/{len(chunk)} bytes"
                        )
                    time.sleep(0.5)
                    rd = os.pread(fd, size, 0)
                    assert len(rd) == size, f"EEPROM pread returned {len(rd)}/{size} bytes"
                finally:
                    os.close(fd)

                mismatches = []
                for i in range(num_words):
                    off = i * 4
                    expected = struct.pack("<I", (base + i) & 0xFFFFFFFF)
                    actual = rd[off : off + 4]
                    if actual != expected:
                        mismatches.append(
                            f"offset 0x{off:04x}: expected {expected.hex()} got {actual.hex()}"
                        )
                assert not mismatches, (
                    f"{len(mismatches)}/{num_words} EEPROM words mismatched:\n"
                    + "\n".join(mismatches[:20])
                )

            runner.run(eeprom_id, _one)
        runner.finish()
