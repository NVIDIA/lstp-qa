# OCP OBMF-ICP over USB: compliance test suite

A test suite for Devices that implement OBMF-ICP (the Open Boot and Management Framework,
Interface Consolidation Protocol) over the OBMF-ICP USB device class.

**Specification followed:** [OBMF-ICP 1.0.0](https://www.opencompute.org/wp-content/uploads/2026/10/obmf-icp-1-0-0.pdf)
**with Errata 1**
(accepted 7 December 2026, 13 issues), and the
[USB Device Class Specification for OBMF-ICP 1.0.0](https://www.opencompute.org/documents/obmf-icp-over-usb-1-0-pdf).

The suite has two layers that test a Device, plus a model of a Device to develop and try them
against:

| Directory | What it tests | How |
|---|---|---|
| `wire/` | The Device itself: USB descriptors, messages, Channel 0 (discovery and configuration), GPIO, I2C controller, serial, MMIO, security | Talks USB directly with libusb. The Linux driver is detached while a test runs |
| `driver/` | The Linux OBMF-ICP driver on top of the Device | The driver is bound. Uses sysfs, `gpioget`/`gpioset`, `i2ctransfer`, `stty`, usbmon |
| `manual/` | The same cases as `wire/` and `driver/` that need an instrument on the Device (logic analyser, I2C fixture, UART peer, forced USB speed) | By hand, with the instrument |
| `simulator/` | A simulated USB hub (GPIO, I2C controller, UART, MMIO) to run the suite without hardware | In process (`--simulator`) or over USB/IP. See [`simulator/README.md`](simulator/README.md) |
| `unit/` | The suite's own helpers, with a scripted fake transport | No Device needed |
| `devices/` | What to expect of each Device: one YAML file per Device under test | See "Add a new device" |
| `setup/` | One-time setup of a Linux test machine, so that the tests run without `sudo` | See "Setup" |
| `tools/` | Report generator and XUnit merge | See "Results report" |

Every test has the shape of its specification case (Setup, Steps, Checks) and a header comment
with the id, the title and the requirements it covers; see "Reading a test". Requirement ids
(`MSG-031`) and test ids (`TS-WIRE-MSG-017`) are looked up in
[`docs/requirements.md`](docs/requirements.md), which lists each requirement with its level, its
source section, its text and the tests that cover it.

## Quick start

Needs Python 3 and, for hardware, libusb. Linux is the target platform.

```sh
cd obmf-icp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pytest wire --simulator -rs          # the wire tests against the simulated hub
```

`--simulator` runs the simulated hub inside the test process: no hardware, no USB/IP, no root.
`-rs` prints why each skipped test did not run. `--device` selects the device file; with
`--simulator` it defaults to `simulator_usb_hub`.

```sh
.venv/bin/pytest wire/usb --simulator -rs                              # one directory
.venv/bin/pytest wire --simulator --device simulator_interrupt_in      # a variant of the hub
.venv/bin/pytest wire --simulator --run-slow                           # include the slow tests
python -m simulator.run_variants                                       # every simulated variant
```

## Setup: run without sudo

Using libusb, usbmon and writing a few sysfs files needs elevated access.
Give it once to a group, and every command below runs as normal user.

```sh
sudo setup/install_user_access --user $USER --usb-id <VID:PID of your Device>   # see lsusb
# log out and in again, so that the new groups apply
```

`--usb-id` may be repeated and may be left out for the simulated hub. The script is idempotent
and each step can be undone by deleting the file it names:

- the group `obmf-qa`, and your membership of it and of `gpio`, `i2c` and `dialout` (the nodes of
  the driver's GPIO, I2C and serial interfaces);
- `/etc/udev/rules.d/60-obmf-qa.rules` from [`setup/udev-obmf.rules`](setup/udev-obmf.rules):
  the group may open the Device's USB node, `/dev/usbmon*` and `/dev/obmf-mmio*`.
  Only the simulated hub and the USB IDs selected at install time get group write access
  to their `authorized` attribute for re-enumeration tests;
- `/etc/sudoers.d/obmf-qa` from [`setup/sudoers.obmf-user`](setup/sudoers.obmf-user): the group
  may run `sudo -n tee` on the few sysfs files the driver tests write (`bind`, `unbind`,
  I2C client registration and `/dev/kmsg`), read the kernel log, and attach the simulated hub with `usbip`.
  Read the comments in the file first: it is for a bench machine of your own, not a shared one;
- `usbmon` and `at24` loaded at boot (`/etc/modules-load.d/obmf-qa.conf`): a user cannot load a module, and the EEPROM cases need `at24`.

Loading the driver's kernel modules is the only step that stays root (see "Run the driver
tests"). The test suite was verified on RPi kernel 6.18. It checks the sudoers file with
`visudo` before it installs it and the whole sudo configuration after it, and takes the file out
again (or puts the previous one back) if that check fails.

## Run the wire tests

**What they test.** The Device itself, with libusb and the driver detached: descriptors and
framing, Channel 0, GPIO, I2C controller, serial, MMIO and security.

**Prerequisites.** Python venv (Quick start), libusb, and the Setup above for a Device on USB.
For the simulated hub over USB/IP: Linux with `usbip` and the `vhci-hcd` module (see
[`simulator/README.md`](simulator/README.md)).

**How to run.**

Against the simulator in the test process: fastest, and what to use while developing.

```sh
.venv/bin/pytest wire --simulator -rs
```

Against the simulator over USB/IP, which uses the real libusb path (`LibusbTransport`) and so is
a rehearsal for hardware:

```sh
simulator/scripts/sim_attach up                          # start the simulated hub and attach it
.venv/bin/pytest wire --device simulator_usb_hub -rs
simulator/scripts/sim_attach down
```

`--device` must name the file the simulator was started with. `simulator/README.md` has the
control channel (`--simulator-control`) that the fault-injection tests use.

Against a Device on the bench:

```sh
.venv/bin/pytest wire --device <your_device> -rs
.venv/bin/pytest wire --device <your_device> --usb-path 1-2:1.2 -rs   # when several match
```

- The OBMF-ICP interface is found by its class triple and the `usb:` ID of the device file.
  `--usb-path` (a sysfs name such as `1-2:1.2`) is needed only when several interfaces match.
- While a test runs the kernel driver is unbound; it is bound again when the test ends.
- Tests that need something the Device or the bench lacks (an Interrupt IN endpoint, speed
  control, a pin driver, a UART peer) are skipped with the reason. `-rs` lists them.

## Run the driver tests

**What they test.** The Linux driver from outside, the way a user does: sysfs for what it
registered, the standard tools for what a user sees, the kernel log for what it said and usbmon
for what it put on the link. They test the **Device through the driver**, not the driver's code.

**Prerequisites.**

- Linux, and the Setup above.
- The OBMF-ICP driver modules built for the running kernel and loaded, for the Errata 1 layout of
  Channel 0 (see the driver in "References"). Loading is the one root step; do it once per boot:

  ```sh
  sudo insmod obmf.ko && sudo insmod i2c-obmf.ko && sudo insmod obmf_tty.ko   # obmf first
  sudo insmod gpio-obmf.ko && sudo insmod obmf_mmio.ko   # gpio-obmf needs CONFIG_GPIOLIB_IRQCHIP
  lsmod | grep obmf
  ```

- `usbmon` loaded and debugfs mounted (the Setup loads `usbmon`):
  `sudo mount -t debugfs none /sys/kernel/debug`
- `libgpiod` tools (1.x or 2.x), `i2c-tools` (and the `at24` module for the EEPROM cases; the Setup loads it), `stty`.
  A tool or module that is missing skips the tests that use it, and says which.
- A Device: on the bench, or the simulated hub over USB/IP (`simulator/scripts/sim_attach up`).

**How to run.**

```sh
simulator/scripts/sim_attach up                  # only for the simulated hub
.venv/bin/pytest driver --device simulator_usb_hub --simulator-control 127.0.0.1:3241 -rs
.venv/bin/pytest driver --device <your_device> -rs                    # a bench Device
```

- For the simulated hub use `simulator_usb_hub` (or `simulator_interrupt_in_out`, which has
  Interrupt endpoints the driver must leave alone). The driver reads only the bulk endpoints.
  Only `simulator_interrupt_in_out` advertises SMBus Host Notify. The driver case checks that
  the request reached Bulk IN before it looks for the Host's answer on Bulk OUT.
- Wire and driver tests must not run at the same time: the wire suite detaches the driver.
- `--run-known-issues` runs the tests marked `known_issue` as ordinary tests, so a failure is a
  failure. Without it they are expected to fail (xfail) and the reason is reported.
- Tests that need an instrument skip. Those that need the simulator's control channel
  (`--simulator-control`) skip on a real Device.
- Run pytest as your normal user. If the access check lists files it could not reach, check
  the installed rules and group membership before starting the run again.
- To unload: `sudo rmmod obmf_mmio gpio_obmf obmf_tty i2c_obmf obmf`.

## Manual tests

**What they test.** Cases that need an instrument on the Device's pins, buses or power
are marked `# Run: manual`. A wire test can also use a connection already on the board,
such as UART loopback.

**Power loss is not a USB reset.** `HardwareBench.power_switch()` returns `None`: the
hardware setup does not yet associate a particular Device with a switched supply. A USB
reset or a reset pin leaves power applied. Using a power outlet selected by the host
environment alone could cycle the wrong Device. A bench adapter must map the selected
Device to its own supply and implement `PowerSwitch.cycle()` before claiming this coverage.
The wire helper then reclaims the interface. Until then, the simulator models power loss;
on hardware a missing switch is reported as **not run**, never as a successful power cycle.

**Prerequisites.** The instrument, described in the device file (see `devices/example_device.yaml`):
a logic analyser read with `sigrok-cli` (selected with `--analyser`), an I2C fixture, a UART peer,
a speed control. The instruments are fixtures (`pad_monitor`, `i2c_analyser`, `i2c_fixture`,
`uart_peer`, `line_analyser`, `speed_control`, ...). A test whose instrument the bench lacks is
reported as not run, with "this bench has no ...".

**How to run.**

```sh
.venv/bin/pytest manual --simulator --ignore=manual/driver      # the simulator has a model of each
.venv/bin/pytest manual --device <your_device> --analyser       # on a Device with the equipment
.venv/bin/pytest manual/driver --device <your_device> --analyser
```

`unit/test_no_instruments_outside_manual.py` keeps the split honest.

## Options

| Option | Meaning |
|---|---|
| `--device STEM` | The device file, a file of `devices/` (or `devices/simulator/`) without `.yaml`. Required by tests that read the device config |
| `--usb-path` | Sysfs name of the OBMF-ICP interface, when several have the device file's USB ID |
| `--simulator` | Run against the simulated hub in the test process |
| `--simulator-control HOST[:PORT]` | Control channel of a standalone simulator, for the tests that make the Device misbehave |
| `--simulator-trace[=traffic]`, `--simulator-trace-file PATH` | Print or save what the simulated Device receives, answers and decides |
| `--analyser` | Use the logic analyser that the device file's `analyser:` section describes |
| `--run-slow`, `--soak-duration SECONDS` | Run the tests marked `slow` (soak, power cycling, throughput), and set the soak length |
| `--run-known-issues` | Run the `known_issue` tests as ordinary tests |
| `--allow-manufacturing-lock` | Run the tests that lock the Device's manufacturing configuration. The lock may be permanent |
| `--vendor-doc PATH` | The vendor design document, for the inspection test TS-WIRE-USB-010 |

## Add a new device

A device file says what the Device under test must show; the tests read it and compare. Adding a
Device is one file.

1. **Copy the template** and name it for the Device:

   ```sh
   cp devices/example_device.yaml devices/my_device.yaml
   ```

2. **Fill it in** from what the Device shows. Every key:

   | Key | Meaning |
   |---|---|
   | `name` | The device name Channel 0 reports (`OBMF_DEVICE_NAME`, DISC-028). Required |
   | `nodes` | How many OBMF-ICP nodes (USB interfaces) the Device implements. Default 1 |
   | `usb_hub` | Set `true` for the USB Hub for Servers profile (USB-040): only Bulk IN and Bulk OUT on the OBMF-ICP interface, with both interrupt transfer sizes zero. At the default `false`, TS-WIRE-USB-020 reports `not required`. |
   | `usb: {vendor_id, product_id}` | `idVendor` and `idProduct`. Used to find the Device; another ID is refused |
   | `pci_sig_vendor_id` | Channel 0 `VENDOR_ID` (DISC-027); `0xFFFF` when the vendor has none |
   | `vendor_region` | The Device has a vendor-defined configuration region |
   | `manufacturing_mode` | The Device has a manufacturing lock to test. Variants of the mode are described in the same file |
   | `channels` | The layout the Device boots with, in channel order: `name`, `type` (`gpio`, `i2c_controller`, `serial`, `mmio`, ...), `role` (`producer`/`consumer`), and per type `pin_names`, `loopback` wires, `peer: loopback\|agent`, `devices` on an I2C bus, MMIO window and regions |
   | `capabilities.channels` | A superset of every layout the product supports (DISC-019) |
   | `analyser` | A logic analyser on the bench (optional) |
   | `not_required` | Last resort, see step 5 (optional) |

   All Devices follow the USB class rules: the endpoint count must match the descriptors and
   be 2, 3 or 4 (USB-005), and each absent interrupt endpoint must have a zero transfer size
   (USB-012). The tests read the descriptors from the Device, independently of `usb_hub`.
   The comments in `devices/example_device.yaml` and the simulated devices in `devices/simulator/`
   (see the README there, and `simulator_usb_hub.yaml` for a complete one) show each key at work.

3. **Check the file loads** and look at what the tests will expect:

   ```sh
   .venv/bin/python -c "from pathlib import Path; from utils.device_config import load_device_config as load; print(load(Path('devices/my_device.yaml')))"
   ```

4. **Run**, discovery first, and then everything:

   ```sh
   .venv/bin/pytest wire/disc wire/usb --device my_device -rs
   .venv/bin/pytest wire --device my_device -rs
   ```

5. **Separate product scope from defects.** `utils/limitations.py` decides applicability
   before a test runs. It does not waive known failures. A deviation registry would track
   failures of applicable requirements, which must still run. An applicable failure is a
   defect; `known_issue` marks an expected failure and `--run-known-issues` exposes it as
   an ordinary result. Only a requirement that cannot apply to the product (the Device has no
   pad the bench can drive, no drive strength to set) goes in the `not_required:` section of the
   device file, with the reason, and then runs as **not required** instead of failing:

   ```yaml
   not_required:
     tests:
       TS-WIRE-USB-011: the Device has no pad that the bench can drive
     requirements:
       GPIO-010: the Device does not implement drive strength or slew rate
   ```

   A listed test is not run, and a test is also not run when every requirement it covers is
   listed. `devices/example_device.yaml` shows the section, and `pytest unit` checks that every
   id in every device file exists in the suite. The reason is mandatory and appears in the report.

## Results report

Tell pytest to write XUnit, then build the report from it:

```sh
.venv/bin/pytest wire   --device my_device --junitxml=wire.xml
.venv/bin/pytest driver --device my_device --junitxml=driver.xml
python3 tools/results_report.py wire.xml driver.xml --device my_device \
    --html report.html --tests-csv tests.csv --requirements-csv requirements.csv
```

The report says which tests fail and which requirements fail because of them. Each test has one
status, and so does each requirement:

| Status | Test | Requirement |
|---|---|---|
| `pass` | ran, every check held | every test that covers it passed |
| `fail` | a check failed, or it raised an error | at least one test that covers it failed |
| `xfail` | expected to fail (a known issue), and did | none failed, at least one is a known issue |
| `not run` | skipped: the Device or the bench lacks something, or it is slow or manual. The reason is given | none failed, at least one did not run |
| `not required` | outside the Device profile (for example, USB-040 on a non-hub) or listed in `not_required` | all its tests are not required, or the device file lists it |

A requirement takes the worst status of its tests: fail, then xfail, then not run, then pass. A
test that ran in several files counts once (fail if it failed anywhere).

- `report.html`: one page with the failing requirements and tests first, the reason of each
  expected failure, the tests not run and why, and every test.
- `tests.csv`: one row per test and run: `test_id, title, level, run, test, status, reason,
  requirements, seconds`.
- `requirements.csv`: one row per requirement: `requirement, status`, the number of tests in
  each status, the failing and xfail tests, and the reason when it is not required.

`tools/merge_xunit.py a.xml b.xml --output all.xml` puts several XUnit files side by side (one
suite per file) when another tool needs one. The report reads the merged file as well.

## Reading a test

Each test has the same shape, so it can be compared with the specification line by line:

```python
# TS-WIRE-USB-003  Zero-length packet ends an exact-multiple request  [Mandatory]
# Covers: USB-014, 029
# Needs: usb-host
def test_zero_length_packet_ends_an_exact_multiple_request(link, check):
    # Setup
    #   The Device is enumerated at the highest speed it supports (fixture `link`).
    mps = link.max_packet_size
    ...
    # Steps
    # 1. Build a Short Write whose whole message is wMaxPacketSize bytes long. ...
    ...
    # Checks
    check.equal("USB-014", len(before_zlp), 0, "responses before the zero-length packet")
```

- **Header.** The test id (`TS-WIRE-...` for the wire suite, `TS-DRV-...` for the driver suite),
  the title, the level (`Mandatory`, `Mandatory when present`, `Recommended`, `Optional`), the
  requirements it covers (`Covers:`; a bare number takes the prefix of the id before it), the tools
  it needs, and `# Run: manual` for a manual test. The report reads the id and the requirements
  from this comment.
- **Finding an id.** [`docs/requirements.md`](docs/requirements.md) is the lookup. A requirement id
  such as `MSG-031` (category, number) has a title, a level (Required, Recommended, Optional), the
  section of the specification it comes from, its text and the tests that cover it. A test id such
  as `TS-WIRE-MSG-017` has a title, a kind (wire, driver or manual) and the requirements it covers.
  The header comment of each test lists the same ids, so a failing check names the requirement to
  look up.
- **`check`** is a soft assertion. A failed check is recorded with its requirement id and the test
  goes on; all failures are reported together when the test ends.
- **`link`** is the enumerated Device with the kernel driver detached and the interface claimed.
- **`@pytest.mark.requires("interrupt_endpoint", ...)`** skips the test when the Device or the bench
  lacks something. Every name is a function in `requires.py`, the one table of skips; it returns
  the reason, or `None` when the need is met.
- **Layering.** `utils/usb` moves bytes and reads descriptors; `utils/obmf` builds and parses
  OBMF-ICP messages. Tests call the `utils/obmf` helpers so that a test reads as intent.
- **Markers.** `slow` tests run with `--run-slow`. `known_issue` covers only the named
  exception (`raises=...`) or checks explicitly flagged as the known outcome. An unrelated
  failure in the same test still fails the run. KI-7 covers only the driver's
  generic Busy reply with the Host Notify command echo. Missing requests, missing replies,
  failed setup and other unexpected responses are not covered.

## About the simulator

The simulated hub has GPIOs, an I2C controller, a UART and an MMIO window; `devices/simulator/` has
the device files, each the default hub with one feature changed (Interrupt endpoints, no
manufacturing mode, a UART agent, ...). It is a model for developing the
tests: a pass on the simulator shows that the tests and the utilities work, **not** that a Device
conforms. Outside `simulator/`, only `conftest.py` (the trace, the control client and the bench
class, imported at module level, so also on a run against hardware), the I2C driver tests
(`driver/i2c/`, the control channel's I2C bus) and the unit tests import it; a Device is never
run through its model. Its use, control channel, fault injection and
trace are in [`simulator/README.md`](simulator/README.md).

## References

- [OBMF-ICP 1.0.0](https://www.opencompute.org/wp-content/uploads/2026/10/obmf-icp-1-0-0.pdf),
  the core specification. Section numbers in the tests refer to it.
- OBMF-ICP 1.0.0 Errata 1, effective 7 December 2026. Its 13 corrections take precedence over the core text.
- [USB Device Class Specification for OBMF-ICP 1.0.0](https://www.opencompute.org/documents/obmf-icp-over-usb-1-0-pdf).
- [lstp_module, branch `obmf-drops`](https://github.com/NVIDIA/lstp_module/tree/obmf-drops): the
  Linux driver that the `driver/` tests exercise.
- [lstp-config](https://github.com/NVIDIA/lstp-config): the configuration tool.
- [`simulator/README.md`](simulator/README.md): the simulated hub.
