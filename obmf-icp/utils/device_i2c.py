# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the device config says about an I2C Controller channel: its speeds, its options and the
devices on its bus.

The YAML keys of a channel entry of type ``i2c_controller``::

    speeds_khz: [100, 400, 1000]    # the speeds the controller supports (Table 79 has no bit)
    default_speed_khz: 400          # I2C_CONTROLLER_SPEED after a reset
    options:                        # each key defaults to false
      bus_recovery: true            # I2C_CONTROLLER_OPTIONS bit 0
      auto_bus_recovery: true       # bit 1
      bus_override: true            # bit 2
      host_notify: false            # bit 3 (suite convention, not defined by the specification)
      bus_timeouts: true            # SCL_LOW_TIMEOUT_MS and SDA_LOW_TIMEOUT_MS (Errata 1 issue 9)
      glitch_filter: false          # GLITCH_FILTER_WIDTH_NS
    max_arbitration_retries: 4      # ARBITRATION_RETRIES 0..n; 0 means no multi-controller bus
    alert_pin: 13                   # GPIO index wired to SMBALERT#; leave out when not wired
    devices:                        # what is on the bus
      - address: 0x50
        type: eeprom                # eeprom, fru or register, see ``I2cDevice``
        page_size: 16               # EEPROM: bytes one write can cover without wrapping
        ...

