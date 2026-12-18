# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run the simulated USB hub on its own, as a USB/IP device, without the test suite.

Usage, from ``obmf-icp/``:

    .venv/bin/python -m simulator.serve                          # the default hub
    .venv/bin/python -m simulator.serve --device simulator_uart_agent --trace

Then, on a Linux machine (this one or another that can reach it), as root:

    modprobe vhci-hcd
    usbip list -r <host>                 # shows 1-1, the simulated hub
    usbip attach -r <host> -b 1-1        # it appears as a USB device (--tcp-port N before the
                                         # sub-command when the server listens on another port)
    lsusb -v -d 1209:b0f1                # ... and every USB tool works on it
    usbip detach -p 0                    # unplug it

The server runs anywhere Python does, a Mac included, but only a Linux machine can attach the
device.  The machine that attaches needs the ``usbip`` tool (package ``usbip`` or
``linux-tools``) and the ``vhci-hcd`` kernel module.  See ``simulator/README.md``.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

from utils.usb.usb import Speed

from . import trace
from .bench import PACKET_SIZES
from utils.device_config import find_device_file

from .config import DEFAULT_CONFIG, load_hub_settings
from .control import DEFAULT_CONTROL_PORT, ControlServer, FaultCommands
from .device import Device
from .usb import UsbFunction
from .usbip import DEFAULT_BUSID, DEFAULT_PORT, UsbipServer, check_busid


def device_file(name: str) -> Path:
    """``simulator_uart_agent`` or a path to a yaml file."""
    path = Path(name)
    if path.suffix:
        return path
    return find_device_file(name) or path.with_suffix(".yaml")


def _busid(text: str) -> str:
    try:
        return check_busid(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def usbip_commands(listen_host: str, port: int, busid: str) -> list[str]:
    """The ``usbip`` command lines that reach this server from a Linux machine.

    A wildcard address is no address to connect to, so it is replaced by this machine's name.
    ``--tcp-port`` comes before the sub-command, as the tool wants it.
    """
    host = socket.gethostname() if listen_host in ("", "0.0.0.0", "::") else listen_host
    usbip = f"sudo usbip --tcp-port {port}"
    return [
        "sudo modprobe vhci-hcd",
        f"{usbip} list -r {host}",
        f"{usbip} attach -r {host} -b {busid}",
    ]


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Serve the simulated hub over USB/IP.")
    parser.add_argument(
        "--device", default=DEFAULT_CONFIG.stem, help="device file (default: %(default)s)"
    )
    parser.add_argument("--speed", choices=("high", "full"), default="high")
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--busid", type=_busid, default=DEFAULT_BUSID, help="bus id the device is listed as"
    )
    parser.add_argument(
        "--control", type=int, nargs="?", const=DEFAULT_CONTROL_PORT, metavar="PORT",
        help="open the control channel on this TCP port (default %(const)s) so that faults can "
        "be injected; without it the Device always behaves as the specification says",
    )  # fmt: skip
    parser.add_argument(
        "--control-host",
        default="127.0.0.1",
        help="address the control channel listens on (default: %(default)s, this machine only)",
    )
    parser.add_argument(
        "--trace", nargs="?", const="all", choices=("all", "traffic"),
        help="print every request and answer of the Device (default: nothing)",
    )  # fmt: skip
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    options = parse_arguments(sys.argv[1:] if arguments is None else arguments)
    trace.enable_from_option(options.trace)
    settings = load_hub_settings(device_file(options.device))
    packet_size = PACKET_SIZES[Speed(options.speed)]
    function = UsbFunction(Device(settings), settings.usb, packet_size)
    server = UsbipServer(function, (options.host, options.port), options.busid)
    control = None
    control_is_running = False
    try:
        if options.control is not None:
            commands = FaultCommands(lambda: function, server.lock)
            control = ControlServer(commands, (options.control_host, options.control))
            control.start()
            control_is_running = True
        usb = settings.usb
        print(f"{settings.name}: {usb.vendor_id:04x}:{usb.product_id:04x}, {options.speed} speed")
        print(f"USB/IP on {options.host}:{server.port}, bus id {options.busid}.  From Linux:")
        for command in usbip_commands(options.host, server.port, options.busid):
            print(f"  {command}")
        if control is not None:
            print(f"Control channel on {options.control_host}:{control.port} (nc, then: help).")
        print("Ctrl-C stops the server.")
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.close()
        if control is not None:
            if control_is_running:
                control.stop()
            else:
                control.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
