# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""I2C controller channel, OBMF-ICP 1.0.0 §5.6 (Tables 25, 26, 28, 69, 79).

Request:   command (bit 7 = no STOP), 7-bit address, read length (2 bytes), bytes to write.
Response:  command, bytes read (2 bytes), reserved, then the bytes read.
Commands:  0 Read, 1 Write, 2 Block Write Read, 3 Write-Read.  Host Notify is not modelled (the hub
           has no I2C target role).  A Read with Read Length 0 and a Write with no data are the
           address-only operations (SMBus Quick Command).  Bit 7 of a Write-Read is kept in the
           bus log (``no_stop``): a repeated START between the phases, in place of a STOP.
Block:     command 2 writes the write field (command code, and for a process call the count and
           the data), then reads the count byte the target sends and that many data bytes.
           Read Length 0 is a block without PEC, 1 adds one byte, the PEC byte.  Any other Read
           Length is invalid: the specification does not define it.
PEC:       passes through.  The Host appends the PEC byte to the write field and the controller
           sends it on; a target sends its PEC byte as the last byte of a read and the controller
           returns it.  Nothing checks or fixes it (``utils/smbus.py`` computes one).
Targets:   one per ``devices:`` entry of the YAML (``i2c_targets.py``), and the ones a lab adds
           (``add_target``).  An address nobody has, and the target of a write cycle, answer with
           status 0x43 (NACK); so does a target that refuses a data byte (``nack_data_byte``).
Alert:     a target with ``alert: true`` can pull SMBALERT# low (``raise_alert``).  The pin is the
           GPIO input ``alert_pin``.  A read of the Alert Response Address 0x0C returns the
           address of the alerting target shifted left by one and lets the pin go high again.

What the YAML decides (``utils/device_i2c.py``):
  speeds        apply refuses a speed code the controller does not list
  options       the bits of I2C_CONTROLLER_OPTIONS, and the control bits that work: bus recovery
                (TRIGGER_BUS_RECOVERY), automatic recovery, SDA and SCL override
  timeouts      the two timeout fields, and the glitch filter field, are refused unless the
                controller implements them; ARBITRATION_RETRIES may be 0 up to the maximum

Faults (``I2cFaults``) are what a lab would do to the bus; the control channel and the I2C fixture
arm them.  Time does not pass: a held line is reported as a timeout at once.

    scl_held_low       status 0x40 (a timeout field is set) or the generic TIMEOUT 0x02 (MSG-034)
    sda_stuck          the same; ``target``: nine clock pulses of a bus recovery free it
    bus_busy           another controller owns the bus: status 0x42
    nack_requests      the next n requests are not acknowledged: status 0x43
    lost_arbitrations  the controller loses arbitration n times; it retries ARBITRATION_RETRIES
                       times, and returns 0x41 when the retries are used up

