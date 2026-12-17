# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The register map of the simulated USB hub.  Read this first.

Everything the host can configure sits in one MMIO space that it reaches with Short Read and
Short Write on Channel 0 (OBMF-ICP 1.0.0 §5.3).  Channel data (GPIO values, UART characters,
I2C transfers) travels in ordinary messages on the channel's own number.

The simulator follows 1.0.0 plus Errata 1 as accepted on 7 December 2026.  Where the two differ,
the Errata wins; the places it changes things are marked "Errata 1 issue N" below, with the issue
numbers of the accepted text.

The Errata 1 control bits CHANNEL_ENABLE, RUNTIME_CONFIG_DISABLE, MANUF_PERSIST_ON_APPLY and the
lock requests are write-1 and self-clearing: they take effect at the next apply (or commit) and read
back as written until then.  An apply without CHANNEL_ENABLE disables the channel, so enabling a
channel is an apply.  ``channel.py`` implements this.

    Channel 0 MMIO space                                      size  access
    -------------------------------------------------------------------------------
    0x0000  OBMF_VER                  0x0100 = 1.0               2   read-only
    0x0002  VENDOR_ID                                            2   read-only
    0x0004  DEVICE_ID                                            2   read-only
    0x0006  DEVICE_NAME               text, zero padded         32   read/write, takes effect
                                                                     at APPLY_CONFIGURATION
                                                                     (Errata 1 issue 7)
    0x0026  NUM_OF_CHANNELS                                      1   read-only
    0x0027  reserved                  reads 0                    1   read-only   (issue 7)
    0x0028  CONFIG_STATUS             bits below                 2   read-only   (issue 7)
    0x002A  CONFIG_CONTROL            bits below                 2   read/write  (issue 7)
    0x002C  VENDOR_CONFIGURATION_OFFSET                          4   read-only   (issue 7)
    0x0030  CHANNEL_OFFSET[0..n-1]    start of each channel      4   read-only   (issue 7)
    0x0400  channel in position 0     (HUB_GPIO)          slot of 0x400 bytes, see below
    0x0800  channel in position 1     (HUB_I2C)           slot of 0x400 bytes
    0x0C00  channel in position 2     (HUB_UART)          slot of 0x400 bytes
    0x1000  channel in position 3     (HUB_MMIO)          slot of 0x400 bytes
    0x1400  vendor region             vendor_region_size bytes   -   read/write

    CONFIG_STATUS bits (Errata 1 issue 7), 15:7 reserved and read 0
    -------------------------------------------------------------------------------
    0  MANUF_CONFIG_LOCK_SUPPORTED   3  MANUF_CONFIG_VALID       5  CONFIGURATION_VALID
    1  MANUF_CONFIG_LOCKED           4  RUNTIME_CONFIG_APPLIED   6  CONFIGURATION_LOCKED
    2  RUNTIME_CONFIG_SUPPORTED                                  (5 and 6 are Channel 0 only)

    MANUF_CONFIG_LOCKED is 1 when Channel 0 and every channel are locked.  MANUF_CONFIG_VALID is
    1 when Channel 0 or at least one channel has a saved configuration.  RUNTIME_CONFIG_SUPPORTED
    is 1 when Channel 0 takes runtime configuration and it has not been disabled; it is always 1
    when MANUF_CONFIG_LOCK_SUPPORTED is 0.  RUNTIME_CONFIG_APPLIED is set by an accepted apply to
    Channel 0, to a locked channel, or to any channel of a Device without manufacturing mode;
    a rejected apply and an apply to a channel that is not locked leave it alone; a Device
    reset clears it.

    CONFIG_CONTROL bits (every bit is write-1 and clears itself; reads back as written until the
    apply or commit it belongs to), 15:5 reserved
    -------------------------------------------------------------------------------
    0  RUNTIME_CONFIG_DISABLE    the apply that carries it disables runtime configuration of
                                 Channel 0 and RUNTIME_CONFIG_SUPPORTED follows.  Ignored when
                                 CONFIGURATION_LOCKED is 1 or MANUF_CONFIG_LOCK_SUPPORTED is 0.
    1  MANUF_PERSIST_ON_APPLY    the next apply is also saved; reads 1 until that apply
    2  APPLY_CONFIGURATION       apply the buffered OBMF_DEVICE_NAME
    3  MANUF_CONFIG_LOCK_REQUEST Channel 0 lock selection; reads 1 until the global commit
    4  MANUF_CONFIG_LOCK_COMMIT  global commit trigger: save and lock the applied configuration
                                 of Channel 0 and of the channels that are selected; reads 0

    Manufacturing mode (``manufacturing_mode`` in the yaml) is what MANUF_CONFIG_LOCK_SUPPORTED
    reports.  A saved configuration lives in the Device object, so it survives a channel reset
    and ``Device.reset()``, which is what both a USB port reset and the bench's power switch
    call. It does not survive a new connection (``bench.open()`` builds a new Device).

    One channel slot (Table 65, Errata 1 issue 8), offsets from the start of the slot
    -------------------------------------------------------------------------------
    +0x00  CHANNEL_TYPE               1 mmio, 2 gpio, 3 serial, 4 I2C   1   read-only
    +0x01  CHANNEL_NUMBER             the number used in messages          1   read-only
    +0x02  CHANNEL_NAME               text                                16   read/write
    +0x12  DEVICE_ROLE                0 producer, 1 consumer, 2 symmetric  1   read-only
    +0x13  reserved                   reads 0                              1   read-only
    +0x14  CHANNEL_STATUS             bits 3:0 health, 4 reset done        2   read-only
                                      (clears when read), 5 config valid,
                                      6 config locked, 7 error,
                                      8 runtime config supported,
                                      9 channel enabled (issue 8)
    +0x16  CHANNEL_CONTROL            bit 0 enable, 1 reset, 2 apply,      2   read/write
                                      3 lock request, 4 clear error,
                                      5 runtime config disable (issue 8);
                                      write-1, self-clearing, see above
    +0x18  CHANNEL_SPECIFIC_STATUS    see the channel                      1   read-only
    +0x19  CHANNEL_SPECIFIC_CONTROL   see the channel                      1   read/write
    +0x1A  MAX_REQUEST_PAYLOAD_SIZE   without the 4-byte header           2   read-only
    +0x1C  MAX_RESPONSE_PAYLOAD_SIZE  without the 4-byte header           2   read-only
    +0x1E  reserved                   reads 0                              2   read-only
    +0x20  CONFIG_SIZE                                                     4   read-only
    +0x24  CONFIGURATION_DATA         layout depends on the type           -   read/write

    CONFIGURATION_DATA: a write goes to a buffer, APPLY copies a valid buffer in, and a read
    returns the applied configuration, never the buffer (Errata 1 issue 8).
    -------------------------------------------------------------------------------
    GPIO            +0x00  GPIO_COUNT (2 bytes, read-only), then one 50-byte entry per pin
                    (Table 77): index 2, name 32, direction 1 (0 output, 1 input, 2 disabled),
                    default level 1 (0 low, 1 high, 2 Hi-Z), drive 1, persist 1, bias 1,
                    reserved 1 (+0x27), bias strength 2, drive strength 2, slew 2, debounce 2,
                    reserved 2 (+0x30).
                    Entry n starts at +0x02 + 50 * n.  (Errata 1 issue 2.)
    I2C controller  +0x00  speed (1 byte: 0 100 kHz, 1 400 kHz, 2 1 MHz, 3 3.4 MHz;
                           4 to 255 are reserved, Errata 1 issue 9),
                    +0x01  options (1 byte, read-only, 0: no bus recovery or override),
                    +0x02  glitch filter width in ns (2 bytes), +0x04 SCL low timeout in ms,
                    +0x05  SDA low timeout in ms, +0x06 arbitration retries (1 byte each).
                    These last four are Errata 1, issue 9: 7 bytes in all.  The values are
                    stored and read back; the simulator does not act on them.
    Serial          +0x00  speed in Hz (4 bytes), data bits, stop bits, parity | flow << 4

