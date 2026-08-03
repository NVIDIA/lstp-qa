# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# GPIO enumeration, toggle, and bandwidth tests.
#
# Board config: ``gpio`` section in boards/<board>.yaml
#   devices:   chip_label -> offset -> [line_name, input|output|led]
#   bandwidth: expected bandwidth (ops/s; latency threshold derived as 1e6/ops µs/op)
#
# IRQ tests live in ``test_irq.py`` (``gpio.irq_loopback`` / ``gpio.irq_i2c_expander``).
# ``gc->names`` lists every pin; line count/names tests cover all rows.
# Direction/toggle/bandwidth tests run on ``gpio`` rows only.
#
# Usage: --suite gpio

from __future__ import annotations

import os
from pathlib import Path
import re
import statistics
import subprocess
import time

import pytest

from _device_results import PASSED, DeviceRunner

try:
    import gpiod
    from gpiod.line import Direction, Value
except ImportError:
    gpiod = None

_DISCOVERY_SKIP = "device not discovered (see test_expected_gpiochips)"


class TestGpio:
    """GPIO chips and lines vs board YAML."""

    # lstp-gpio.c registers LED pins with the LED class; gpiolib reports them as
    # input consumer="kernel", not as user-requestable outputs. YAML ``led`` rows
    # expect this string in the direction test.
    LED_GPIOINFO_DIRECTION = 'input consumer="kernel"'

    GPIOINFO_LINE_RE = re.compile(
        r'^\s*line\s+(\d+):\s*(?:"([^"]*)"|(\S+))\s+((?:input|output)(?:\s+consumer="[^"]*")?)'
    )

    TOGGLE_CYCLES = 500
    BW_CYCLES = 500
    BW_WARMUP = 10
    SUBPROCESS_TIMEOUT_S = 30

    @classmethod
    def _run(cls, cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        kwargs.setdefault("timeout", cls.SUBPROCESS_TIMEOUT_S)
        return subprocess.run(cmd, capture_output=True, text=True, check=True, **kwargs)

    @classmethod
    def get_expected_configs(cls, cfg: dict) -> dict:
        """Return ``gpio.devices`` as ``{chip_label: {offset: pin row}}``."""
        return cfg.get("gpio", {}).get("devices", {})

    @classmethod
    def expected_gpioinfo(cls, cfg: dict, chip_label: str) -> dict[int, dict[str, str]]:
        """Return expected gpioinfo fields per offset from ``[line_name, input|output|led]``."""
        rows = cls.get_expected_configs(cfg).get(chip_label) or {}
        lines: dict[int, dict[str, str]] = {}
        for off, entry in rows.items():
            if len(entry) != 2:
                raise ValueError(
                    f"Invalid pin entry (expected [line_name, input|output|led]): {entry!r}"
                )
            name, kind = entry[0], str(entry[1]).strip().lower()
            if kind == "led":
                lines[int(off)] = {
                    "name": name,
                    "kind": "led",
                    "direction": cls.LED_GPIOINFO_DIRECTION,  # not input|output from YAML
                }
            elif kind in ("input", "output"):
                lines[int(off)] = {"name": name, "kind": "gpio", "direction": kind}
            else:
                raise ValueError(f"Invalid pin kind {kind!r} in entry {entry!r}")
        return lines

    @classmethod
    def actual_gpioinfo(cls, chip_name: str) -> dict[int, dict[str, str]]:
        """Run ``gpioinfo`` on *chip_name* (gpiod v1/v2), as ``{offset: {name, direction}}``."""
        try:
            output = cls._run(["gpioinfo", "-c", chip_name]).stdout
        except FileNotFoundError:
            pytest.skip("gpioinfo not installed")
        except subprocess.TimeoutExpired as err1:
            pytest.fail(f"gpioinfo timed out with -c after {err1.timeout}s")
        except subprocess.CalledProcessError as err1:
            try:
                output = cls._run(["gpioinfo", chip_name]).stdout
            except FileNotFoundError:
                pytest.skip("gpioinfo not installed")
            except subprocess.TimeoutExpired as err2:
                pytest.fail(f"gpioinfo fallback timed out after {err2.timeout}s")
            except subprocess.CalledProcessError as err2:
                pytest.fail(
                    f"gpioinfo failed for {chip_name!r}:"
                    f" -c stderr={err1.stderr!r}, fallback stderr={err2.stderr!r}"
                )
        lines: dict[int, dict[str, str]] = {}
        for line in output.splitlines():
            m = cls.GPIOINFO_LINE_RE.match(line)
            if not m:
                continue
            lines[int(m.group(1))] = {"name": m.group(2) or m.group(3), "direction": m.group(4)}
        return lines

    @classmethod
    def diff_gpioinfo(
        cls, expected: dict[int, dict[str, str]], actual: dict[int, dict[str, str]], field: str
    ) -> tuple[list[str], list[str]]:
        """Compare ``expected_gpioinfo`` vs ``actual_gpioinfo`` on *field*."""
        mismatched = [
            (
                f"line {off} (expected "
                f"'{expected[off].get(field)}', "
                f"got '{actual.get(off, {}).get(field)}')"
            )
            for off in sorted(expected)
            if expected[off].get(field) != actual.get(off, {}).get(field)
        ]
        unexpected = [
            f"line {off} ('{actual[off].get(field)}')"
            for off in sorted(set(actual) - set(expected))
        ]
        return mismatched, unexpected

    @classmethod
    def toggle_line(cls, chip_name: str, offset: int, cycles: int) -> tuple[int, int]:
        """Toggle a GPIO output line for *cycles*; returns ``(write_errors, readback_errors)``."""
        try:
            request = gpiod.request_lines(
                f"/dev/{chip_name}",
                consumer="lstp_qa_toggle",
                config={offset: gpiod.LineSettings(direction=Direction.AS_IS)},
            )
        except OSError:
            return cycles, cycles

        try:
            value = Value.INACTIVE
            write_errors = 0
            readback_errors = 0
            for _ in range(cycles):
                value = Value.ACTIVE if value == Value.INACTIVE else Value.INACTIVE
                try:
                    request.set_value(offset, value)
                except OSError:
                    write_errors += 1
                    continue
                try:
                    if request.get_value(offset) != value:
                        readback_errors += 1
                except OSError:
                    readback_errors += 1
            return write_errors, readback_errors
        finally:
            request.release()

    @classmethod
    def _format_bw_stats(
        cls, label: str, stats: tuple[float, int, float, int, float], *, outcome: str | None = None
    ) -> str:
        """Format bandwidth stats with both ops/s and per-operation latency.

        Optional *outcome* (``PASSED`` / ``FAILED``) follows *label*, matching I2C
        ``device: FAILED: …`` FAILURES lines.
        """
        min_ops, min_cyc, max_ops, max_cyc, mean_ops = stats
        body = (
            f"mean={mean_ops:.0f} ops/s ({1_000_000 / mean_ops:.1f} µs/op), "
            f"min={min_ops:.0f} ops/s ({1_000_000 / min_ops:.1f} µs/op, cycle {min_cyc}), "
            f"max={max_ops:.0f} ops/s ({1_000_000 / max_ops:.1f} µs/op, cycle {max_cyc})"
        )
        if outcome:
            return f"{label}: {outcome}: {body}"
        return f"{label}: {body}"

    @classmethod
    def _format_bw_mean(cls, mean_ops: float, expected_ops: int = 0) -> str:
        """Compact mean bandwidth suffix for PASSED: folding / summaries."""
        detail = f"{mean_ops:.0f} ops/s ({1_000_000 / mean_ops:.0f} µs/op)"
        if expected_ops:
            detail += f", expected >= {expected_ops} ops/s"
        return detail

    @classmethod
    def _format_bw_summary(cls, label: str, stats: tuple[float, int, float, int, float]) -> str:
        """Compact one-line mean bandwidth for multichannel reporting."""
        *_, mean_ops = stats
        return f"{label}: {cls._format_bw_mean(mean_ops)}"

    @classmethod
    def measure_write_bw(
        cls, chip_name: str, offset: int, cycles: int, warmup: int
    ) -> tuple[float, int, float, int, float] | None:
        """Measure ``set_value`` bandwidth in ops/s.

        Returns ``(min_ops, min_cycle, max_ops, max_cycle, mean_ops)`` or ``None`` on setup failure.
        """
        try:
            request = gpiod.request_lines(
                f"/dev/{chip_name}",
                consumer="lstp_qa_bw_wr",
                config={offset: gpiod.LineSettings(direction=Direction.AS_IS)},
            )
        except OSError:
            return None

        try:
            value = Value.INACTIVE
            for _ in range(warmup):
                value = Value.ACTIVE if value == Value.INACTIVE else Value.INACTIVE
                try:
                    request.set_value(offset, value)
                except OSError:
                    return None

            samples: list[int] = []
            for _ in range(cycles):
                value = Value.ACTIVE if value == Value.INACTIVE else Value.INACTIVE
                t0 = time.perf_counter_ns()
                try:
                    request.set_value(offset, value)
                except OSError:
                    return None
                t1 = time.perf_counter_ns()
                samples.append(t1 - t0)

            slowest = max(range(len(samples)), key=lambda i: samples[i])
            fastest = min(range(len(samples)), key=lambda i: samples[i])
            mean_ns = statistics.mean(samples)
            min_ops = float("inf") if samples[slowest] == 0 else 1_000_000_000 / samples[slowest]
            max_ops = float("inf") if samples[fastest] == 0 else 1_000_000_000 / samples[fastest]
            mean_ops = float("inf") if mean_ns == 0 else 1_000_000_000 / mean_ns
            return min_ops, slowest, max_ops, fastest, mean_ops
        except OSError:
            return None
        finally:
            request.release()

    @classmethod
    def measure_read_bw(
        cls, chip_name: str, offset: int, cycles: int, warmup: int
    ) -> tuple[float, int, float, int, float] | None:
        """Measure ``get_value`` bandwidth in ops/s.

        Returns ``(min_ops, min_cycle, max_ops, max_cycle, mean_ops)`` or ``None`` on setup failure.
        """
        try:
            request = gpiod.request_lines(
                f"/dev/{chip_name}",
                consumer="lstp_qa_bw_rd",
                config={offset: gpiod.LineSettings(direction=Direction.AS_IS)},
            )
        except OSError:
            return None

        try:
            for _ in range(warmup):
                try:
                    request.get_value(offset)
                except OSError:
                    return None

            samples: list[int] = []
            for _ in range(cycles):
                t0 = time.perf_counter_ns()
                try:
                    request.get_value(offset)
                except OSError:
                    return None
                t1 = time.perf_counter_ns()
                samples.append(t1 - t0)

            slowest = max(range(len(samples)), key=lambda i: samples[i])
            fastest = min(range(len(samples)), key=lambda i: samples[i])
            mean_ns = statistics.mean(samples)
            min_ops = float("inf") if samples[slowest] == 0 else 1_000_000_000 / samples[slowest]
            max_ops = float("inf") if samples[fastest] == 0 else 1_000_000_000 / samples[fastest]
            mean_ops = float("inf") if mean_ns == 0 else 1_000_000_000 / mean_ns
            return min_ops, slowest, max_ops, fastest, mean_ops
        except OSError:
            return None
        finally:
            request.release()

    # ------------------------- GPIO Tests -------------------------

    def test_expected_gpiochips(self, board_cfg, gpio_chips) -> None:
        """Discovered GPIO chip labels must match board YAML exactly."""
        expected = set(self.get_expected_configs(board_cfg))
        discovered = set(gpio_chips)
        assert discovered == expected, (
            "GPIO chip labels must match board YAML exactly.\n"
            f"Missing: {sorted(expected - discovered)!r}\n"
            f"Unexpected: {sorted(discovered - expected)!r}"
        )

    def test_gpio_line_count(self, board_cfg, gpio_chips, request) -> None:
        """Gpiochip must expose every pin in board YAML (gpio and led rows)."""
        runner = DeviceRunner(board_cfg, "gpio", "gpio_line_count", request=request)
        for device_label in self.get_expected_configs(board_cfg):

            def _one(label=device_label) -> None:
                chip_name = gpio_chips[label]
                expected = self.expected_gpioinfo(board_cfg, label)
                actual = self.actual_gpioinfo(chip_name)
                assert len(actual) == len(expected), (
                    f"Expected {len(expected)} lines, got {len(actual)}"
                )
                ngpio_path = os.path.join("/sys/bus/gpio/devices", chip_name, "ngpio")
                if os.path.isfile(ngpio_path):
                    ngpio = int(Path(ngpio_path).read_text().strip())
                    assert len(expected) == ngpio, (
                        f"YAML lists {len(expected)} pins, chip ngpio={ngpio}"
                    )

            runner.run(device_label, _one, when=device_label in gpio_chips, skip=_DISCOVERY_SKIP)
        runner.finish()

    def test_gpio_line_names(self, board_cfg, gpio_chips, request) -> None:
        """All ``pin_names`` on the gpiochip (gpio and led rows) must match gpioinfo."""
        runner = DeviceRunner(
            board_cfg,
            "gpio",
            "gpio_line_names",
            requires=[("gpio", "gpio_line_count")],
            request=request,
        )
        for device_label in self.get_expected_configs(board_cfg):

            def _one(label=device_label) -> None:
                chip_name = gpio_chips[label]
                expected = self.expected_gpioinfo(board_cfg, label)
                actual = self.actual_gpioinfo(chip_name)
                mismatched, unexpected = self.diff_gpioinfo(expected, actual, "name")
                assert not mismatched and not unexpected, (
                    "GPIO chip line names must match board YAML exactly.\n"
                    "Mismatched:\n" + "\n".join(f"  {m}" for m in mismatched) + "\n"
                    "Unexpected:\n" + "\n".join(f"  {u}" for u in unexpected)
                )

            runner.run(device_label, _one, when=device_label in gpio_chips, skip=_DISCOVERY_SKIP)
        runner.finish()

    def test_gpio_line_directions(self, board_cfg, gpio_chips, request) -> None:
        """Gpioinfo direction must match board YAML for gpio and led rows. ``led`` rows expect
        ``input consumer=\"kernel\"`` (LED class registration)."""
        runner = DeviceRunner(
            board_cfg,
            "gpio",
            "gpio_line_directions",
            requires=[("gpio", "gpio_line_count")],
            request=request,
        )
        for device_label in self.get_expected_configs(board_cfg):

            def _one(label=device_label) -> None:
                expected = self.expected_gpioinfo(board_cfg, label)
                actual = self.actual_gpioinfo(gpio_chips[label])
                expected_gpio = {
                    off: line for off, line in expected.items() if line["kind"] == "gpio"
                }
                expected_led = {
                    off: line for off, line in expected.items() if line["kind"] == "led"
                }
                mismatched_gpio, _ = self.diff_gpioinfo(expected_gpio, actual, "direction")
                mismatched_led, _ = self.diff_gpioinfo(expected_led, actual, "direction")
                assert not mismatched_gpio and not mismatched_led, (
                    "GPIO line directions must match board YAML for gpio rows "
                    f"and LED rows must appear as {self.LED_GPIOINFO_DIRECTION!r}.\n"
                    "GPIO mismatched:\n" + "\n".join(f"  {m}" for m in mismatched_gpio) + "\n"
                    "LED mismatched:\n" + "\n".join(f"  {m}" for m in mismatched_led)
                )

            runner.run(device_label, _one, when=device_label in gpio_chips, skip=_DISCOVERY_SKIP)
        runner.finish()

    def test_gpio_toggle(self, board_cfg, gpio_chips, request) -> None:
        """Toggle each ``gpio`` output row; verify every set reads back."""
        if gpiod is None:
            pytest.skip("python3-gpiod not installed")
        runner = DeviceRunner(
            board_cfg,
            "gpio",
            "gpio_toggle",
            requires=[("gpio", "gpio_line_directions")],
            request=request,
        )
        for device_label in self.get_expected_configs(board_cfg):

            def _one(label=device_label) -> None:
                chip_name = gpio_chips[label]
                lines = self.expected_gpioinfo(board_cfg, label)
                outputs = [
                    off
                    for off, line in lines.items()
                    if line["kind"] == "gpio" and line["direction"] == "output"
                ]
                if not outputs:
                    pytest.skip(f"No gpio output rows configured for {label}")
                failures: list[str] = []
                for off in outputs:
                    write_err, read_err = self.toggle_line(chip_name, off, self.TOGGLE_CYCLES)
                    parts: list[str] = []
                    if write_err:
                        parts.append(f"{write_err}/{self.TOGGLE_CYCLES} writes failed")
                    if read_err:
                        parts.append(f"{read_err}/{self.TOGGLE_CYCLES} readbacks mismatched")
                    if parts:
                        failures.append(f"{label} line {off}: {', '.join(parts)}")
                assert not failures, "Toggle failures:\n" + "\n".join(failures)

            runner.run(device_label, _one, when=device_label in gpio_chips, skip=_DISCOVERY_SKIP)
        runner.finish()

    def test_gpio_write_bandwidth(self, board_cfg, gpio_chips, request) -> None:
        """Measure single-pin set_value bandwidth for every ``gpio`` output row."""
        if gpiod is None:
            pytest.skip("python3-gpiod not installed")
        expected_ops = board_cfg.get("gpio", {}).get("bandwidth", 0)
        runner = DeviceRunner(
            board_cfg,
            "gpio",
            "gpio_write_bandwidth",
            requires=[("gpio", "gpio_line_directions")],
            request=request,
        )
        device_ops: dict[str, list[float]] = {}
        for device_label in self.get_expected_configs(board_cfg):

            def _one(label=device_label) -> None:
                chip_name = gpio_chips[label]
                lines = self.expected_gpioinfo(board_cfg, label)
                outputs = [
                    off
                    for off, line in lines.items()
                    if line["kind"] == "gpio" and line["direction"] == "output"
                ]
                if not outputs:
                    pytest.skip(f"No gpio output rows configured for {label}")
                pin_lines: list[str] = []
                failed = False
                for off in outputs:
                    result = self.measure_write_bw(chip_name, off, self.BW_CYCLES, self.BW_WARMUP)
                    if result is None:
                        pin_lines.append(f"{label} line {off}: FAILED: could not request line")
                        failed = True
                        continue
                    *_, line_mean_ops = result
                    device_ops.setdefault(label, []).append(line_mean_ops)
                    pin_ok = not expected_ops or line_mean_ops >= expected_ops
                    pin_lines.append(
                        self._format_bw_stats(
                            f"{label} line {off}", result, outcome="PASSED" if pin_ok else "FAILED"
                        )
                    )
                    if not pin_ok:
                        failed = True
                if failed:
                    pytest.fail("\n".join(pin_lines))

            runner.run(device_label, _one, when=device_label in gpio_chips, skip=_DISCOVERY_SKIP)

        for label, vals in device_ops.items():
            if runner.outcome(label) == PASSED:
                runner.add_detail(label, self._format_bw_mean(sum(vals) / len(vals), expected_ops))
        runner.finish()

    def test_gpio_read_bandwidth(self, board_cfg, gpio_chips, request) -> None:
        """Measure single-pin get_value bandwidth for every ``gpio`` row."""
        if gpiod is None:
            pytest.skip("python3-gpiod not installed")
        expected_ops = board_cfg.get("gpio", {}).get("bandwidth", 0)
        runner = DeviceRunner(
            board_cfg,
            "gpio",
            "gpio_read_bandwidth",
            requires=[("gpio", "gpio_line_directions")],
            request=request,
        )
        device_ops: dict[str, list[float]] = {}
        for device_label in self.get_expected_configs(board_cfg):

            def _one(label=device_label) -> None:
                chip_name = gpio_chips[label]
                lines = self.expected_gpioinfo(board_cfg, label)
                gpio_offs = [off for off, line in lines.items() if line["kind"] == "gpio"]
                if not gpio_offs:
                    pytest.skip(f"No gpio rows configured for {label}")
                pin_lines: list[str] = []
                failed = False
                for off in gpio_offs:
                    result = self.measure_read_bw(chip_name, off, self.BW_CYCLES, self.BW_WARMUP)
                    if result is None:
                        pin_lines.append(f"{label} line {off}: FAILED: could not request line")
                        failed = True
                        continue
                    *_, line_mean_ops = result
                    device_ops.setdefault(label, []).append(line_mean_ops)
                    pin_ok = not expected_ops or line_mean_ops >= expected_ops
                    pin_lines.append(
                        self._format_bw_stats(
                            f"{label} line {off}", result, outcome="PASSED" if pin_ok else "FAILED"
                        )
                    )
                    if not pin_ok:
                        failed = True
                if failed:
                    pytest.fail("\n".join(pin_lines))

            runner.run(device_label, _one, when=device_label in gpio_chips, skip=_DISCOVERY_SKIP)

        for label, vals in device_ops.items():
            if runner.outcome(label) == PASSED:
                runner.add_detail(label, self._format_bw_mean(sum(vals) / len(vals), expected_ops))
        runner.finish()
