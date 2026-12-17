# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What every channel has: the header registers and the enable / apply / reset state machine.

``GpioChannel``, ``I2cControllerChannel`` and ``SerialChannel`` add their configuration
layout and their requests.  The register offsets are in ``registers.py``.

    disabled --enable--> enabled (not ready until the configuration is valid)
    write CONFIGURATION_DATA, then APPLY: valid -> ready;  invalid -> config error
    ready = enabled and valid.  Only a ready channel answers requests.

CONFIGURATION_DATA is buffered (Errata 1 issue 8): writes go to ``pending``, APPLY validates it
and copies it to ``applied``, and a read shows ``applied``.  Channel reset reloads the saved
(manufacturing) configuration, or the defaults when nothing was saved (issue 8).  What is saved
and when is the Device's business; the channel asks it through ``Host``.

Runtime configuration (Errata 1 issue 8): ``runtime_capable`` says whether the channel takes it at
all, ``runtime_disabled`` is the state of CHANNEL_CONTROL[RUNTIME_CONFIG_DISABLE], and
CHANNEL_STATUS[RUNTIME_CONFIG_SUPPORTED] is capable and not disabled.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import NamedTuple, Protocol

from . import registers as reg
from . import trace
from .messages import Message


class Rejection(NamedTuple):
    reason: str
    sticky_bits: int = 0  # CHANNEL_SPECIFIC_STATUS bits the rejection latches


@dataclass(frozen=True)
class SavedConfig:
    """What the Device keeps in its non-volatile (manufacturing) storage for one channel."""

    config: bytes
    enabled: bool
    locked: bool  # committed with the global commit, not only saved on apply
    runtime_disabled: bool = False  # RUNTIME_CONFIG_DISABLE, saved with the configuration


class Host(Protocol):
    """What a channel needs from the Device around it."""

    def config_writable(self, channel: Channel) -> bool:
        """False when the channel is locked and has no runtime configuration: writes and applies
        of its configuration are then no-ops."""

    def may_lock(self, channel: Channel) -> bool:
        """True when the channel can still be selected for the manufacturing commit."""

    def may_disable_runtime_config(self, channel: Channel) -> bool:
        """True when a write of RUNTIME_CONFIG_DISABLE changes anything."""

    def saved(self, channel: Channel) -> SavedConfig | None: ...

    def apply_finished(self, channel: Channel, applied: bool) -> None: ...

    def drop_pending_requests(self, number: int) -> None: ...


class _NoHost:
    """A channel that is not in a Device: no lock, nothing saved."""

    def config_writable(self, channel: Channel) -> bool:
        return True

    def may_lock(self, channel: Channel) -> bool:
        return False

    def may_disable_runtime_config(self, channel: Channel) -> bool:
        return False

    def saved(self, channel: Channel) -> SavedConfig | None:
        return None

    def apply_finished(self, channel: Channel, applied: bool) -> None:
        pass

    def drop_pending_requests(self, number: int) -> None:
        pass


# why a write to the slot is ignored, for the trace
IGNORED_LOCKED = "locked, and runtime configuration is not available"
IGNORED_READ_ONLY_FIELD = "read-only field of the configuration"
IGNORED_READ_ONLY = "read-only or reserved"