The tests read this to know what to expect on the bench; the simulator builds its I2C bus from it.
"""

from __future__ import annotations

from dataclasses import dataclass

# kHz -> I2C_CONTROLLER_SPEED, Core Table 79
I2C_SPEED_CODES = {100: 0, 400: 1, 1000: 2, 3400: 3}
I2C_OPTIONS = (
    "bus_recovery",
    "auto_bus_recovery",
    "bus_override",
    "host_notify",
    "bus_timeouts",
    "glitch_filter",
)
# eeprom    a memory the tests may overwrite entirely
# fru       an EEPROM that holds a FRU: tests read it and write only ``rw_register``
# register  a device with registers (a sensor, an expander): tests write only ``rw_register``
I2C_DEVICE_TYPES = ("eeprom", "fru", "register")
ALERT_RESPONSE_ADDRESS = 0x0C  # SMBus Alert Response Address; no target can use it
FIRST_ADDRESS, LAST_ADDRESS = 0x08, 0x77  # 7-bit addresses that are not reserved
MAX_ARBITRATION_RETRIES = 255  # the field is one byte
MAX_REGISTER_OFFSET = 0xFF


@dataclass(frozen=True)
class I2cRegister:
    """A register that always reads the same: a test can poll it to prove the device is there."""

    offset: int
    value: bytes


@dataclass(frozen=True)
class I2cDevice:
    """One target on the bus.

    ``fixed_register`` is read-only: a FRU header, a device id, a temperature the bench holds
    steady.  ``rw_register`` is the offset of one byte a test can write and read back.  An EEPROM
    (type eeprom or fru) has ``size`` bytes, ``address_bytes`` of memory address in a write, and
    it does not answer its address for ``write_cycle_ms`` after a write.  A write must stay within
    one ``page_size`` of the memory, or the address wraps inside the page (a test never crosses
    it).  ``alert`` marks a
    device that can pull SMBALERT# low.
    """

    address: int
    type: str = "register"
    name: str = ""
    fixed_register: I2cRegister | None = None
    rw_register: int | None = None
    size: int = 256
    address_bytes: int = 1
    write_cycle_ms: float = 0.0
    page_size: int = 16
    alert: bool = False

    @property
    def is_eeprom(self) -> bool:
        return self.type in ("eeprom", "fru")


@dataclass(frozen=True)
class I2cSettings:
    """The speeds, options and devices of one I2C Controller channel.

    The defaults are what the program assumes of a controller that states nothing: the three
    speeds every bus can run, no optional function, a single controller on the bus.
    """

    speeds_khz: tuple[int, ...] = (100, 400, 1000)
    default_speed_khz: int = 400
    bus_recovery: bool = False
    auto_bus_recovery: bool = False
    bus_override: bool = False
    host_notify: bool = False
    bus_timeouts: bool = False
    glitch_filter: bool = False
    max_arbitration_retries: int = 0
    alert_pin: int | None = None
    devices: tuple[I2cDevice, ...] = ()

    @property
    def speed_codes(self) -> tuple[int, ...]:
        """I2C_CONTROLLER_SPEED values the controller supports."""
        return tuple(I2C_SPEED_CODES[khz] for khz in self.speeds_khz)

    @property
    def unsupported_speed_codes(self) -> tuple[int, ...]:
        """Defined speed codes (0 to 3) that the controller refuses."""
        return tuple(code for code in I2C_SPEED_CODES.values() if code not in self.speed_codes)

    @property
    def default_speed_code(self) -> int:
        return I2C_SPEED_CODES[self.default_speed_khz]

    @property
    def multi_controller(self) -> bool:
        """True when other controllers can share the bus: arbitration, and retries after it."""
        return self.max_arbitration_retries > 0

    @property
    def options_byte(self) -> int:
        """I2C_CONTROLLER_OPTIONS (Table 79), as the controller reports it."""
        bits = (self.bus_recovery, self.auto_bus_recovery, self.bus_override, self.host_notify)
        return sum(1 << position for position, supported in enumerate(bits) if supported)

    def device(self, address: int) -> I2cDevice | None:
        return next((device for device in self.devices if device.address == address), None)

    def devices_of_type(self, *types: str) -> tuple[I2cDevice, ...]:
        return tuple(device for device in self.devices if device.type in types)


def _register(device: dict, key: str) -> I2cRegister | None:
    entry = device.get(key)
    if entry is None:
        return None
    value = bytes(int(byte) for byte in entry["value"])
    if not value:
        raise ValueError(f"i2c device {device['address']:#04x}: {key} needs at least one byte")
    return I2cRegister(offset=int(entry["offset"]), value=value)


def check_address(address: int) -> None:
    """Raise ``ValueError`` unless ``address`` can belong to a target."""
    where = f"i2c device {address:#04x}"
    if not FIRST_ADDRESS <= address <= LAST_ADDRESS:
        raise ValueError(
            f"{where}: the 7-bit address must be {FIRST_ADDRESS:#04x}..{LAST_ADDRESS:#04x}"
        )
    if address == ALERT_RESPONSE_ADDRESS:
        raise ValueError(f"{where}: {ALERT_RESPONSE_ADDRESS:#04x} is the Alert Response Address")


def _device(entry: dict) -> I2cDevice:
    address = int(entry["address"])
    where = f"i2c device {address:#04x}"
    kind = entry.get("type", "register")
    if kind not in I2C_DEVICE_TYPES:
        raise ValueError(f"{where}: type must be one of {', '.join(I2C_DEVICE_TYPES)}")
    check_address(address)
    eeprom_keys = {"size", "address_bytes", "write_cycle_ms", "page_size"}
    if kind == "register" and eeprom_keys & entry.keys():
        raise ValueError(f"{where}: {', '.join(sorted(eeprom_keys))} are EEPROM keys")
    device = I2cDevice(
        address=address,
        type=kind,
        name=str(entry.get("name", "")),
        fixed_register=_register(entry, "fixed_register"),
        rw_register=None if entry.get("rw_register") is None else int(entry["rw_register"]),
        size=int(entry.get("size", 256)),
        address_bytes=int(entry.get("address_bytes", 1)),
        write_cycle_ms=float(entry.get("write_cycle_ms", 0)),
        page_size=int(entry.get("page_size", 16)),
        alert=bool(entry.get("alert", False)),
    )
    _check_device(device, where)
    return device


def _check_device(device: I2cDevice, where: str) -> None:
    if device.address_bytes not in (1, 2):
        raise ValueError(f"{where}: address_bytes must be 1 or 2")
    if device.size < 1 or device.write_cycle_ms < 0:
        raise ValueError(f"{where}: size must be positive and write_cycle_ms not negative")
    if device.page_size < 1 or device.size % device.page_size:
        raise ValueError(f"{where}: page_size must be positive and divide size")
    memory = device.size if device.is_eeprom else MAX_REGISTER_OFFSET + 1
    fixed, writable = device.fixed_register, device.rw_register
    if fixed and fixed.offset + len(fixed.value) > memory:
        raise ValueError(f"{where}: fixed_register ends beyond the {memory} bytes of the device")
    if writable is not None and not 0 <= writable < memory:
        raise ValueError(f"{where}: rw_register is beyond the {memory} bytes of the device")
    if (
        fixed
        and writable is not None
        and fixed.offset <= writable < fixed.offset + len(fixed.value)
    ):
        raise ValueError(f"{where}: rw_register lies inside fixed_register")


def i2c_settings(entry: dict) -> I2cSettings:
    """The I2C keys of one channel entry; what the entry omits keeps its default."""
    defaults = I2cSettings()
    speeds = tuple(int(khz) for khz in entry.get("speeds_khz", defaults.speeds_khz))
    unknown_speeds = [khz for khz in speeds if khz not in I2C_SPEED_CODES]
    if unknown_speeds or not speeds:
        raise ValueError(f"i2c speeds_khz: use some of {', '.join(map(str, I2C_SPEED_CODES))}")
    default_speed = int(entry.get("default_speed_khz", 400 if 400 in speeds else speeds[0]))
    if default_speed not in speeds:
        raise ValueError(f"i2c default_speed_khz: {default_speed} is not in speeds_khz")
    options = entry.get("options") or {}
    if unknown := sorted(set(options) - set(I2C_OPTIONS)):
        raise ValueError(
            f"i2c options: {', '.join(unknown)} is not one of {', '.join(I2C_OPTIONS)}"
        )
    retries = int(entry.get("max_arbitration_retries", 0))
    if not 0 <= retries <= MAX_ARBITRATION_RETRIES:
        raise ValueError(f"i2c max_arbitration_retries: 0..{MAX_ARBITRATION_RETRIES}")
    devices = tuple(_device(device) for device in entry.get("devices") or ())
    addresses = [device.address for device in devices]
    if len(set(addresses)) != len(addresses):
        raise ValueError("i2c devices: an address is listed twice")
    alert_pin = entry.get("alert_pin")
    return I2cSettings(
        speeds_khz=speeds,
        default_speed_khz=default_speed,
        max_arbitration_retries=retries,
        alert_pin=None if alert_pin is None else int(alert_pin),
        devices=devices,
        **{name: bool(options.get(name, False)) for name in I2C_OPTIONS},
    )
