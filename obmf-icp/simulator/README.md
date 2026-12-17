# Simulated OBMF-ICP USB hub

A small model of an OBMF-ICP USB hub, used to develop and check the tests without hardware. It runs
in one of two ways:

- **inside the test process** (`--simulator`): nothing to install or start;
- **as a USB device on a Linux machine** (USB/IP): the kernel sees a real USB device, so `lsusb`,
  usbmon, libusb, the OBMF-ICP Linux driver and the standard GPIO, I2C and serial tools work on it.

All eight device profiles follow OBMF-ICP 1.0.0 with Errata 1 as accepted on 7 December 2026.
`simulator_slow_apply` delays channel validation so the host must wait for
`CONFIGURATION_VALID` instead of assuming that the write completed the change.
See `registers.py` for the register map. The simulator is **not** a conformance reference.
A pass against it shows that the tests and utilities work, not that a real Device conforms.

The simulator implements the Device side of the protocol. It shares device-file types,
bench interfaces, USB errors and SMBus PEC calculation with the suite. The in-process
adapter (`bench.py`) and the USB/IP server connect the model to different transports.
Neither uses the Host's `utils/obmf` request helpers to decide how the Device responds.

Run everything from `obmf-icp/`, with the suite's virtual environment in `.venv`
(`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`).

## Quick start

### Inside pytest (any machine)

```sh
.venv/bin/pytest wire --simulator                  # --device defaults to simulator_usb_hub
.venv/bin/pytest wire --simulator --device simulator_usb_hub
.venv/bin/pytest wire/cfg --simulator --simulator-trace -s    # also show what the Device does
```

Every connection builds a new Device, so each test starts from the boot state.

### As a USB device (Linux with `usbip` and `vhci-hcd`)

