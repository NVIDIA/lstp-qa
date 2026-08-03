# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# L1 -- Host USB transport (libusb/pyusb) for the raw LSTP QA extension.
#
# Drives LSTP bulk I/O from userspace: claim the LSTP interface (detaching the
# kernel ``lstp`` driver first -- the two are mutually exclusive on the
# interface), then do bulk-OUT request / bulk-IN response exchanges.
#
# Requires pyusb (``pip install pyusb``) and a libusb backend. Import is kept
# out of the pure protocol / ops layers so those modules stay importable
# without USB access.

from __future__ import annotations

import errno
import time
from dataclasses import dataclass

import usb.core
import usb.util

import lstp_proto as proto

# libusb reports a read/write timeout as LIBUSB_ERROR_TIMEOUT.
_LIBUSB_ERROR_TIMEOUT = -7


def _is_timeout(err: usb.core.USBError) -> bool:
    return (
        err.errno == errno.ETIMEDOUT
        or getattr(err, "backend_error_code", None) == _LIBUSB_ERROR_TIMEOUT
    )


class TransportError(Exception):
    """USB-level failure (no device, claim failed, I/O error)."""


@dataclass(frozen=True)
class LstpInterface:
    device: usb.core.Device
    intf_number: int
    ep_in: usb.core.Endpoint
    ep_out: usb.core.Endpoint
    # Interface descriptor triple the match keyed on, retained so tests can
    # re-assert the binding (DISC-003) rather than trusting the matcher.
    intf_class: int
    intf_subclass: int
    intf_protocol: int
    # Bulk-endpoint counts on the interface. DISC-003 asserts the LSTP contract
    # of exactly one bulk-IN + one bulk-OUT; defaults keep older constructions
    # (and hand-built test doubles) valid.
    bulk_in_count: int = 1
    bulk_out_count: int = 1


def _device_key(dev: usb.core.Device) -> tuple | None:
    """Stable physical location of *dev* (bus + downstream port chain).

    Survives a USB reset -- the device address changes on re-enumeration but
    its port topology does not -- so it re-identifies *the same* physical
    device. Returns None when the backend does not expose port numbers, in
    which case callers fall back to vid/pid matching.
    """
    try:
        ports = tuple(dev.port_numbers or ())
    except (NotImplementedError, AttributeError, ValueError):
        return None
    if not ports:
        return None
    return (dev.bus, ports)


def sysfs_usb_name(dev: usb.core.Device) -> str | None:
    """The sysfs USB *device* basename for *dev* (e.g. ``1-1.1.5``), or None.

    Mirrors the kernel ``<busnum>-<port>[.<port>...]`` naming so a ``--usb-path``
    sysfs basename (as used by the driver suite) can select one specific device
    on the wire path. Returns None when the backend does not expose port numbers
    (in which case device selection by path is not possible).
    """
    try:
        ports = tuple(dev.port_numbers or ())
    except (NotImplementedError, AttributeError, ValueError):
        return None
    if not ports:
        return None
    return f"{int(dev.bus)}-{'.'.join(str(p) for p in ports)}"


def _match_lstp_interface(dev: usb.core.Device) -> LstpInterface | None:
    """Return the first LSTP interface on *dev*, or None.

    An LSTP interface advertises class 0xFF, subclass 0x3F,
    protocol == LSTP_VERSION.
    """
    try:
        cfg = dev.get_active_configuration()
    except usb.core.USBError:
        try:
            dev.set_configuration()
            cfg = dev.get_active_configuration()
        except usb.core.USBError:
            return None

    for intf in cfg:
        if (
            intf.bInterfaceClass != proto.USB_INTF_CLASS
            or intf.bInterfaceSubClass != proto.USB_INTF_SUBCLASS
            or intf.bInterfaceProtocol != proto.USB_INTF_PROTOCOL
        ):
            continue
        ep_in = ep_out = None
        n_bulk_in = n_bulk_out = 0
        for ep in intf:
            if usb.util.endpoint_type(ep.bmAttributes) != usb.util.ENDPOINT_TYPE_BULK:
                continue
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                n_bulk_in += 1
                ep_in = ep_in or ep
            else:
                n_bulk_out += 1
                ep_out = ep_out or ep
        if ep_in is not None and ep_out is not None:
            return LstpInterface(
                dev,
                intf.bInterfaceNumber,
                ep_in,
                ep_out,
                intf_class=intf.bInterfaceClass,
                intf_subclass=intf.bInterfaceSubClass,
                intf_protocol=intf.bInterfaceProtocol,
                bulk_in_count=n_bulk_in,
                bulk_out_count=n_bulk_out,
            )
    return None


