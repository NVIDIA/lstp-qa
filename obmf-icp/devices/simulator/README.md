# Simulated devices

Every file here is a model of one Device for the simulator (`simulator/`) and, at the same time,
the product definition the tests read (`--device <stem>`).  The default is `simulator_usb_hub`.
All eight profiles follow OBMF-ICP 1.0.0 with Errata 1 (accepted 7 December 2026).

    pytest wire --simulator --device simulator_interrupt_in     # one variant
    python -m simulator.run_variants                            # all of them, and what never ran
    python -m simulator.serve --device simulator_usb_hub        # over USB/IP, for the Linux driver

## The default hub

`simulator_usb_hub` is the Device the suite is written against and the one that matters most:
every test is written for it first, and every variant is only this file with something changed.
It is a USB hub with a management function, as the USB Hub requirements describe it.

| Design decision | In the file |
|---|---|
| Supports the manufacturing flow: configure, save, lock, commit | `manufacturing_mode: true` |
| Supports runtime configuration: a locked channel can be reconfigured, enabled and disabled until the next reset | `runtime_config_supported: true` |
| The test is a loopback: outputs are wired to inputs, and the UART's TX is wired to its RX | `loopback:` on the GPIO channel, `peer: loopback` on the UART |
| The tests require Bulk IN and Bulk OUT only on the hub management interface | `usb_hub: true` |
| The simulator advertises no Interrupt endpoints | `usb.interrupt_in: 0`, `usb.interrupt_out: 0` |
| GPIO interrupts are Interrupt Notify (command 4), acknowledged by the host, carried on Bulk IN | `datagram_notify: false` |
| No Interrupt Notify Datagram | `datagram_notify: false` (only `simulator_datagram` sets it) |
| A vendor-defined configuration region after the channels | `vendor_region: true`, `vendor_region_size: 4096` |

### Channels

| # | Name | Type | What it is |
|---|------|------|------------|
| 1 | `HUB_GPIO` | GPIO | 14 GPIOs, numbered 0 to 13 (GPIO_INDEX). Ten are free; four are shared with channels 2 and 3 |
| 2 | `HUB_I2C` | I2C controller | One controller on GPIO 7 (SDA) and GPIO 8 (SCL), with two devices on its bus |
| 3 | `HUB_UART` | Serial | One UART on GPIO 10 (TX) and GPIO 11 (RX), TX wired to RX |
| 4 | `HUB_MMIO` | MMIO | A 4096-byte window at 0x10000000 that reads back what was written. The tests in `wire/mmio` use it |

### The 14 GPIOs

Two pads belong to the I2C controller and two to the UART. While such a channel is enabled, its
pads are not GPIOs. A request for one claimed pad returns `0x40`. Releasing the pad restores
its configured GPIO direction. A pin configured as Disabled returns `0x42` on its own. When
some operations succeed and others fail, the valid ones take effect and the request returns `0x43`.

| GPIO | Boots as | Role |
|------|----------|------|
| 0 | output | pin **A**; wired to GPIO 1 |
| 1 | input | reads back A; interrupts |
| 2 | output | pin **B**; wired to GPIO 3 |
| 3 | input | reads back B; interrupts |
| 4 | output | drives C |
| 5 | input | pin **C**, input with interrupts, driven by GPIO 4 |
| 6 | output | drives D |
| 7 | input | I2C SDA while the I2C controller is enabled |
| 8 | output | I2C SCL while the I2C controller is enabled |
| 9 | input | pin **D**, input with interrupts, driven by GPIO 6 |
| 10 | output | UART TX while the UART is enabled |
| 11 | input | UART RX while the UART is enabled |
| 12 | input | SMBALERT# (`alert_pin`); an I2C device pulls it low; interrupts |
| 13 | input | pin **E**, an input that cannot raise an interrupt (Set Interrupt Config gets 0x41) |

Four wires on the board connect an output pad to an input pad (0 to 1, 2 to 3, 4 to 5, 6 to 9),
so a test drives an input by setting the output it is wired to, and reads an output back through
the input. `test_pins` names A to E for the tests; no test carries a GPIO number.

### The I2C bus

| Address | Device | Why it is there |
|---------|--------|-----------------|
| 0x50 | scratch EEPROM, 256 bytes, no acknowledge for 5 ms after a write | the memory the driver and the I2C tests read and write; `i2cget 0x50` is what the driver tests start with |
| 0x48 | temperature sensor, a register device that can pull SMBALERT# low | an SMBus device; its alert is what the SMBALERT# tests raise |

Any other address NACKs. Speeds 100, 400 and 1000 kHz (speed code 3, 3.4 MHz, is refused); bus
recovery, automatic recovery, bus override and bus timeouts are supported, the glitch filter and
SMBus Host Notify are not.

### The UART

`peer: loopback`: whatever the host transmits comes back as received characters, and a break
comes back as a break event. 9600 to 921600 baud, 8 data bits, 1 stop bit, any parity, any flow
control (accepted, but nothing holds the transmitter). It has no buffers, carrier detect or line
override; `simulator_uart_agent` adds those.