A channel works only after the host enabled it and applied a valid configuration.

Shared pads: the I2C controller can only use the GPIO pads listed in its ``uses_gpio`` and
the UART only those in its own.  While one of these channels is enabled, its pads are not GPIOs
(requests that name them get status 0x40); when it is not, they are ordinary GPIOs.

``devices/simulator/simulator_usb_hub.yaml`` holds the numbers (channel numbers, pad assignment,
pin count).
"""

from __future__ import annotations

from dataclasses import dataclass

# ---- Channel 0 registers (Table 64, Errata 1 issue 7)
OBMF_VER = 0x00
VENDOR_ID = 0x02
DEVICE_ID = 0x04
DEVICE_NAME = 0x06
DEVICE_NAME_SIZE = 32
NUM_OF_CHANNELS = 0x26

RESERVED = 0x27  # keeps CONFIG_STATUS and CONFIG_CONTROL on even offsets
CONFIG_STATUS = 0x28  # 2 bytes
CONFIG_CONTROL = 0x2A  # 2 bytes
VENDOR_CONFIGURATION_OFFSET = 0x2C
CHANNEL_OFFSETS = 0x30


@dataclass(frozen=True)
class HeaderMap:
    """Where Table 65 keeps the registers that Errata 1 issue 8 moves (offsets in the slot)."""

    status_size: int
    control_size: int
    status: int
    control: int
    specific_status: int
    specific_control: int
    max_request_payload_size: int
    max_response_payload_size: int
    config_size: int
    configuration_data: int


ERRATA1_HEADER = HeaderMap(
    status_size=2,
    control_size=2,
    status=0x14,
    control=0x16,
    specific_status=0x18,
    specific_control=0x19,
    max_request_payload_size=0x1A,
    max_response_payload_size=0x1C,
    config_size=0x20,
    configuration_data=0x24,
)

# ---- MMIO transactions (Tables 5 and 7) and the size of their requests
SHORT_READ, SHORT_WRITE = 0, 1
MMIO_ADDRESS_OUT_OF_RANGE = 0x40
SHORT_READ_SIZE = 8  # MMIO header 2, address 4, read length 2
SHORT_WRITE_MIN_SIZE = 7  # MMIO header 2, address 4, at least one data byte

# CONFIG_STATUS bits
MANUF_CONFIG_LOCK_SUPPORTED = 1 << 0
MANUF_CONFIG_LOCKED = 1 << 1
RUNTIME_CONFIG_SUPPORTED = 1 << 2
MANUF_CONFIG_VALID = 1 << 3
RUNTIME_CONFIG_APPLIED = 1 << 4
CONFIGURATION_VALID = 1 << 5
CONFIGURATION_LOCKED = 1 << 6

# CONFIG_CONTROL bits
RUNTIME_CONFIG_DISABLE = 1 << 0
MANUF_PERSIST_ON_APPLY = 1 << 1
APPLY_CONFIGURATION = 1 << 2
MANUF_CONFIG_LOCK_REQUEST = 1 << 3
MANUF_CONFIG_LOCK_COMMIT = 1 << 4

# ---- where the channels and the vendor region start
FIRST_CHANNEL_SLOT = 0x400
CHANNEL_SLOT_SIZE = 0x400  # the GPIO table of 14 pins needs 0x24 + 2 + 14 * 50 = 0x2E2


def channel_slot(position: int) -> int:
    """Start of the slot of the channel in ``position`` (0 for the first channel listed)."""
    return FIRST_CHANNEL_SLOT + position * CHANNEL_SLOT_SIZE


# ---- channel header (Table 65), offsets from the start of the slot.  The registers from
# CHANNEL_STATUS on are in ``HeaderMap``: Errata 1 issue 8 moves them.
CHANNEL_TYPE = 0x00
CHANNEL_NUMBER = 0x01
CHANNEL_NAME = 0x02
CHANNEL_NAME_SIZE = 16
DEVICE_ROLE = 0x12

# CHANNEL_STATUS bits 3:0 (health) and flags
HEALTH_OK = 1
HEALTH_DISABLED = 2
HEALTH_CONFIG_ERROR = 3
HEALTH_ERROR = 15
STATUS_RESET_DONE = 1 << 4
STATUS_CONFIG_VALID = 1 << 5
STATUS_CONFIG_LOCKED = 1 << 6
STATUS_ERROR = 1 << 7
STATUS_RUNTIME_CONFIG_SUPPORTED = 1 << 8  # Errata 1 issue 8
STATUS_ENABLED = 1 << 9  # Errata 1 issue 8

# CHANNEL_CONTROL bits
CONTROL_ENABLE = 1 << 0
CONTROL_RESET = 1 << 1
CONTROL_APPLY = 1 << 2
CONTROL_LOCK_REQUEST = 1 << 3
CONTROL_CLEAR_ERROR = 1 << 4
CONTROL_RUNTIME_CONFIG_DISABLE = 1 << 5  # Errata 1 issue 8

# CHANNEL_TYPE values
TYPE_MMIO = 0x01
TYPE_GPIO = 0x02
TYPE_SERIAL = 0x03
TYPE_I2C_CONTROLLER = 0x04
CHANNEL_TYPES = {
    "mmio": TYPE_MMIO,
    "gpio": TYPE_GPIO,
    "serial": TYPE_SERIAL,
    "i2c_controller": TYPE_I2C_CONTROLLER,
}