Needs Linux with the [usbip tools](https://github.com/torvalds/linux/tree/master/tools/usb/usbip)
(the `usbip` command, from the kernel tree; on Debian and Raspberry Pi OS, `sudo apt install usbip`)
and the [`vhci-hcd` module](https://github.com/torvalds/linux/blob/master/drivers/usb/usbip/vhci_hcd.c),
the virtual host controller that makes the attached device look like a real one
([USB/IP in the kernel](https://github.com/torvalds/linux/tree/master/drivers/usb/usbip), and its
[protocol](https://docs.kernel.org/usb/usbip_protocol.html)).

**With the script** (starts the server and attaches it to this machine as your user; run `sudo
setup/install_user_access` once first, see the Setup in the main README, so that its two
privileged commands need no password):

```sh
simulator/scripts/sim_attach up                       # simulator_usb_hub, the hub for the driver
simulator/scripts/sim_attach up simulator_interrupt_in_out  # another device file from devices/simulator/
OBMF_SIM_TRACE=all simulator/scripts/sim_attach up    # also log every request and answer
simulator/scripts/sim_attach attach                   # attach again, after a `disconnect` fault
simulator/scripts/sim_attach down                     # detach and stop the server
```

The server's log is `simulator.log` in the state directory described below.

**By hand**, the same steps:

```sh
.venv/bin/python -m simulator.serve --device simulator_usb_hub --control &   # USB/IP on :3240
sudo modprobe vhci-hcd
sudo usbip attach -r 127.0.0.1 -b 1-1        # use the server's address if it runs elsewhere
lsusb -d 1209:b0f1                           # ID 1209:b0f1 Generic OBMF-ICP USBIP Simulator
sudo usbip detach -p 0                       # unplug it
```

Then run the tests on it, with the same `--device` as the server:

```sh
.venv/bin/pytest wire   --device simulator_usb_hub -rs
.venv/bin/pytest driver --device simulator_usb_hub --simulator-control 127.0.0.1:3241 -rs
```

The driver tests need the `obmf` modules loaded **before** the attach (`obmf.ko`, `gpio-obmf.ko`,
`i2c-obmf.ko`, `obmf_tty.ko`), or the function devices they look for do not appear.

## How it fits together

The same Device model serves both ways of running; only the way it is reached differs.

```
test --> WireInterface --> SimulatedTransport --> UsbFunction --> Device --> Channel
                                                  (usb.py)       (device.py)  (gpio/i2c/uart)
```

With `--simulator` the test process calls the USB function directly. Over USB/IP the kernel does:
the cable is a TCP connection and the box on it is a Python program.

```
 MACHINE THAT ATTACHES (Linux, root)                          MACHINE THAT RUNS THE SIMULATOR
 +----------------------------------------+                   +--------------------------------+
 | lsusb  wireshark  pytest  gpioset ...  |                   | python -m simulator.serve      |
 |----------------------------------------|                   |  Device -> UsbFunction         |
 | USB core and USB drivers               |                   |     (descriptors, bulk)        |
 | (OBMF-ICP driver)                      |                   |            ^                   |
 |               v                        |                   |            |                   |
 | vhci_hcd, a virtual host controller    |  <== TCP 3240 ==> |  USB/IP server (usbip.py)      |
 +----------------------------------------+                   +--------------------------------+
   usbip attach -r <host> -b 1-1               control channel (optional): TCP 3241, see Fault injection
```

`usbip attach` makes the kernel enumerate the simulated hub like a device on a real port; what goes
over the connection is the [USB/IP protocol](https://docs.kernel.org/usb/usbip_protocol.html):
list, import, then one command per USB transfer.

## What it models

| | |
|---|---|
| Device | One OBMF-ICP node (one USB interface) |
| GPIO | The pins, their pads and the board wires between them (`loopback` in the yaml) |
| I2C controller | One controller, with the targets the yaml lists on its bus. Other addresses NACK |
| UART | One UART. What it transmits is kept for the UART peer, and with `peer: loopback` it also comes back as received characters (a break as an event). With `peer: agent` it does not come back, and `rx_buffer`, `tx_buffer`, `carrier_detect` and `line_override` switch on the buffers, the carrier-down event and the line override (see `simulator_uart_agent`) |
| MMIO | A window of RAM (4096 bytes at 0x10000000) that Short and Long Read and Write reach; an access outside it gets 0x40 and latches `MMIO_ACCESS_ERROR`. See "MMIO" below |
| Channel 0 | Short Read and Short Write, vendor region of 4096 bytes |
| USB | Bulk OUT and Bulk IN; the default hub has no more, as a USB hub shall not implement the Interrupt endpoints. Interrupt IN and OUT (`usb.interrupt_in` and `usb.interrupt_out`, sizes in bytes, 0 = no endpoint) are for the variants `simulator_interrupt_in` and `simulator_interrupt_in_out` (64 bytes each). |

The numbers (channel order, pin count, directions, pads, targets, USB IDs) are in `devices/simulator/simulator_usb_hub.yaml`.
That file is also what the tests read for what to expect. Edit it to change the hub; if you add a
channel or change the layout, check that `CHANNEL_SLOT_SIZE` in `registers.py` still holds the
largest configuration and run `pytest unit/test_simulator.py`. `registers.py` also has the full
register map of Channel 0 and of a channel slot.

### GPIO pads

The GPIO channel models the pad of every pin:

- An input follows the output it is wired to, and raises the interrupts its mode asks for. Inputs
  that fire together share one Interrupt Notify.
- An output that does not drive its pad (Hi-Z default, a Disabled pin, the idle half of an
  open-drain or open-source output) leaves the input to its bias: pull-up reads 1, anything else 0.
- After a channel reset or a device reset an output returns to its `GPIO_DEFAULT_OUTPUT` level
  (0 low, 1 high, 2 Hi-Z), unless its `GPIO_OUTPUT_PERSIST_STATE` is 1. The simulator cannot tell a
  power cycle from a USB reset, so a persistent level survives both.
- `datagram_notify` in the yaml chooses the notification: `false` sends Interrupt Notify
  (command 4), which the host must answer before the next one; `true` sends Interrupt Notify
  Datagram (command 5), never answered. Only `simulator_datagram` sets it to `true`.

The I2C controller and the UART take their pads from the GPIO pool; the yaml names which pins.
While such a channel is enabled and configured, a GPIO request that names its pads gets status
`0x40` (GPIO Index not supported); otherwise they are ordinary GPIOs. GPIO numbers are
GPIO_INDEX values, counted from 0.

### MMIO

The MMIO channel (OBMF-ICP §5.3) is a window of memory. The yaml gives `window_base`,
`window_size`, `max_read_size` and `max_write_size` (the last two are the readable and writable
`MAX_MMIO_*_SIZE`; the base and size are read-only in CONFIGURATION_DATA). The four transactions
work (Short and Long Read and Write); the response repeats the 2-byte MMIO header, as Channel 0's
does. A read longer than `max_read_size` or a write longer than `max_write_size` gets Size not
supported, and so does a read of no bytes; an access outside the window gets 0x40 and sets `MMIO_ACCESS_ERROR`, which the
channel's CLEAR_STATUS clears. The window is zero after a reset. Access privilege levels (0x41)
are not modelled. `MMIO_WINDOW_SIZE_ERROR` reads 1 while an applied maximum is larger than the
window. The wire tests of the channel are `wire/mmio`; `unit/test_simulator_mmio.py` tests the
simulator's side.

### I2C

The channel entry in the device yaml says what the controller can do and what is on its bus (keys
are described in `utils/device_i2c.py`):

| Key | Effect |
|---|---|
| `speeds_khz`, `default_speed_khz` | The speeds apply accepts. |
| `options` | `bus_recovery`, `auto_bus_recovery`, `bus_override` become bits of `I2C_CONTROLLER_OPTIONS`. `bus_timeouts` and `glitch_filter` say whether those fields may be non-zero. `host_notify` says whether the controller has the I2C target role. |
| `max_arbitration_retries` | `ARBITRATION_RETRIES` may be 0 up to this value. |
| `alert_pin` | The GPIO input wired to SMBALERT#. It idles high. |
| `devices` | The targets on the bus: `eeprom` (writable; no acknowledge for `write_cycle_ms` after a write; `page_size` is ignored), `fru` (an EEPROM with a FRU header, read only), `register` (a sensor: `fixed_register` always reads its value, `rw_register` can be written and read back). |

An address-only write or read is a valid transfer. The bus log records address, bytes written and
read, SCL kHz and the outcome of every attempt (`channel.bus_log`; in tests `bench.i2c_analyser()`).

**Block Write Read** (command 2) writes the command code, then reads the count byte and that many bytes.
Read Length 0 means no PEC, 1 means a PEC byte follows; any other value is refused with 0x01
(Invalid). With Read Length 1 the *target* adds the PEC (CRC-8, polynomial 0x07, over the address
with W, the bytes written, the address with R and the bytes read; `utils/smbus.py`). The Device
never checks or repairs a PEC byte.

## Over USB/IP

- **One host at a time.** A second `usbip attach` is refused while the first is attached.
- **Attaching resets the Device**, like plugging the cable: what manufacturing mode saved stays for
  the life of the server, everything else is gone. With `--simulator` every test opens a new
  Device that has saved nothing.
- **A Bulk IN read that finds nothing is held**, like a NAK, and finishes when the Device has a
  message: a response, or a request of its own.
- **Control requests answered:** GET_DESCRIPTOR, SET_ADDRESS, SET/GET_CONFIGURATION, GET_STATUS,
  CLEAR_FEATURE(ENDPOINT_HALT), SET/GET_INTERFACE (setting 0) and the port reset. Anything else is
  STALLed. The Linux host controller for USB/IP answers a port reset itself and does not forward it;
  the USB core then selects the configuration again, so SET_CONFIGURATION 1 on a Device that is
  already configured resets the Device, as the port reset would.
- **`serve` options:** `--device` (stem in `devices/` or a path), `--speed` (`high` or `full`),
  `--host` and `--port` (default `0.0.0.0:3240`), `--busid` (default `1-1`), `--trace`, `--control
  [PORT]` and `--control-host`.

**The tty and the I2C adapter appear only for an enabled channel.** The driver registers the
channels that are enabled when it runs discovery, and the simulator boots with its I2C controller
and its UART disabled (a Device that has saved nothing). So after a plain `usbip attach` there is
a gpiochip but no `/dev/ttyOBMF0`. The driver tests enable the channel on the wire first
(`ensure_channel_enabled` in `utils/driver.py`) and bind the driver again; once they have, the tty
exists and `stty -F /dev/ttyOBMF0 raw -echo clocal; cat /dev/ttyOBMF0 & echo hello > /dev/ttyOBMF0`
sends the text out on TX and, with `peer: loopback`, brings it back on RX. That command line has
not been tried on a Linux host; `driver/serial/test_driver_serial_traffic.py` does the same from
a script.

The device shows as `NVIDIA` / `OBMF-ICP USBIP Simulator` (`usb.manufacturer` and `usb.product`
in the yaml); plain `lsusb` prints a name from `usb.ids` if the host has one for the ID.
`1209:b0f1` is pid.codes' vendor ID (named "Generic") with a product ID that should not be in
`usb.ids`, so the product name comes from the device. If a newer `usb.ids` lists it, change
`usb.product_id` in `devices/simulator/*.yaml`, `unit/test_usbip.py` and `serve.py`.

## Manufacturing mode

The device file's `manufacturing_mode` switches it on, and the variants in `devices/simulator/`
(see the README there) differ in what the Device supports. What manufacturing mode saves stays for
the life of the server; with it off, nothing is ever saved. The behaviour is that of the
specification.

## Variants of the hub

`devices/simulator/README.md` lists the variants and says what each is for.  A variant starts
with `extends: simulator_usb_hub` and holds only the lines it changes (the rule for combining the
files is `overlay` in `utils/device_config.py`).  Run all of them with
`.venv/bin/python -m simulator.run_variants [-- pytest args]`: it prints the passed, skipped and
failed counts of each and the tests that never passed anywhere.

## Trace

The simulator is silent unless asked. `--simulator-trace` prints what the Device receives, answers
and decides; add `-s` so pytest shows it while the test runs.

```sh
.venv/bin/pytest wire/cfg --simulator --simulator-trace -s -k test_lock_selection_bits
.venv/bin/pytest wire/cfg --simulator --simulator-trace=traffic -s    # no decisions
.venv/bin/pytest wire --simulator --simulator-trace-file trace.log    # to a file, no -s needed
OBMF_SIM_TRACE=all .venv/bin/python -m simulator.run_variants         # the same, by variable
```

With a trace file each test starts with a `!! ---- <test id> ----` line.

`>>` is a message from the host, `<<` the Device's answer or a request of its own, `!!` an event
(reset, power cycle, fault, lab equipment) and `..` a decision. Addresses carry register names and
the bits of control and status registers are named:

```
sim  187.3 ms   >> ch0 Short Write ch1 HUB_GPIO.CHANNEL_CONTROL (0x0415) = 05 [ENABLE|APPLY]
sim  187.3 ms        .. ch1 HUB_GPIO: applying the buffered configuration now (702 bytes)
sim  187.3 ms        .. ch1 HUB_GPIO: REJECTED (entry 0: GPIO_INDEX 40): CONFIG_VALID=0, ERROR=1
sim  187.4 ms   << ch0 SUCCESS
sim  205.0 ms   !! power cycle: volatile state is lost, saved state is kept
```

## Fault injection

The simulator follows the specification. It misbehaves only after somebody sends a command on the
**control channel** (`control.py`), the only way to arm a fault. One command is one line of text and
gets one line back, `ok ...` or `error ...`. A fault fires once. Every command shows as a
`!! control:` line in the trace and every firing as a `!! fault:` line, so a failure of the driver
can be matched to its cause.

```
 test or you ---- command line, over TCP ----> control channel ---> the Device misbehaves once
 (nc, pytest)  <--- "ok ..." or "error ..." ---
```

Start the server with `--control` (port 3241, this machine only; `--control-host 0.0.0.0` reaches it
from another machine, which also lets anyone there break the Device), attach it, then:

```
$ nc localhost 3241
report-version 0x0200
ok OBMF_VER now reads 0x0200
wrong-size 3
ok the next response gets a Size 3 too large
stall-bulk-in 1
ok Bulk IN is halted, and the first clear-halt is followed by another STALL
status
ok armed: wrong-size 3 (next response)
```

`help` lists the commands and `help <command>` explains one.

| Command | What the Device does |
|---|---|
| `status` | Says what is armed. |
| `report-version <v>` | Channel 0 reports `v` in `OBMF_VER` (0x0200 is major 2, minor 0). |
| `wrong-size <n>` | The Size field of the next response is `n` bytes too large. |
| `stall-bulk-in [<again>]` | Bulk IN halts until the Host clears the halt. With `<again>`, the first `<again>` clears are followed by another STALL (TS-DRV-USB-002 uses it to see the driver reset the device). |
| `disconnect [stay]` | At the next USB operation the Device leaves the bus. Over USB/IP the connection closes and the Host can attach again (a watcher on the Host may attach it again); in a test the link fails. With `stay` the Device stays off the bus, and a USB/IP import is refused, until `connect`. |
| `connect` | Plugs the Device in again after `disconnect stay`. |
| `hold-response <type>` | Hold the next response until `release-responses`. While the reply is held, the simulator ignores further requests on that channel but still processes other channels and notification acknowledgements. |
| `release-responses` | Sends every withheld response. |
| `delay-channel <type> <seconds>` | Every response of that channel type is sent that many seconds late; `clear-faults` removes it. TS-DRV-MLTI-003. |
| `malformed-response <kind>` | Sends one response that answers nothing, once: `wrong-size` (Size 2 bytes too large), `unlisted-channel`, or `unsolicited` (RqResp=1 with no request). TS-DRV-SEC-003. |
| `send-request <hex bytes>` | The Device sends these bytes to the Host unasked: a whole message (4-byte header, then payload) that may be malformed. `00 00 06 00 00 00 26 00 00 00 01 00` is a Short Read of Channel 0. Needs an attached Host that has configured the function. |
| `fail-config-write <type> <n>` | The n-th Short Write (1 is the next) into that channel's `CONFIGURATION_DATA` fails with a transfer error. Over USB/IP the Host gets `-EPROTO`. |
| `specific-control <type> <v>` | `CHANNEL_SPECIFIC_CONTROL` of that channel holds `v`, also after a reset, and all its bits are writable. |
| `clear-faults` | Forgets every fault that was armed and has not fired (withheld responses are released, delays removed), and undoes every `specific-control` preload: the channel is back to its own reset value and writable bits. |
| `check-channel-types` | Checks that the hub lists an MMIO, a GPIO, a serial and an I2C controller channel. |
| `i2c-fault <fault> [value]` | Disturbs the I2C bus; see below. |
| `i2c-release` | Releases every I2C fault except an alert, and restores the yaml targets. |
| `i2c-target ...` | Plays targets on the bus; see below. |
| `i2c-log [count]`, `i2c-log-clear` | The bus log as text, and clear it. |

`<type>` is `gpio`, `serial`, `i2c-controller` or a channel type number.

### I2C faults

`i2c-fault <fault> [value]`, with the result on the controller's status:

| Fault | Result |
|---|---|
| `scl-low`, `sda-low` | A line is held low: status `0x40` (timeout) when a timeout field is non-zero, else the generic `0x02`. Time does not pass: the timeout is reported at once. |
| `sda-stuck` | Like `sda-low`, but nothing frees it, not even bus recovery. |
| `bus-busy` | Another controller owns the bus: `0x42`. (A control override of a line also gives `0x42`.) |
| `nack [n\|always]` | The next n requests (or all) are not acknowledged: `0x43`. |
| `arbitration [n\|always]` | The controller loses arbitration n times. It retries `ARBITRATION_RETRIES` times, so with 0 retries one loss gives `0x41`, with 2 retries two losses are survived. |
| `alert <address>` | SMBALERT# goes low (a level-low interrupt fires) and stays low until the host reads the Alert Response Address 0x0C, which returns the alerting address shifted left by one. |

Bus recovery (`TRIGGER_BUS_RECOVERY`, or automatic after an SDA timeout when enabled) sends 9 clock
pulses. A target that holds SDA lets go (`BUS_RECOVERY_SUCCESS`); with SDA stuck for good or SCL
held, `BUS_RECOVERY_FAILED` is set.

### I2C targets

A target added here is a 256-byte memory with no write cycle; the yaml targets keep their own
behaviour until `restore`. Addresses and numbers take `0x` hex or decimal; data is hex bytes.

| Command | Effect |
|---|---|
| `i2c-target add <address> [hex bytes]` | A target at that address, memory preloaded from offset 0. |
| `i2c-target remove <address>` | The address NACKs. |
| `i2c-target memory <address> <offset> <hex bytes>` | Change bytes in its memory. |
| `i2c-target answer <address> <code> <hex bytes>` | A read that follows a write starting with that command code returns these bytes (padded with 0xFF): how a block is served. |
| `i2c-target nack-byte <address> <index\|off>` | The target refuses that data byte of a write; earlier bytes are stored. |
| `i2c-target pec <address> <right\|wrong>` | The PEC byte the target adds after a block is right (default) or its complement. |
| `i2c-target restore`, `i2c-target list` | Back to the yaml targets; show the targets. |

For example, put a target at 0x20 holding `DE AD BE EF`, then read it from the Linux host (the
driver registers the controller as an I2C adapter; `<bus>` is its number, see `i2cdetect -l`):

```
$ nc localhost 3241
i2c-target add 0x20 DE AD BE EF
ok a target answers at 0x20 and holds 4 byte(s) from 0
```

```sh
i2cdetect -y <bus>               # 0x20 now answers
i2cget -y <bus> 0x20 0x00        # 0xde, the byte at offset 0
i2ctransfer -y <bus> w1@0x20 0 r4   # 0xde 0xad 0xbe 0xef
```

To serve an SMBus block, `i2c-target answer 0x20 0x60 03 A1 B2 C3` makes a Block Write Read of command
0x60 return `03 A1 B2 C3`; with Read Length 1 the target's PEC byte follows.

### From a test

Driver tests of the I2C bus use `simulated_i2c_bus` (`simulator/control_i2c.py`: `hold_scl_low`,
`hold_sda_low`, `lose_arbitration`, `add_target`, `answer_with`, `release_all`), built on the same
command lines.  The wire tests use the `device_simulator` fixture (root `conftest.py`), a `ControlClient` that sends these
command lines (it skips on a real Device), and `i2c_fixture` for the I2C ones (`hold_scl_low`,
`hold_sda_low`, `hold_bus`, `nack_requests`, `lose_arbitration`, `raise_alert`, `add_target`,
`remove_target`, `write_target_memory`, `answer_with`, `nack_data_byte`, `send_wrong_pec`,
`transfers`; `release_all()` undoes them).

| Run | Option | The lines go |
|---|---|---|
| Wire tests with `--simulator` | `--simulator` | straight to the simulator in the same process |
| Driver tests on a standalone simulator over USB/IP | `--simulator-control HOST[:PORT]` | over TCP to the control channel (default port 3241) |

```python
def test_host_rejects_an_unsupported_obmf_icp_version(device_simulator, ...):
    device_simulator.report_obmf_version(0x0200)   # sends: report-version 0x0200
```

Illegal requests from the *Host* side (bad Size, reserved bits, unknown channel) need no simulator
support: `utils/obmf/defects.py` builds them for the wire tests.

## Lab equipment (`--simulator` only)

The bench provides what the tests ask for through fixtures:

| Fixture | What the simulator does |
|---|---|
| `pin_driver` | Drives the input pads of the GPIO channel. Interrupts raised by one call share one notification. |
| `uart_peer` | `received()` is what the UART has transmitted since `clear()`, `breaks_received()` the Generate Break requests, `send(characters)` and `send_break()` arrive on RX. With `peer: agent` also `hold_transmitter()` and `release_transmitter()` (flow control), `drop_carrier()` and `line_is_high("rx" or "tx")`. |
| `bench.pad_monitor()` | A logic analyser: sees an undriven pad and records what a pad did (`record(pin)`). |
| `bench.i2c_analyser()` | Reads the bus log: `transfers()`, `sda_is_high()`, `scl_is_high()`, `clock_pulses()`, `scl_khz()`, `scl_pulses_in_last_transfer()`. |

## Not modelled

- Interrupt endpoints for the Linux driver: `serve` carries them (endpoint 2) on
  `simulator_interrupt_in` and `simulator_interrupt_in_out`, but the driver reads only the bulk
  endpoints. The default hub has none, so its GPIO notifications arrive on Bulk IN, which the
  driver reads. Interrupt IN carries the GPIO notifications on the variants; the serial and I2C
  requests stay on Bulk IN.
- A power cycle that differs from a USB port reset: both lose volatile settings and keep what
  manufacturing mode saved. A new connection (`bench.open()`) loses that too.
- Saving of the Channel 0 vendor region and of the channel names.
- GPIO drive strength, slew and debounce (the fields exist and have no effect), and pulses of a
  given width (there is no time).
- UART line-timeout events and the time the UART takes to send or receive: the buffers fill and
  empty by what the host has answered, not by baud rate. The `agent` peer exists only in the test process.
- I2C Host Notify, the glitch filter (stored, no effect) and elapsed time.
- Other channel types (MMIO channel, I2C target, I3C, IPMI, SPI, ...).