**Try it by hand with the driver loaded.**  Yes: the driver registers a tty for the UART channel,
and with `peer: loopback` what you write comes back as received characters.  The driver tests do
exactly this (`driver/serial/`).

    simulator/scripts/sim_attach up simulator_usb_hub     # start the hub, attach it over USB/IP
    ls /dev | grep -i obmf                                # the tty the driver registered
    stty -F /dev/<tty> raw -echo clocal 115200            # a raw line; clocal: an open must not wait for carrier
    cat /dev/<tty> &                                      # whatever comes back
    printf 'hello' > /dev/<tty>                           # hello is printed by the cat
    OBMF_SIM_TRACE=traffic simulator/scripts/sim_attach up   # the same, with every request in the log named in simulator/README.md

The driver reads only the bulk endpoints, and the default hub has only those (a USB hub shall not
implement the Interrupt endpoints), so GPIO interrupts reach the driver on Bulk IN.

### What the default hub does not model

Glitch filter and Host Notify on the I2C bus, UART buffers, and MMIO access privileges are left
out on purpose; so are things that need time, because the simulator has none (bus timeouts
elapse at once). `wire.disc.test_identity::test_vendor_configuration_offset` needs a Device
with *no* vendor region, which no variant here is.

## The variants

A variant is a short file that starts with `extends: simulator_usb_hub` and holds only what it
changes, so it cannot drift from the default.  The rule for combining the two
(`overlay` in `utils/device_config.py`): mappings merge key by key, `channels` merge by `name`,
any other value (a list of wires, say) replaces the default's.  A variant exists because some
tests need a Device with a feature the default lacks, or without one it has.

| File | What it models | Changes against the default | Runs |
|------|----------------|-----------------------------|------|
| `simulator_usb_hub` | The default hub: **Bulk IN and Bulk OUT only**. Notifications arrive on Bulk IN. | none | the suite; the driver tests |
| `simulator_slow_apply` | Channel validation finishes after the apply request is acknowledged | `apply_delay_ms` | wire tests that wait for `CONFIGURATION_VALID` |
| `simulator_interrupt_in` | A device that is not a hub, with an Interrupt IN endpoint and no Interrupt OUT: notifications go out on Interrupt IN, the host answers on Bulk OUT | `usb.interrupt_in: 64`, `usb.interrupt_out: 0` | the notification tests on Interrupt IN |
| `simulator_interrupt_in_out` | GPIO notifications use Interrupt IN and OUT. The I2C controller advertises Host Notify. | `usb.interrupt_in: 64`, `usb.interrupt_out: 64`, `HUB_I2C.options.host_notify: true` | Interrupt tests; I2CC-065 and the injected Bulk IN request in I2CC-068 |
| `simulator_datagram` | A device whose notifications are Interrupt Notify Datagram (command 5, no answer) on a small Interrupt IN; the interrupt pins are more than one transfer names | `datagram_notify: true`, `usb.interrupt_in: 11` (three pins per transfer, so the four pins the lab always drives split), `usb.interrupt_out: 64`, two more loopback wires (8 to 7, 10 to 11) | GPIO-030, 031, 047, USB-012 |
| `simulator_uart_agent` | A UART the Device consumes (DEVICE_ROLE Consumer), wired to an agent instead of to itself, with buffers, carrier detect and line override | `role: consumer`, `peer: agent`, `rx_buffer`, `tx_buffer`, `carrier_detect`, `line_override` | CFG-018, SER-006, 011, 015, 016, 017, 020, CFG-049 |
| `simulator_no_manufacturing` | No manufacturing mode | `manufacturing_mode: false` | CFG-014, 019, 020 |
| `simulator_no_runtime_config` | No runtime configuration (CONFIG_STATUS RUNTIME_CONFIG_SUPPORTED = 0) | `runtime_config_supported: false` | CFG-022 |

Variants that were merged: the Consumer UART now lives in `simulator_uart_agent` (the two
changes do not interact), and the hub without interrupt endpoints is the default.  The two
`no_` files cannot be one file: a Device with neither a manufacturing mode nor runtime
configuration can never be configured, and every test that configures a channel fails on it.

A template for a real Device, `devices/example_device.yaml`, is one directory up.

## Which one for what

- Wire tests: all of them, one run each; a test that skips on one runs on another.  Run the
  whole set with `simulator.run_variants`, or run each file in turn with `--device`.
- Vendor region tests (`wire/ext/`, DISC-043): every variant runs them; the region is part of the
  default hub, so none needs a special one.
- Interrupt endpoint tests (`wire/usb/test_interrupt_endpoints.py`, `wire/gpio/`):
  `simulator_interrupt_in` and `simulator_interrupt_in_out` (acknowledged notifications),
  `simulator_datagram` (datagrams, more interrupt pins than one transfer holds).  The default hub
  skips them: it has no interrupt endpoint.
- Driver tests (`driver/`): both `simulator_usb_hub` and `simulator_interrupt_in_out` over USB/IP.
  Only the second profile advertises Host Notify. Injecting a request tests the Host's reply,
  not the physical SMBus target or the Device's forwarding of bus events.

## Adding a variant

Start the file with `extends: simulator_usb_hub`, give it its own `usb.product` (so `lsusb` tells
it apart), and write only the keys it changes, with a comment on what it is for.  Then list the
file in `VARIANTS` in `simulator/run_variants.py`;
`unit/test_simulator_variants.py` fails when the directory and `VARIANTS` disagree.