class Channel:
    type_code: int
    role = 0  # DEVICE_ROLE: 0 producer, 1 consumer, 2 symmetric; the Device sets it
    max_request_payload = 256  # MAX_REQUEST_PAYLOAD_SIZE: the payload, without the 4-byte header
    max_response_payload = 256
    runtime_capable = True  # the channel takes runtime configuration (the Device sets it)
    apply_delay_ms = 0
    sends_notifications = False  # True: its requests of its own are GPIO-style notifications,
    # which go out on Interrupt IN when the Device has it (see ``is_notification``)
    header = reg.ERRATA1_HEADER

    # CHANNEL_SPECIFIC_CONTROL: the bits that read back what was written, the bit that clears
    # the sticky status, and the value after a reset.  Any other bit is reserved: it reads 0.
    CONTROL_VALUE_BITS = 0
    CLEAR_STATUS_BIT = 0
    CONTROL_RESET_VALUE = 0
    STATUS_NAMES: dict[int, str] = {}  # channel-specific status codes, for the trace

    def __init__(
        self, number: int, name: str, default_config: bytes, uses_gpio: tuple[int, ...] = ()
    ) -> None:
        self.number = number
        self.default_name = name.encode()[: reg.CHANNEL_NAME_SIZE - 1]
        self.default_config = default_config
        self.uses_gpio = uses_gpio  # GPIO pads this channel takes while it is ready
        self._control_before_preload: tuple[int, int] | None = None  # see preload_*
        # Set by the Device: sends a request of our own (an interrupt notification) to the host.
        self.post: Callable[[Message], None] = lambda message: None
        self.host: Host = _NoHost()  # the Device replaces this
        self.reset()

    # ---- what a channel type fills in
    def validate(self, config: bytes) -> Rejection | None:
        """Why ``config`` cannot be applied, or ``None`` if it can."""
        return None

    def config_byte_writable(self, index: int) -> bool:
        return True

    def on_applied(self) -> None:
        """Rebuild the running state from ``self.applied``."""

    def handle(self, payload: bytes) -> tuple[int, bytes]:
        """Answer one request payload with (status, response payload)."""
        raise NotImplementedError

    def needs_answer(self, payload: bytes) -> bool:
        """True when the host has to answer this request of ours (a datagram needs no answer)."""
        return True

    def is_notification(self, payload: bytes) -> bool:
        """True for a request of ours that goes out on Interrupt IN when the Device has one."""
        return False

    def request_sent(self, payload: bytes) -> None:
        """A request of ours is on its way to the host, or queued behind one that is."""

    def request_answered(self) -> None:
        """The host answered the oldest request of ours that was waiting."""

    def requests_dropped(self) -> None:
        """Every request of ours that waited for an answer was abandoned."""

    def describe_request(self, payload: bytes) -> str:
        """One line for the trace: what this request asks for."""
        return trace.hex_bytes(payload)

    def describe_response(self, payload: bytes) -> str:
        """One line for the trace: what a successful response carries."""
        return trace.hex_bytes(payload)

    @property
    def label(self) -> str:
        return f"ch{self.number} {self.default_name.decode()}"

    # ---- a lab preload of CHANNEL_SPECIFIC_CONTROL
    def preload_specific_control(self, value: int) -> None:
        """Make CHANNEL_SPECIFIC_CONTROL hold ``value``, also after a reset, every bit writable.

        The values the channel type defines are kept the first time, so that
        :meth:`restore_specific_control` can give them back.
        """
        if self._control_before_preload is None:
            self._control_before_preload = (self.CONTROL_VALUE_BITS, self.CONTROL_RESET_VALUE)
        self.CONTROL_VALUE_BITS |= value  # instance attributes: this channel only
        self.CONTROL_RESET_VALUE = value
        self.specific_control = value

    def restore_specific_control(self) -> bool:
        """Undo :meth:`preload_specific_control`: the channel type's own writable bits and reset
        value, and the byte back at that reset value.  False when nothing was preloaded."""
        if self._control_before_preload is None:
            return False
        self.CONTROL_VALUE_BITS, self.CONTROL_RESET_VALUE = self._control_before_preload
        self._control_before_preload = None
        self.specific_control = self.CONTROL_RESET_VALUE
        return True

    # ---- state
    def reset(self) -> None:
        """Back to the boot state: the saved configuration if there is one, else the defaults."""
        saved = self.host.saved(self)
        self.name = bytearray(self.default_name.ljust(reg.CHANNEL_NAME_SIZE, b"\0"))
        self.enabled = saved.enabled if saved else False
        self.locked = saved.locked if saved else False  # CHANNEL_STATUS CONFIGURATION_LOCKED
        self.lock_request = False  # selected for the next global commit
        self.runtime_disabled = saved.runtime_disabled if saved else False
        self.valid = True
        self.error = False
        self.reset_done = False
        self.sticky = 0
        self.specific_control = self.CONTROL_RESET_VALUE
        self._forget_written_control()
        self._load_config(saved)

    def _forget_written_control(self) -> None:
        """CHANNEL_ENABLE and RUNTIME_CONFIG_DISABLE clear after an apply and after a reset."""
        self.enable_written = False  # what a read of CHANNEL_CONTROL[CHANNEL_ENABLE] returns
        self.runtime_disable_written = False

    def _load_config(self, saved: SavedConfig | None) -> None:
        self._delayed_apply: tuple[float, bytes] | None = None  # either reset cancels validation
        self.applied = saved.config if saved else self.default_config
        self.pending = bytearray(self.applied)  # what the host edits; shown only once applied
        self.on_applied()

    @property
    def ready(self) -> bool:
        return self.enabled and self.valid

    @property
    def runtime_supported(self) -> bool:
        """CHANNEL_STATUS[RUNTIME_CONFIG_SUPPORTED]: capable, and not disabled."""
        return self.runtime_capable and not self.runtime_disabled

    @property
    def health(self) -> int:
        if not self.valid:
            return reg.HEALTH_CONFIG_ERROR
        if self.error:
            return reg.HEALTH_ERROR
        return reg.HEALTH_OK if self.enabled else reg.HEALTH_DISABLED

    def live_status(self) -> int:
        """CHANNEL_SPECIFIC_STATUS bits that follow the state instead of latching."""
        return 0

    # ---- registers
    def render(self) -> bytes:
        """The slot: header followed by CONFIGURATION_DATA (the applied one, issue 8)."""
        h = self.header
        status = (
            self.health
            | (reg.STATUS_RESET_DONE if self.reset_done else 0)
            | (reg.STATUS_CONFIG_VALID if self.valid else 0)
            | (reg.STATUS_CONFIG_LOCKED if self.locked else 0)
            | (reg.STATUS_ERROR if self.error else 0)
            | (reg.STATUS_RUNTIME_CONFIG_SUPPORTED if self.runtime_supported else 0)
            | (reg.STATUS_ENABLED if self.enabled else 0)
        )
        control = self._control_as_read()
        slot = bytearray(h.configuration_data)
        slot[reg.CHANNEL_TYPE] = self.type_code
        slot[reg.CHANNEL_NUMBER] = self.number
        slot[reg.CHANNEL_NAME : reg.CHANNEL_NAME + reg.CHANNEL_NAME_SIZE] = self.name
        slot[reg.DEVICE_ROLE] = self.role
        slot[h.status : h.status + h.status_size] = status.to_bytes(h.status_size, "little")
        slot[h.control : h.control + h.control_size] = control.to_bytes(h.control_size, "little")
        slot[h.specific_status] = (self.sticky | self.live_status()) & 0xFF
        slot[h.specific_control] = self.specific_control
        struct.pack_into("<H", slot, h.max_request_payload_size, self.max_request_payload)
        struct.pack_into("<H", slot, h.max_response_payload_size, self.max_response_payload)
        struct.pack_into("<I", slot, h.config_size, len(self.applied))
        return bytes(slot) + bytes(self.applied)

    def _control_as_read(self) -> int:
        """CHANNEL_ENABLE and RUNTIME_CONFIG_DISABLE read back as written until apply or reset.
        CHANNEL_STATUS reports whether the channel is enabled (Errata 1 issue 8)."""
        return (
            (reg.CONTROL_ENABLE if self.enable_written else 0)
            | (reg.CONTROL_RUNTIME_CONFIG_DISABLE if self.runtime_disable_written else 0)
            | (reg.CONTROL_LOCK_REQUEST if self.lock_request else 0)
        )

    def status_was_read(self) -> None:
        """CHANNEL_RESET_DONE clears when CHANNEL_STATUS is read, and only then: an apply leaves
        it set (Errata 1 issue 8)."""
        self.reset_done = False

    def write_byte(self, offset: int, value: int) -> str | None:
        """A write to one byte of the slot.  Returns why the byte was ignored, or ``None``."""
        h = self.header
        name_end = reg.CHANNEL_NAME + reg.CHANNEL_NAME_SIZE
        if reg.CHANNEL_NAME <= offset < name_end:
            if not self.host.config_writable(self):
                return IGNORED_LOCKED
            self.name[offset - reg.CHANNEL_NAME] = value
            return None
        if offset == h.control:  # the bits that mean something are all in the first byte
            self._write_control(value)
            return None
        if offset == h.specific_control:
            if value & self.CLEAR_STATUS_BIT:
                self.sticky = 0
            self.specific_control = value & self.CONTROL_VALUE_BITS
            return None
        if h.configuration_data <= offset < h.configuration_data + len(self.pending):
            index = offset - h.configuration_data
            if not self.host.config_writable(self):
                return IGNORED_LOCKED
            if not self.config_byte_writable(index):
                return IGNORED_READ_ONLY_FIELD
            self.pending[index] = value
            return None
        return IGNORED_READ_ONLY

    def _write_control(self, value: int) -> None:
        self._write_reset_and_apply_bits(value)
        if value & reg.CONTROL_LOCK_REQUEST:
            if self.host.may_lock(self):
                self.lock_request = True
                trace.say("%s: selected for the next commit", self.label)
            else:
                trace.say("%s: LOCK_REQUEST ignored: %s", self.label, trace.CANNOT_LOCK)
        if value & reg.CONTROL_CLEAR_ERROR:
            if self.valid:
                self.error = False
                trace.say("%s: error cleared", self.label)
            else:
                trace.say(
                    "%s: CLEAR_ERROR ignored: the applied configuration is invalid", self.label
                )

    def _write_reset_and_apply_bits(self, value: int) -> None:
        """Errata 1 issue 8: CHANNEL_ENABLE and RUNTIME_CONFIG_DISABLE are what the next apply uses.

        Both take the value of the latest write and read it back until an apply or a reset clears
        them.  An apply without CHANNEL_ENABLE disables the channel.  Enabling, disabling and
        reconfiguring all go through the apply, so they need runtime configuration on a locked
        channel or a Device without manufacturing mode, as the apply does.
        """
        self.enable_written = bool(value & reg.CONTROL_ENABLE)
        self.runtime_disable_written = bool(value & reg.CONTROL_RUNTIME_CONFIG_DISABLE)
        if value & reg.CONTROL_RESET:
            self._reset_runtime()
            self._forget_written_control()
        if value & reg.CONTROL_APPLY:
            if self.host.config_writable(self):
                self._apply_with_written_control()
            else:
                trace.say("%s: APPLY ignored: %s", self.label, IGNORED_LOCKED)

    def _apply_with_written_control(self) -> None:
        if self.enable_written != self.enabled:
            trace.say("%s: %s", self.label, "enabled" if self.enable_written else "disabled")
        self.enabled = self.enable_written
        self._set_runtime_disabled(self.runtime_disable_written)
        self._forget_written_control()
        config = bytes(self.pending)
        self._delayed_apply = None
        # Reusing a known-good configuration (e.g. enabling a channel) needs no validation.
        if self.apply_delay_ms and (config != self.applied or not self.valid):
            self._delayed_apply = monotonic() + self.apply_delay_ms / 1000, config
            trace.say("%s: validating configuration for %d ms", self.label, self.apply_delay_ms)
        else:
            self._apply(config)

    def finish_apply_if_due(self) -> None:
        """Complete validation before the next request, even if the host never polls status."""
        if self._delayed_apply is None:
            return
        deadline, config = self._delayed_apply
        if monotonic() >= deadline:
            self._delayed_apply = None
            self._apply(config)

    def _set_runtime_disabled(self, disable: bool) -> None:
        """The apply sets RUNTIME_CONFIG_DISABLE; a locked channel or a Device without
        manufacturing mode ignores it."""
        if not self.host.may_disable_runtime_config(self):
            if disable:
                trace.say("%s: RUNTIME_CONFIG_DISABLE ignored: %s", self.label, trace.CANNOT_LOCK)
            return
        if disable != self.runtime_disabled:
            trace.say(
                "%s: runtime configuration is now %s", self.label,
                "disabled" if disable else "available",
            )  # fmt: skip
        self.runtime_disabled = disable

    def _reset_runtime(self) -> None:
        """Channel reset (Errata 1 issue 8): drop the traffic and reapply the saved config."""
        saved = self.host.saved(self)
        trace.say(
            "%s: channel reset now: dropping queued traffic, reloading the %s configuration",
            self.label, "saved" if saved else "default",
        )  # fmt: skip
        self.host.drop_pending_requests(self.number)
        self.sticky = 0
        self.specific_control = self.CONTROL_RESET_VALUE
        self._load_config(saved)
        self.valid = True  # the saved or the default configuration is always valid
        self.error = False
        self.reset_done = True

    def _apply(self, config: bytes) -> None:
        trace.say("%s: applying the buffered configuration now (%d bytes)", self.label, len(config))
        rejection = self.validate(config)
        if rejection is None:
            self.applied = config
            self.valid = True
            self.on_applied()
            trace.say("%s: accepted, the configuration is in effect", self.label)
        else:
            self.valid = False
            self.error = True
            self.sticky |= rejection.sticky_bits
            trace.say("%s: REJECTED (%s): CONFIG_VALID=0, ERROR=1", self.label, rejection.reason)
        self.host.apply_finished(self, applied=rejection is None)
