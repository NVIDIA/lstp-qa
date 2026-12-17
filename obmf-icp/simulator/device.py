# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The simulated USB hub as OBMF-ICP sees it: Channel 0 plus the data channels.

``Device.handle`` takes one request message and returns the response.  Requests the Device
makes itself (interrupt notifications) go out through ``send_to_host``.  The register map is
documented in ``registers.py``.

Manufacturing mode (Errata 1 issue 7) in short:

    * Channel writes and applies are volatile.  They are saved only if MANUF_PERSIST_ON_APPLY
      was written before the apply, or when the global commit (MANUF_CONFIG_LOCK_COMMIT) saves
      and locks the applied configuration of Channel 0 and of every channel that was selected
      with its own MANUF_CONFIG_LOCK_REQUEST (Channel 0: CONFIG_CONTROL bit 3).
    * The Device is locked (MANUF_CONFIG_LOCKED) once Channel 0 and every channel are locked.
    * A locked item (Channel 0 or a channel) takes configuration writes and applies only while
      its RUNTIME_CONFIG_SUPPORTED reads 1; they then last until a reset.  An item that is not
      locked always takes them: that is manufacturing.
    * Saved configuration is loaded again by a channel reset and by ``Device.reset()``.
"""

from __future__ import annotations

import struct
from collections import Counter, deque
from dataclasses import dataclass
from collections.abc import Callable, Collection
from typing import TypeVar

from utils.device_config import MmioSettings, UartSettings
from utils.device_i2c import I2cSettings

from . import registers as reg
from . import trace
from .channel import IGNORED_LOCKED, IGNORED_READ_ONLY, Channel, SavedConfig
from .config import ChannelSettings, HubSettings
from .gpio import GpioChannel
from .i2c import I2cControllerChannel
from .mmio import MmioChannel
from .messages import HEADER, Message, Status, response
from .uart import SerialChannel

ChannelT = TypeVar("ChannelT", bound=Channel)


@dataclass(frozen=True)
class SavedChannel0:
    """What the Device keeps in non-volatile storage for Channel 0."""

    name: bytes
    runtime_disabled: bool  # CONFIG_CONTROL[RUNTIME_CONFIG_DISABLE], saved with the name
    locked: bool  # committed with the global commit, not only saved on apply


def build_channel(settings: ChannelSettings) -> Channel:
    channel = _new_channel(settings)
    channel.role = settings.role
    return channel


def _new_channel(settings: ChannelSettings) -> Channel:
    if settings.type == "gpio":
        return GpioChannel(
            settings.number, settings.name, settings.pins, settings.outputs, settings.index_limit,
            settings.datagram_notify, dict(settings.wiring.loopback) if settings.wiring else {},
            settings.no_interrupts, settings.pin_names,
        )  # fmt: skip
    if settings.type == "i2c_controller":
        return I2cControllerChannel(
            settings.number, settings.name, settings.uses_gpio, settings.i2c or I2cSettings()
        )
    if settings.type == "serial":
        return SerialChannel(
            settings.number, settings.name, settings.uses_gpio, settings.uart or UartSettings()
        )
    if settings.type == "mmio":
        return MmioChannel(settings.number, settings.name, settings.mmio or MmioSettings())
    raise ValueError(f"channel {settings.name}: unknown type {settings.type!r}")


def _drives(gpio: GpioChannel, pin: int) -> Callable[[int], None]:
    """A function that sets the level of one input pad of the GPIO channel."""
    return lambda level: gpio.drive_pins([(pin, level)])


class Device:
    def __init__(self, settings: HubSettings) -> None:
        self.settings = settings
        self.channels = {c.number: c for c in map(build_channel, settings.channels)}
        for channel in self.channels.values():
            channel.runtime_capable = settings.runtime_config_supported
            channel.apply_delay_ms = settings.apply_delay_ms
        self.max_payload = settings.usb.max_transfer_size - HEADER.size
        self.default_name = settings.name.encode()[: reg.DEVICE_NAME_SIZE - 1]
        self.manufacturing_mode = settings.manufacturing_mode
        self.obmf_version = 0x0100  # OBMF_VER; a fault can change it

        # Non-volatile storage: what the manufacturing flow saved.  ``reset`` keeps it.
        self._saved: dict[int, SavedConfig] = {}
        self._saved_channel0: SavedChannel0 | None = None

        # Pads the I2C controller and the UART can take away from the GPIO channel.
        gpio = self.channel_of_type(GpioChannel)
        gpio.interrupt_message_limit = settings.usb.interrupt_in
        gpio.shared_with = [c for c in self.channels.values() if c.uses_gpio]
        for channel in self.channels.values():
            if isinstance(channel, I2cControllerChannel) and channel.settings.alert_pin is not None:
                pin = channel.settings.alert_pin
                gpio.external[pin] = 1  # SMBALERT# idles high, pulled up
                channel.alert_line = _drives(gpio, pin)

        # Requests of our own go to the host one at a time per channel: the next one waits
        # until the host has answered the one before (MSG-029).
        self.send_to_host: Callable[[Message], bool] = lambda message: False
        self._unanswered: set[int] = set()
        self._queued: dict[int, deque[Message]] = {}
        for channel in self.channels.values():
            channel.post = self.post
            channel.host = self
        self.reset()

    def channel_of_type(self, channel_class: type[ChannelT]) -> ChannelT:
        return next(c for c in self.channels.values() if isinstance(c, channel_class))

    def reset(self) -> None:
        """Device reset: Channel 0 and every channel return to the saved or the default state."""
        self._finish_due_applies()  # a completed persist-on-apply survives even without a poll
        self._unanswered.clear()
        self._queued.clear()
        self.persist_next_apply = False  # CONFIG_CONTROL MANUF_PERSIST_ON_APPLY
        self.runtime_applied = False  # Errata 1: CONFIG_STATUS RUNTIME_CONFIG_APPLIED
        saved = self._saved_channel0
        self.channel0_locked = bool(saved and saved.locked)  # CONFIG_STATUS CONFIGURATION_LOCKED
        self.channel0_lock_request = False  # Channel 0 is selected for the next global commit
        self.channel0_runtime_disabled = bool(saved and saved.runtime_disabled)
        self.channel0_disable_written = False  # CONFIG_CONTROL[RUNTIME_CONFIG_DISABLE] as written
        self.name = self.default_name if saved is None else saved.name
        self.pending_name = bytearray(self.name.ljust(reg.DEVICE_NAME_SIZE, b"\0"))
        for channel in self.channels.values():
            channel.reset()
        self.vendor_region = bytearray(self.settings.vendor_region_size)
        self._trace_reset()

    def _trace_reset(self) -> None:
        trace.event(
            "Device reset: name %r, runtime config %s, %s",
            self.name.decode(errors="replace"),
            "available" if self._channel0_runtime_supported() else "not available",
            "committed (locked)" if self.locked else "not committed",
        )  # fmt: skip
        for channel in self.channels.values():
            trace.say(
                "%s: %s, %s configuration%s", channel.label,
                "enabled" if channel.enabled else "disabled",
                "saved" if self.saved(channel) else "default",
                ", locked" if channel.locked else "",
            )  # fmt: skip

    # ---- manufacturing mode (Errata 1 issue 7)
    @property
    def locked(self) -> bool:
        """MANUF_CONFIG_LOCKED: Channel 0 and every channel are locked."""
        return (
            self.manufacturing_mode
            and self.channel0_locked
            and all(channel.locked for channel in self.channels.values())
        )

    def _channel0_runtime_supported(self) -> bool:
        """CONFIG_STATUS[RUNTIME_CONFIG_SUPPORTED]: always 1 without manufacturing mode, else
        capable and not disabled with CONFIG_CONTROL[RUNTIME_CONFIG_DISABLE]."""
        if not self.manufacturing_mode:
            return True
        return self.settings.runtime_config_supported and not self.channel0_runtime_disabled

    def _item_writable(self, *, locked: bool, runtime_supported: bool) -> bool:
        """Does a configuration write or apply of an item (Channel 0 or a channel) take effect?

        An item that is not locked is in manufacturing and takes it.  A locked one needs runtime
        configuration, and so does one of a Device that has no manufacturing mode.
        """
        return runtime_supported or (self.manufacturing_mode and not locked)

    def config_writable(self, channel: Channel) -> bool:
        return self._item_writable(
            locked=channel.locked, runtime_supported=channel.runtime_supported
        )

    def channel0_writable(self) -> bool:
        return self._item_writable(
            locked=self.channel0_locked, runtime_supported=self._channel0_runtime_supported()
        )

    def may_lock(self, channel: Channel) -> bool:
        return self.manufacturing_mode and not channel.locked

    def may_disable_runtime_config(self, channel: Channel) -> bool:
        return self.manufacturing_mode and not channel.locked

    def saved(self, channel: Channel) -> SavedConfig | None:
        return self._saved.get(channel.number)

    def apply_finished(self, channel: Channel, applied: bool) -> None:
        saveable = self.manufacturing_mode and not channel.locked
        if applied and self.persist_next_apply and saveable:
            self._saved[channel.number] = SavedConfig(
                channel.applied, channel.enabled, False, channel.runtime_disabled
            )
            trace.say("%s: saved to non-volatile storage (persist on apply)", channel.label)
        elif self.persist_next_apply:
            trace.say("persist on apply is used up; %s was not saved", channel.label)
        self.persist_next_apply = False
        if applied and not saveable:  # an apply that overrides a locked item, or a Device
            self.runtime_applied = True  # without manufacturing mode: RUNTIME_CONFIG_APPLIED

    def drop_pending_requests(self, number: int) -> None:
        queued = self._queued.pop(number, ())
        if number in self._unanswered or queued:
            trace.say(
                "ch%d: forgetting %d request(s) of the Device that wait for an answer",
                number, len(queued) + (number in self._unanswered),
            )  # fmt: skip
        self._unanswered.discard(number)
        self.channels[number].requests_dropped()

    def forget_pending_requests(self, channels: Collection[int] | None = None) -> None:
        """The Host flushed an IN endpoint (class spec §8.2) or the USB queues were dropped: the
        requests of the Device that waited for an answer are abandoned, so those channels wait
        for none any more.  ``channels`` limits this to the channels whose requests used the
        flushed endpoint; without it every channel is released."""
        for number in [*self._unanswered, *self._queued]:
            if channels is None or number in channels:
                self.drop_pending_requests(number)

    def _save_channel0(self, *, locked: bool) -> None:
        self._saved_channel0 = SavedChannel0(self.name, self.channel0_runtime_disabled, locked)
        self.channel0_locked = locked

    def _commit(self) -> None:
        """Global commit: save and lock Channel 0 and the channels that were selected."""
        committed = []
        if self.channel0_lock_request and not self.channel0_locked:
            self._save_channel0(locked=True)
            committed.append("Channel 0")
        self.channel0_lock_request = False
        for channel in self.channels.values():
            if channel.lock_request and not channel.locked:
                self._saved[channel.number] = SavedConfig(
                    channel.applied, channel.enabled, True, channel.runtime_disabled
                )
                channel.locked = True
                committed.append(channel.label)
            channel.lock_request = False
        trace.say(
            "commit now: saved %s; the Device is %s",
            ", ".join(committed) or "nothing",
            "now committed (locked): this cannot be undone" if self.locked
            else "not committed yet (an item still has no locked configuration)",
        )  # fmt: skip

    def _config_status(self) -> int:
        status = reg.CONFIGURATION_VALID  # the sim has no Channel 0 configuration it refuses
        if self._channel0_runtime_supported():
            status |= reg.RUNTIME_CONFIG_SUPPORTED
        if self.manufacturing_mode:
            status |= reg.MANUF_CONFIG_LOCK_SUPPORTED
        if self.locked:
            status |= reg.MANUF_CONFIG_LOCKED
        if self._saved or self._saved_channel0:  # a locked item, or one saved on apply
            status |= reg.MANUF_CONFIG_VALID
        if self.runtime_applied:
            status |= reg.RUNTIME_CONFIG_APPLIED
        if self.channel0_locked:
            status |= reg.CONFIGURATION_LOCKED
        return status

    def _config_control(self) -> int:
        """CONFIG_CONTROL as read (Errata 1): COMMIT and APPLY read 0; the other bits show what is
        armed for the next apply or commit, and RUNTIME_CONFIG_DISABLE what was written, until
        the apply or a reset clears it."""
        control = reg.MANUF_PERSIST_ON_APPLY if self.persist_next_apply else 0
        control |= reg.RUNTIME_CONFIG_DISABLE if self.channel0_disable_written else 0
        return control | (reg.MANUF_CONFIG_LOCK_REQUEST if self.channel0_lock_request else 0)

    def _write_config_control(self, value: int) -> None:
        """Handle the bits of one write, in the order of the flow: disable, persist, apply,
        select, commit.  RUNTIME_CONFIG_DISABLE only takes effect with the apply (Errata 1)."""
        self.channel0_disable_written = bool(value & reg.RUNTIME_CONFIG_DISABLE)
        if value & reg.MANUF_PERSIST_ON_APPLY:
            if self.manufacturing_mode and not self.locked:
                self.persist_next_apply = True
                trace.say("persist on apply: the next apply is saved as well")
            else:
                trace.say("PERSIST_ON_APPLY ignored: %s", trace.CANNOT_LOCK)
        if value & reg.APPLY_CONFIGURATION:
            if self.channel0_writable():
                self._set_channel0_runtime_disabled(self.channel0_disable_written)
                self.channel0_disable_written = False
                self._apply_channel0()
            else:
                trace.say("APPLY_CONFIGURATION ignored: %s", IGNORED_LOCKED)
        if value & reg.MANUF_CONFIG_LOCK_REQUEST:
            if self.manufacturing_mode and not self.channel0_locked:
                self.channel0_lock_request = True
                trace.say("Channel 0: selected for the next commit")
            else:
                trace.say("Channel 0 LOCK_REQUEST ignored: %s", trace.CANNOT_LOCK)
        if value & reg.MANUF_CONFIG_LOCK_COMMIT:
            if self.manufacturing_mode and not self.locked:
                trace.say("commit requested")
                self._commit()
            else:
                trace.say("commit request ignored: %s", trace.CANNOT_LOCK)

    def _set_channel0_runtime_disabled(self, disable: bool) -> None:
        """The apply sets RUNTIME_CONFIG_DISABLE of Channel 0; a locked Channel 0 or a Device
        without manufacturing mode ignores it."""
        if not (self.manufacturing_mode and not self.channel0_locked):
            if disable:
                trace.say(
                    "RUNTIME_CONFIG_DISABLE ignored: Channel 0 is locked, or the Device has no "
                    "manufacturing mode"
                )
            return
        if disable != self.channel0_runtime_disabled:
            trace.say(
                "Channel 0 runtime configuration is now %s", "disabled" if disable else "available"
            )
        self.channel0_runtime_disabled = disable

    def _apply_channel0(self) -> None:
        """Apply the buffered OBMF_DEVICE_NAME.  A name of 32 bytes without a NUL loses its last."""
        name = bytes(self.pending_name[: reg.DEVICE_NAME_SIZE - 1])
        self.name = name.split(b"\0")[0]
        self.pending_name = bytearray(self.name.ljust(reg.DEVICE_NAME_SIZE, b"\0"))
        trace.say(
            "Channel 0: applying now, the device name is %r", self.name.decode(errors="replace")
        )
        saveable = self.manufacturing_mode and not self.channel0_locked
        if self.persist_next_apply and saveable:
            self._save_channel0(locked=False)
            trace.say("Channel 0: name and runtime-config state saved to non-volatile storage")
        self.persist_next_apply = False
        self.runtime_applied = True  # an apply to Channel 0 always sets RUNTIME_CONFIG_APPLIED

    # ---- requests of our own
    def post(self, request: Message) -> None:
        """A request of the Device's own: sent now, or queued behind the one the host owes."""
        channel = self.channels[request.channel]
        if channel.needs_answer(request.payload) and request.channel in self._unanswered:
            channel.request_sent(request.payload)
            self._queued.setdefault(request.channel, deque()).append(request)
            trace.say(
                "ch%d: the host has not answered the last request yet, queued", request.channel
            )
        elif self._send(request):
            channel.request_sent(request.payload)

    def _send(self, request: Message) -> bool:
        """Put a request on its way to the host.  False when the function is not configured."""
        channel = self.channels[request.channel]
        if not self.send_to_host(request):
            trace.say("ch%d: request dropped, the USB function is not configured", request.channel)
            return False
        if channel.needs_answer(request.payload):
            self._unanswered.add(request.channel)
        if trace.tracing():
            text = channel.describe_request(request.payload)
            trace.traffic.write(" << ch%d Device request: %s", request.channel, text)
        return True

    def _host_answered(self, channel: int) -> None:
        if channel in self.channels and channel in self._unanswered:
            self.channels[channel].request_answered()
        self._unanswered.discard(channel)
        if self._queued.get(channel):
            trace.say("ch%d: the host answered, sending the queued request", channel)
            self._send(self._queued[channel].popleft())

    def _finish_due_applies(self) -> None:
        if self.settings.apply_delay_ms:
            for channel in self.channels.values():
                channel.finish_apply_if_due()

    # ---- messages from the host
    def handle(self, request: Message) -> Message | None:
        """Answer one message from the host (``None`` for the host's answers to our requests)."""
        self._finish_due_applies()
        if not trace.tracing():
            return self._answer(request)
        channel = self.channels.get(request.channel)
        reading = trace.log_request(request, self._register_map(), channel)
        reply = self._answer(request)
        trace.log_response(reply, reading, channel)
        return reply

    def _register_map(self) -> trace.RegisterMap:
        names = [channel.default_name.decode() for channel in self.channels.values()]
        return trace.RegisterMap(names, self._vendor_start())

    def _answer(self, request: Message) -> Message | None:
        if request.is_response:
            self._host_answered(request.channel)
            return None
        channel = self.channels.get(request.channel)
        if request.channel != 0 and channel is None:
            trace.say("there is no channel %d", request.channel)
            return response(request.channel, Status.UNKNOWN_CHANNEL)
        if channel is not None and not channel.ready:
            trace.say(
                "%s is not ready: %s", channel.label,
                "disabled" if not channel.enabled else "its configuration is invalid",
            )  # fmt: skip
            return response(request.channel, Status.NOT_READY)
        max_payload = self.max_payload if channel is None else channel.max_request_payload
        if not request.payload or len(request.payload) > max_payload:
            trace.say("payload of %d byte(s): the limit is %d", len(request.payload), max_payload)
            return response(request.channel, Status.SIZE_NOT_SUPPORTED)
        if request.status != 0:  # the Status field of a request is reserved
            trace.say("the Status field of a request is reserved and must be 0")
            return response(request.channel, Status.INVALID)
        if channel is None:
            status, payload = self._mmio(request.payload)
        else:
            status, payload = channel.handle(request.payload)
        return response(request.channel, status, payload)

    # ---- Channel 0: the MMIO space
    def _mmio(self, payload: bytes) -> tuple[int, bytes]:
        """Channel 0 uses MMIO Short transactions (§5.15).

        A failed transaction repeats the Table 5 header without Data (Tables 9 and 11,
        OQ-19). An unsupported transaction or a missing address or Read Length is
        rejected before that transaction can be decoded.
        """
        if len(payload) < 2:  # not even the MMIO header
            return Status.SIZE_NOT_SUPPORTED, b""
        if payload[1] != 0 or payload[0] & 0xF8:  # reserved bits are set
            return Status.INVALID, b""
        transaction = payload[0]
        header = payload[:2]
        space = self.render_space()
        if transaction == reg.SHORT_READ and len(payload) < reg.SHORT_READ_SIZE:
            return Status.SIZE_NOT_SUPPORTED, b""
        if transaction == reg.SHORT_READ and len(payload) == reg.SHORT_READ_SIZE:
            address, length = struct.unpack_from("<IH", payload, 2)
            if length == 0 or length > self.max_payload - len(header):  # OQ-23
                return Status.SIZE_NOT_SUPPORTED, header
            if address + length > len(space):
                return reg.MMIO_ADDRESS_OUT_OF_RANGE, header
            self._channel_status_read(address, length)
            return Status.SUCCESS, header + bytes(space[address : address + length])
        if transaction == reg.SHORT_WRITE:
            data_start = reg.SHORT_WRITE_MIN_SIZE - 1  # Errata 1 issue 1: at least one Data byte
            if len(payload) < data_start:
                return Status.SIZE_NOT_SUPPORTED, b""
            address = struct.unpack_from("<I", payload, 2)[0]
            data = payload[data_start:]
            if not data:
                return Status.SIZE_NOT_SUPPORTED, header
            if address + len(data) > len(space):
                return reg.MMIO_ADDRESS_OUT_OF_RANGE, header
            ignored: Counter[str] = Counter()
            for offset, value in enumerate(data):
                reason = self._write_byte(address + offset, value)
                if reason:
                    ignored[reason] += 1
            for reason, count in ignored.items():
                trace.say("%d byte(s) of the write ignored: %s", count, reason)
            return Status.SUCCESS, header
        return Status.INVALID, b""

    def _vendor_start(self) -> int:
        return reg.channel_slot(len(self.channels))

    def render_space(self) -> bytearray:
        """The whole MMIO space as the host would read it right now."""
        space = bytearray(self._vendor_start() + len(self.vendor_region))
        struct.pack_into("<H", space, reg.OBMF_VER, self.obmf_version)
        struct.pack_into(
            "<HH", space, reg.VENDOR_ID, self.settings.vendor_id, self.settings.device_id
        )
        space[reg.DEVICE_NAME : reg.DEVICE_NAME + reg.DEVICE_NAME_SIZE] = self.name.ljust(
            reg.DEVICE_NAME_SIZE, b"\0"
        )
        space[reg.NUM_OF_CHANNELS] = len(self.channels)
        struct.pack_into("<H", space, reg.CONFIG_STATUS, self._config_status())
        struct.pack_into("<H", space, reg.CONFIG_CONTROL, self._config_control())
        struct.pack_into("<I", space, reg.VENDOR_CONFIGURATION_OFFSET, self._vendor_start())
        for position, channel in enumerate(self.channels.values()):
            slot = reg.channel_slot(position)
            struct.pack_into("<I", space, reg.CHANNEL_OFFSETS + 4 * position, slot)
            image = channel.render()
            space[slot : slot + len(image)] = image
        space[self._vendor_start() :] = self.vendor_region
        return space

    def _channel_status_read(self, address: int, length: int) -> None:
        """A read that covers a CHANNEL_STATUS byte clears its CHANNEL_RESET_DONE (issue 8)."""
        for position, channel in enumerate(self.channels.values()):
            status_address = reg.channel_slot(position) + reg.ERRATA1_HEADER.status
            if address <= status_address < address + length:
                channel.status_was_read()

    def _write_byte(self, address: int, value: int) -> str | None:
        """Write one byte of the MMIO space.  Returns why it was ignored, or ``None``."""
        name_end = reg.DEVICE_NAME + reg.DEVICE_NAME_SIZE
        if address >= self._vendor_start():
            self.vendor_region[address - self._vendor_start()] = value
        elif address >= reg.FIRST_CHANNEL_SLOT:
            position, offset = divmod(address - reg.FIRST_CHANNEL_SLOT, reg.CHANNEL_SLOT_SIZE)
            return list(self.channels.values())[position].write_byte(offset, value)
        elif reg.DEVICE_NAME <= address < name_end:
            if not self.channel0_writable():
                return IGNORED_LOCKED
            self.pending_name[address - reg.DEVICE_NAME] = value  # buffered until APPLY (issue 7)
        elif address == reg.CONFIG_CONTROL:  # the trigger bits all sit in the first byte
            self._write_config_control(value)
        else:
            return IGNORED_READ_ONLY  # below the first channel everything else is read-only
        return None