An overridden line is reported as bus busy (0x42), as the hub profile says.
"""

from __future__ import annotations

import struct
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from utils.device_i2c import (
    ALERT_RESPONSE_ADDRESS,
    I2C_SPEED_CODES,
    I2cDevice,
    I2cSettings,
    check_address,
)
from utils.stimulus import ALWAYS, BusTransfer

from . import registers as reg
from . import trace
from .channel import Channel, Rejection
from .i2c_targets import DataNack, Target
from .messages import Status

# speed, options (read-only), glitch filter width ns, SCL and SDA low timeout ms, arbitration
# retries (Table 79, Errata 1 issue 9).
CONFIG = struct.Struct("<BBHBBB")
REQUEST = struct.Struct("<BBH")  # command | no_stop << 7, address, read length
RESPONSE = struct.Struct("<BHB")  # command, bytes read, reserved
READ, WRITE, BLOCK_READ, WRITE_READ = 0, 1, 2, 3
BUS_TIMEOUT, ARBITRATION_LOST, BUS_BUSY, NACK = 0x40, 0x41, 0x42, 0x43  # Table 25
COMMAND_NAMES = {
    READ: "Read",
    WRITE: "Write",
    BLOCK_READ: "Block Write Read",
    WRITE_READ: "Write-Read",
}
SPEED_KHZ = {code: khz for khz, code in I2C_SPEED_CODES.items()}
BUS_LOG_SIZE = 1000
RECOVERY_KHZ = 100  # the nine clock pulses of a bus recovery run at the standard-mode rate

# CHANNEL_SPECIFIC_STATUS (Table 69): sticky bits
STATUS_SDA_LOW_TIMEOUT = 1 << 0
STATUS_SCL_LOW_TIMEOUT = 1 << 1
STATUS_BUS_RECOVERY_FAILED = 1 << 2
STATUS_BUS_RECOVERY_SUCCESS = 1 << 3
# CHANNEL_SPECIFIC_CONTROL (Table 69)
CONTROL_SDA_STATE = 1 << 0
CONTROL_SCL_STATE = 1 << 1
CONTROL_TRIGGER_BUS_RECOVERY = 1 << 2
CONTROL_CLEAR_STATUS = 1 << 3
CONTROL_AUTO_BUS_RECOVERY_ENABLE = 1 << 4
CONTROL_SDA_OVERRIDE_ENABLE = 1 << 5
CONTROL_SCL_OVERRIDE_ENABLE = 1 << 6


class BlockTooLong(Exception):
    """The target announced a block that does not fit the response."""


SDA_STUCK_TARGET = "target"  # a target holds SDA low until it sees nine clock pulses
SDA_STUCK_PERMANENT = "permanent"  # nothing frees it


@dataclass
class I2cFaults:
    scl_held_low: bool = False
    sda_stuck: str = ""  # "", SDA_STUCK_TARGET or SDA_STUCK_PERMANENT
    bus_busy: bool = False
    nack_requests: int = 0  # a count, or ALWAYS
    lost_arbitrations: int = 0  # a count, or ALWAYS

    def armed(self) -> list[str]:
        """One phrase for each fault that is armed, for ``status``."""
        armed = []
        if self.scl_held_low:
            armed.append("I2C: SCL held low")
        if self.sda_stuck:
            armed.append(f"I2C: SDA stuck low ({self.sda_stuck})")
        if self.bus_busy:
            armed.append("I2C: bus busy (another controller)")
        if self.nack_requests:
            armed.append(f"I2C: {_count(self.nack_requests)} request(s) not acknowledged")
        if self.lost_arbitrations:
            armed.append(f"I2C: arbitration lost {_count(self.lost_arbitrations)} time(s)")
        return armed


def _count(value: int) -> str:
    return "every" if value == ALWAYS else str(value)


class I2cControllerChannel(Channel):
    type_code = reg.TYPE_I2C_CONTROLLER
    CLEAR_STATUS_BIT = CONTROL_CLEAR_STATUS
    CONTROL_RESET_VALUE = CONTROL_SDA_STATE | CONTROL_SCL_STATE  # both lines released
    STATUS_NAMES = {
        BUS_TIMEOUT: "bus timeout", ARBITRATION_LOST: "arbitration lost",
        BUS_BUSY: "bus busy", NACK: "NACK",
    }  # fmt: skip

    def __init__(
        self,
        number: int,
        name: str,
        uses_gpio: tuple[int, ...],
        settings: I2cSettings,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._clock = clock
        self.faults = I2cFaults()
        self.bus_log: deque[BusTransfer] = deque(maxlen=BUS_LOG_SIZE)
        self.recovery_clock_pulses = 0  # SCL pulses of every bus recovery so far
        self._reads = False  # the request being handled has a read phase
        self._no_stop = False  # ... and no STOP between its two phases
        self.targets = self._config_targets()
        self.alerting: list[int] = []  # addresses of the targets that pull SMBALERT# low
        self.alert_line: Callable[[int], None] = lambda level: None  # the Device sets this
        # the control bits that the options make work; the rest read 0
        self.CONTROL_VALUE_BITS = (
            CONTROL_SDA_STATE
            | CONTROL_SCL_STATE
            | (CONTROL_AUTO_BUS_RECOVERY_ENABLE if settings.auto_bus_recovery else 0)
            | (CONTROL_SDA_OVERRIDE_ENABLE | CONTROL_SCL_OVERRIDE_ENABLE
               if settings.bus_override else 0)
        )  # fmt: skip
        default = CONFIG.pack(settings.default_speed_code, settings.options_byte, 0, 0, 0, 0)
        super().__init__(number, name, default, uses_gpio)

    # ---- configuration
    def config_byte_writable(self, index: int) -> bool:
        return index != 1  # the options byte is read-only

    def validate(self, config: bytes) -> Rejection | None:
        speed, _, glitch_ns, scl_timeout_ms, sda_timeout_ms, retries = CONFIG.unpack(config)
        settings = self.settings
        if speed not in SPEED_KHZ:
            return Rejection(f"I2C_CONTROLLER_SPEED {speed} is reserved")
        if speed not in settings.speed_codes:
            return Rejection(f"I2C_CONTROLLER_SPEED {speed} ({SPEED_KHZ[speed]} kHz) not supported")
        if glitch_ns and not settings.glitch_filter:
            return Rejection("GLITCH_FILTER_WIDTH_NS: no glitch filter")
        if (scl_timeout_ms or sda_timeout_ms) and not settings.bus_timeouts:
            return Rejection("SCL/SDA_LOW_TIMEOUT_MS: no bus timeouts")
        if retries > settings.max_arbitration_retries:
            return Rejection(
                f"ARBITRATION_RETRIES {retries} above {settings.max_arbitration_retries}"
            )
        return None

    def on_applied(self) -> None:
        fields = CONFIG.unpack(self.applied)
        (self.speed_code, _, _, self.scl_timeout_ms, self.sda_timeout_ms, self.retries) = fields

    @property
    def scl_khz(self) -> int:
        """The clock the controller runs at now."""
        return SPEED_KHZ[self.speed_code]

    # ---- the control register: TRIGGER_BUS_RECOVERY is an action, not a stored bit
    def write_byte(self, offset: int, value: int) -> str | None:
        ignored = super().write_byte(offset, value)
        if (
            offset == self.header.specific_control
            and value & CONTROL_TRIGGER_BUS_RECOVERY
            and self.settings.bus_recovery
        ):
            self._recover("requested by the Host")
        return ignored

    def _control(self, bit: int) -> bool:
        return bool(self.specific_control & bit)

    def _overridden_low(self, enable_bit: int, state_bit: int) -> bool:
        return (
            self.settings.bus_override
            and self._control(enable_bit)
            and not self._control(state_bit)
        )

    def _recover(self, why: str) -> None:
        """Bus recovery: nine clock pulses on SCL.  Succeeds when both lines are free after."""
        self.recovery_clock_pulses += 9
        if self.faults.sda_stuck == SDA_STUCK_TARGET:
            self.faults.sda_stuck = ""
        sda_low = self.faults.sda_stuck or self._overridden_low(
            CONTROL_SDA_OVERRIDE_ENABLE, CONTROL_SDA_STATE
        )
        scl_low = self.faults.scl_held_low or self._overridden_low(
            CONTROL_SCL_OVERRIDE_ENABLE, CONTROL_SCL_STATE
        )
        succeeded = not (sda_low or scl_low)
        outcome = STATUS_BUS_RECOVERY_SUCCESS if succeeded else STATUS_BUS_RECOVERY_FAILED
        self.sticky = (
            self.sticky & ~(STATUS_BUS_RECOVERY_SUCCESS | STATUS_BUS_RECOVERY_FAILED)
        ) | outcome
        trace.say(
            "%s: bus recovery (%s): 9 clock pulses, %s", self.label, why,
            "both lines free" if succeeded else "a line is still low: BUS_RECOVERY_FAILED",
        )  # fmt: skip

    # ---- the targets: what the lab can change on the bus
    def _config_targets(self) -> dict[int, Target]:
        return {d.address: Target(d, self._clock) for d in self.settings.devices}

    def target(self, address: int) -> Target:
        found = self.targets.get(address)
        if found is None:
            raise ValueError(f"no I2C target at {address:#04x}")
        return found

    def add_target(self, address: int, data: bytes = b"", *, alert: bool = False) -> None:
        """A 256-byte memory target of the lab at ``address``, replacing any target there."""
        device = I2cDevice(address=address, type="eeprom", name="lab target", size=256, alert=alert)
        check_address(device.address)
        target = Target(device, self._clock)
        target.preload(0, data)
        self.targets[address] = target
        trace.say("%s: lab target at %#04x", self.label, address)

    def remove_target(self, address: int) -> None:
        self.target(address)
        del self.targets[address]
        if address in self.alerting:
            self.alerting.remove(address)
            if not self.alerting:
                self.alert_line(1)
        trace.say("%s: target at %#04x removed", self.label, address)

    def restore_targets(self) -> None:
        """The targets the device config lists, as they were at power on."""
        self.targets = self._config_targets()
        self.alerting.clear()
        self.alert_line(1)

    # ---- the SMBus alert
    def raise_alert(self, address: int) -> None:
        """The target at ``address`` pulls SMBALERT# low and keeps it there."""
        target = self.targets.get(address)
        if target is None or not target.device.alert:
            raise ValueError(f"the I2C device at {address:#04x} cannot raise SMBALERT#")
        if address not in self.alerting:
            self.alerting.append(address)
        trace.say("%s: %#04x pulls SMBALERT# low", self.label, address)
        self.alert_line(0)

    def _answer_alert(self, command: int, read_length: int) -> tuple[int, bytes]:
        """A read of the Alert Response Address: the lowest alerting address answers."""
        if command != READ or not self.alerting:
            self._log(ALERT_RESPONSE_ADDRESS, b"", b"", "nack")
            return NACK, b""
        address = min(self.alerting)
        self.alerting.remove(address)
        if not self.alerting:
            self.alert_line(1)  # SMBALERT# released
        data = (bytes([address << 1]) + b"\xff" * read_length)[:read_length]
        self._log(ALERT_RESPONSE_ADDRESS, b"", data, "ok")
        return Status.SUCCESS, RESPONSE.pack(READ, len(data), 0) + data

    # ---- the bus log and the faults
    def _log(self, address: int, write: bytes, read: bytes, outcome: str) -> None:
        self.bus_log.append(
            BusTransfer(
                address, write, read, self.scl_khz, outcome,
                reads=self._reads, no_stop=self._no_stop,
            )
        )  # fmt: skip

    # ---- the lines, as an analyser sees them
    @property
    def sda_high(self) -> bool:
        return not (
            self.faults.sda_stuck
            or self._overridden_low(CONTROL_SDA_OVERRIDE_ENABLE, CONTROL_SDA_STATE)
        )

    @property
    def scl_high(self) -> bool:
        return not (
            self.faults.scl_held_low
            or self._overridden_low(CONTROL_SCL_OVERRIDE_ENABLE, CONTROL_SCL_STATE)
        )

    def _take(self, name: str) -> bool:
        """Use up one of a counted fault.  False if it is not armed."""
        left = getattr(self.faults, name)
        if left == 0:
            return False
        if left != ALWAYS:
            setattr(self.faults, name, left - 1)
        return True

    def release_faults(self) -> None:
        self.faults = I2cFaults()

    def describe_request(self, payload: bytes) -> str:
        if len(payload) < REQUEST.size:
            return f"malformed: {trace.hex_bytes(payload)}"
        command_byte, address, read_length = REQUEST.unpack_from(payload)
        name = COMMAND_NAMES.get(command_byte & 0x7F, f"command {command_byte & 0x7F}")
        stop = " (no STOP)" if command_byte & 0x80 else ""
        write = payload[REQUEST.size :]
        return (
            f"{name}{stop} target {address:#04x}, write [{trace.hex_bytes(write)}], "
            f"read {read_length} byte(s)"
        )

    def describe_response(self, payload: bytes) -> str:
        command, count, _ = RESPONSE.unpack_from(payload)
        name = COMMAND_NAMES.get(command, f"command {command}")
        return f"{name}: {count} byte(s) read [{trace.hex_bytes(payload[RESPONSE.size :])}]"

    def handle(self, payload: bytes) -> tuple[int, bytes]:
        if len(payload) < REQUEST.size:
            return Status.INVALID, b""
        command_byte, address, read_length = REQUEST.unpack_from(payload)
        command = command_byte & 0x7F
        write = payload[REQUEST.size :]
        self._reads = command != WRITE
        # SMBus ends the write phase of a block read with a repeated START; a write-read follows
        # bit 7 of the command.
        self._no_stop = command == BLOCK_READ or (
            command == WRITE_READ and bool(command_byte & 0x80)
        )
        if address > 0x7F or not self._command_fits(command, write, read_length):
            return Status.INVALID, b""
        if read_length > self.max_response_payload - RESPONSE.size:
            return Status.SIZE_NOT_SUPPORTED, b""
        problem = self._bus_problem()
        if problem is not None:
            status, why = problem
            self._log(address, write, b"", why)
            return status, b""
        if self._take("nack_requests"):
            self._log(address, write, b"", "nack")
            return NACK, b""
        if not self._win_arbitration(address, write):
            return ARBITRATION_LOST, b""
        if address == ALERT_RESPONSE_ADDRESS:
            return self._answer_alert(command, read_length)
        target = self.targets.get(address)
        if target is None or not target.answers_address():
            self._log(address, write, b"", "nack")
            return NACK, b""
        try:
            if command == BLOCK_READ:
                data = self._block_read(target, write, with_pec=bool(read_length))
            else:
                data = target.transfer(write, read_length)
        except DataNack as refused:
            self._log(address, refused.sent, b"", "data nack")
            return NACK, b""
        except BlockTooLong:
            self._log(address, write, b"", "block does not fit the response")
            return Status.SIZE_NOT_SUPPORTED, b""
        self._log(address, write, data, "ok")
        return Status.SUCCESS, RESPONSE.pack(command, len(data), 0) + data

    def _block_read(self, target: Target, write: bytes, *, with_pec: bool) -> bytes:
        """Write the write field, read the count byte, then that many bytes (and the PEC byte)."""
        target.write_phase(write)
        count = target.read_phase(1)
        total = 1 + count[0] + int(with_pec)
        if total > self.max_response_payload - RESPONSE.size:
            raise BlockTooLong
        block = count + target.read_phase(count[0])
        return block + bytes([target.block_pec(write, block)]) if with_pec else block

    def _bus_problem(self) -> tuple[int, str] | None:
        """The status of a transfer that cannot start or finish because of a line, else None."""
        sda_overridden = self._overridden_low(CONTROL_SDA_OVERRIDE_ENABLE, CONTROL_SDA_STATE)
        scl_overridden = self._overridden_low(CONTROL_SCL_OVERRIDE_ENABLE, CONTROL_SCL_STATE)
        if self.faults.bus_busy:
            return BUS_BUSY, "bus busy: another controller"
        if sda_overridden or scl_overridden:
            return BUS_BUSY, "bus busy: a line is overridden low"
        if self.faults.scl_held_low:
            return self._timeout("SCL", STATUS_SCL_LOW_TIMEOUT, self.scl_timeout_ms)
        if self.faults.sda_stuck:
            problem = self._timeout("SDA", STATUS_SDA_LOW_TIMEOUT, self.sda_timeout_ms)
            if (
                problem[0] == BUS_TIMEOUT
                and self.settings.auto_bus_recovery
                and self._control(CONTROL_AUTO_BUS_RECOVERY_ENABLE)
            ):
                self._recover("automatic, after the SDA timeout")
            return problem
        return None

    def _timeout(self, line: str, sticky_bit: int, limit_ms: int) -> tuple[int, str]:
        """A held line.  With a timeout set it is the channel status 0x40, else generic 0x02."""
        self.sticky |= sticky_bit
        if self.settings.bus_timeouts and limit_ms:
            return BUS_TIMEOUT, f"timeout: {line} low for more than {limit_ms} ms"
        return Status.TIMEOUT, f"timeout: {line} low, no limit set"

    def _win_arbitration(self, address: int, write: bytes) -> bool:
        """Lose arbitration while a fault says so; retry ARBITRATION_RETRIES times."""
        for _ in range(self.retries + 1):
            if not self._take("lost_arbitrations"):
                return True
            self._log(address, write, b"", "arbitration lost")
        return False

    @staticmethod
    def _command_fits(command: int, write: bytes, read_length: int) -> bool:
        if command == READ:
            return not write  # Read Length 0 is the address-only read
        if command == WRITE:
            return read_length == 0  # no write data is the address-only write
        if command == BLOCK_READ:
            return bool(write) and read_length in (0, 1)  # 1: the PEC byte follows the block
        return command == WRITE_READ and bool(write) and read_length > 0