def find_lstp_interfaces(vid: int | None = None) -> list[LstpInterface]:
    """Enumerate attached LSTP interfaces by descriptor (class/subclass/proto).

    The LSTP interface is identified by its interface descriptor
    (0xFF/0x3F/LSTP_VERSION), which is independent of the USB vendor ID.
    Matching by descriptor is the reliable key for a userspace claim. Pass
    *vid* to constrain the search to a single vendor.
    """
    kwargs: dict = {"find_all": True}
    if vid is not None:
        kwargs["idVendor"] = vid
    devs = usb.core.find(**kwargs)
    if devs is None:
        return []
    found: list[LstpInterface] = []
    for dev in devs:
        match = _match_lstp_interface(dev)
        if match is not None:
            found.append(match)
    return found


class HostUsbTransport:
    """Userspace libusb transport for one LSTP interface.

    Lifecycle (mutually exclusive with the kernel driver):
      open()  -> detach kernel ``lstp`` driver if bound, claim the interface
      close() -> release the interface, reattach the kernel driver

    Use as a context manager, or via the ``wire_transport`` fixture.
    """

    def __init__(self, intf: LstpInterface, *, reattach_on_close: bool = True):
        self._intf = intf
        self._dev = intf.device
        self._reattach = reattach_on_close
        self._detached = False
        self._claimed = False

        maxp_out = intf.ep_out.wMaxPacketSize
        maxp_in = intf.ep_in.wMaxPacketSize
        self.bulk_tx_size = min(maxp_out, proto.USB_EP_MAX_SIZE)
        self.bulk_rx_size = min(maxp_in, proto.USB_EP_MAX_SIZE)

    # ------------------------- device identity -------------------------

    @property
    def vendor_id(self) -> int:
        return int(self._dev.idVendor)

    @property
    def product_id(self) -> int:
        return int(self._dev.idProduct)

    @property
    def bcd_device(self) -> int:
        """Device release number (bcdDevice) -- firmware/revision trace."""
        return int(self._dev.bcdDevice)

    @property
    def intf_class(self) -> int:
        """bInterfaceClass of the claimed LSTP interface."""
        return int(self._intf.intf_class)

    @property
    def intf_subclass(self) -> int:
        """bInterfaceSubClass of the claimed LSTP interface."""
        return int(self._intf.intf_subclass)

    @property
    def intf_protocol(self) -> int:
        """bInterfaceProtocol of the claimed LSTP interface (== LSTP_VERSION)."""
        return int(self._intf.intf_protocol)

    @property
    def bulk_in_count(self) -> int:
        """Number of bulk-IN endpoints on the claimed LSTP interface."""
        return int(self._intf.bulk_in_count)

    @property
    def bulk_out_count(self) -> int:
        """Number of bulk-OUT endpoints on the claimed LSTP interface."""
        return int(self._intf.bulk_out_count)

    # ------------------------- lifecycle -------------------------

    def open(self) -> HostUsbTransport:
        dev, num = self._dev, self._intf.intf_number
        try:
            if dev.is_kernel_driver_active(num):
                dev.detach_kernel_driver(num)
                self._detached = True
        except (usb.core.USBError, NotImplementedError):
            # Some platforms/backends don't support the query; proceed and
            # let claim_interface surface a real conflict.
            pass
        try:
            usb.util.claim_interface(dev, num)
            self._claimed = True
        except usb.core.USBError as e:
            self._restore_kernel_driver()
            raise TransportError(f"failed to claim LSTP interface {num}: {e}") from e

        if self.bulk_tx_size < proto.USB_EP_MIN_SIZE or self.bulk_rx_size < proto.USB_EP_MIN_SIZE:
            self.close()
            raise TransportError(
                f"invalid endpoint sizes (tx={self.bulk_tx_size}, "
                f"rx={self.bulk_rx_size}, min={proto.USB_EP_MIN_SIZE})"
            )

        # Detaching an active kernel driver can leave the endpoint in a
        # transient state (a stale/partial IN frame buffered, or the device
        # briefly not ready). A blocking drain both flushes any queued frames
        # and gives the interface time to settle, so the *first* request reads
        # its own response instead of desyncing the whole session.
        self.drain(timeout_ms=proto.USB_OPEN_SETTLE_MS)
        return self

    def close(self) -> None:
        if self._claimed:
            try:
                usb.util.release_interface(self._dev, self._intf.intf_number)
            except usb.core.USBError:
                pass
            self._claimed = False
        self._restore_kernel_driver()
        usb.util.dispose_resources(self._dev)

    def _restore_kernel_driver(self) -> None:
        if self._detached and self._reattach:
            try:
                self._dev.attach_kernel_driver(self._intf.intf_number)
            except (usb.core.USBError, NotImplementedError):
                pass
            self._detached = False

    def reset_and_reclaim(self) -> HostUsbTransport:
        """Issue a USB port reset and re-claim the *same* LSTP interface.

        A port reset re-enumerates the device: the current handle, endpoints
        and interface claim are invalidated, and the kernel typically re-binds
        the ``lstp`` driver. We remember the device's physical location
        (bus + port chain) and vid/pid, perform the reset, then wait for the
        LSTP interface to reappear, re-find *that same* device by descriptor,
        and re-open it -- refreshing every handle in place so a session-scoped
        transport keeps working for later tests.

        Raises :class:`TransportError` if the interface does not come back
        within :data:`USB_RESET_REENUM_MS`.
        """
        dev = self._dev
        vid, pid = int(dev.idVendor), int(dev.idProduct)
        key = _device_key(dev)

        # Drop our claim first; the reset invalidates it regardless. Do not
        # reattach the kernel driver -- the reset re-binds it on its own, and
        # we are about to re-detach anyway.
        if self._claimed:
            try:
                usb.util.release_interface(dev, self._intf.intf_number)
            except usb.core.USBError:
                pass
            self._claimed = False
        try:
            dev.reset()
        except usb.core.USBError as e:
            raise TransportError(f"USB reset failed: {e}") from e
        usb.util.dispose_resources(dev)
        # The reset re-enumerates the port; the old detach state no longer
        # applies to the fresh device handle we are about to acquire.
        self._detached = False

        return self._await_reenum_and_open(vid, pid, key, what="USB reset")

    def _matches(self, cand: LstpInterface, key: tuple | None, pid: int) -> bool:
        """Is *cand* the same physical LSTP device we were bound to?"""
        if key is not None:
            return _device_key(cand.device) == key
        return int(cand.device.idProduct) == pid

    def _await_reenum_and_open(
        self, vid: int, pid: int, key: tuple | None, *, what: str
    ) -> HostUsbTransport:
        """Wait for the LSTP interface to reappear, re-find it and re-open.

        Refreshes every handle in place so a session-scoped transport keeps
        working. Raises :class:`TransportError` if the interface does not come
        back within :data:`USB_RESET_REENUM_MS`.
        """
        deadline = time.monotonic() + proto.USB_RESET_REENUM_MS / 1000.0
        intf: LstpInterface | None = None
        while time.monotonic() < deadline:
            for cand in find_lstp_interfaces(vid):
                if self._matches(cand, key, pid):
                    intf = cand
                    break
            if intf is not None:
                break
            time.sleep(0.1)
        if intf is None:
            raise TransportError(
                "LSTP interface did not re-enumerate within "
                f"{proto.USB_RESET_REENUM_MS} ms after {what}"
            )

        self._intf = intf
        self._dev = intf.device
        self.bulk_tx_size = min(intf.ep_out.wMaxPacketSize, proto.USB_EP_MAX_SIZE)
        self.bulk_rx_size = min(intf.ep_in.wMaxPacketSize, proto.USB_EP_MAX_SIZE)
        return self.open()

    def _await_disappear(
        self, vid: int, key: tuple | None, pid: int, *, timeout_ms: int = 2000
    ) -> None:
        """Wait until the bound device drops off the bus (best-effort).

        A device-initiated reset (SADD 8.9) removes the device ~10 ms after it
        acks, so we watch for the gap before scanning for its return -- without
        this we could re-find the *pre-reset* instance. If no gap is observed
        within *timeout_ms* we proceed anyway (the reset may have been faster
        than the poll).
        """
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            if not any(self._matches(c, key, pid) for c in find_lstp_interfaces(vid)):
                return
            time.sleep(0.05)

    def device_reset_and_reclaim(self, mmio_ch_id: int, *, offset: int = 0) -> int:
        """SADD 8.9: fire an in-band DEVICE RESET and re-claim after re-enum.

        Sends the zero-length-data MMIO WRITE reset command on *mmio_ch_id*
        (see :func:`ops.mmio.request_device_reset`; the mandatory 4-byte offset
        with no data, LSTP header length = 4), reads the header-only ack, then
        waits for the device to drop and re-enumerate on its own and re-opens
        the same LSTP interface in place. Unlike :meth:`reset_and_reclaim` the
        reset is device-initiated (a whole-tree re-enumeration), not a host port
        reset. Returns the ack status.
        """
        from ops import mmio

        dev = self._dev
        vid, pid = int(dev.idVendor), int(dev.idProduct)
        key = _device_key(dev)
        status, _ = self.request(
            mmio_ch_id, mmio.MmioCmd.WRITE, mmio.pack_write_req(offset, b""), raise_on_error=False
        )
        # If the device rejects the reset (e.g. LSTP_NOT_SUPP on firmware that
        # does not implement SADD 8.9), it will NOT reset: the current handle
        # stays valid, so there is nothing to drop or reclaim -- return early.
        if status != proto.Status.SUCCESS:
            return status
        # Drop our claim/handle; the imminent reset invalidates them anyway.
        if self._claimed:
            try:
                usb.util.release_interface(dev, self._intf.intf_number)
            except usb.core.USBError:
                pass
            self._claimed = False
        usb.util.dispose_resources(dev)
        self._detached = False
        self._await_disappear(vid, key, pid)
        self._await_reenum_and_open(vid, pid, key, what="device reset")
        return status

    def __enter__(self) -> HostUsbTransport:
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------- raw I/O -------------------------

    def send_raw(self, frame: bytes, *, timeout_ms: int = proto.USB_REQUEST_TIMEOUT_MS) -> int:
        """Write an arbitrary frame to bulk-OUT. Returns bytes written."""
        try:
            return self._dev.write(self._intf.ep_out.bEndpointAddress, frame, timeout_ms)
        except usb.core.USBError as e:
            raise TransportError(f"bulk-OUT write failed: {e}") from e

    def recv_raw(self, *, timeout_ms: int = proto.USB_RESPONSE_TIMEOUT_MS) -> bytes:
        """Read one packet from bulk-IN (up to the RX max packet size)."""
        try:
            data = self._dev.read(self._intf.ep_in.bEndpointAddress, self.bulk_rx_size, timeout_ms)
        except usb.core.USBError as e:
            raise TransportError(f"bulk-IN read failed: {e}") from e
        return bytes(data)

    def try_recv_raw(self, *, timeout_ms: int) -> bytes | None:
        """Like :meth:`recv_raw` but return None on a bulk-IN timeout.

        Non-timeout USB errors still raise :class:`TransportError`. Used by the
        unsolicited-event readers, where "nothing arrived in the window" is a
        normal outcome rather than a failure.
        """
        try:
            data = self._dev.read(self._intf.ep_in.bEndpointAddress, self.bulk_rx_size, timeout_ms)
        except usb.core.USBError as e:
            if _is_timeout(e):
                return None
            raise TransportError(f"bulk-IN read failed: {e}") from e
        return bytes(data)

    def drain(self, *, timeout_ms: int = 20, max_frames: int = 64) -> int:
        """Discard any buffered bulk-IN frames. Returns how many were drained.

        Call before a request/response exchange when unsolicited traffic (e.g.
        GPIO IRQ events) may be sitting in the pipe, so :meth:`request` reads a
        response rather than a stray event.
        """
        drained = 0
        while drained < max_frames and self.try_recv_raw(timeout_ms=timeout_ms) is not None:
            drained += 1
        return drained

    # ------------------------- request/response -------------------------

    def request(
        self,
        ch_id: int,
        cmd: int,
        payload: bytes = b"",
        *,
        raise_on_error: bool = True,
        timeout_ms: int = proto.USB_RESPONSE_TIMEOUT_MS,
    ) -> tuple[int, bytes]:
        """One request/response exchange.

        Returns ``(status, resp_payload)``. When *raise_on_error* is set
        (default), a non-SUCCESS status raises :class:`LstpStatusError`
        (which carries the mapped negative errno).
        """
        self.send_raw(proto.build_request(ch_id, cmd, payload))
        resp = self.recv_raw(timeout_ms=timeout_ms)
        hdr = proto.parse_header(resp)

        if not hdr.is_response:
            raise proto.LstpProtocolError(
                f"ch_{ch_id}: expected response (bit 7 set), got raw 0x{hdr.raw:02x}"
            )
        status = hdr.code
        body = resp[proto.HEADER_SIZE : proto.HEADER_SIZE + hdr.length]
        if len(body) < hdr.length:
            raise proto.LstpProtocolError(
                f"ch_{ch_id}: truncated response: header length {hdr.length}, "
                f"got {len(body)} payload bytes"
            )
        if raise_on_error and status != proto.Status.SUCCESS:
            raise proto.LstpStatusError(status, ch_id, proto.get_bit_0_6(cmd))
        return status, body

    # ------------------------- unsolicited events -------------------------

    def read_unsolicited(
        self,
        *,
        ch_id: int | None = None,
        cmd: int | None = None,
        timeout_ms: int = proto.USB_RESPONSE_TIMEOUT_MS,
        poll_ms: int = 50,
    ) -> tuple[proto.LstpHeader, bytes] | None:
        """Wait for one unsolicited *request* frame (device->host, bit 7 = 0).

        Returns ``(header, payload)`` for the first frame matching *ch_id* /
        *cmd* (either may be None to accept any), or None if none arrives within
        *timeout_ms*. Response frames and non-matching requests are skipped.

        Used for device-initiated traffic such as GPIO IRQ events, which are
        modelled on the wire as unsolicited requests.
        """
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return None
            frame = self.try_recv_raw(timeout_ms=min(poll_ms, remaining_ms))
            if frame is None:
                continue
            hdr = proto.parse_header(frame)
            if hdr.is_response:
                continue
            if ch_id is not None and hdr.ch_id != ch_id:
                continue
            if cmd is not None and hdr.code != cmd:
                continue
            body = frame[proto.HEADER_SIZE : proto.HEADER_SIZE + hdr.length]
            if len(body) < hdr.length:
                raise proto.LstpProtocolError(
                    f"ch_{hdr.ch_id}: truncated unsolicited frame: header length "
                    f"{hdr.length}, got {len(body)} payload bytes"
                )
            return hdr, body
