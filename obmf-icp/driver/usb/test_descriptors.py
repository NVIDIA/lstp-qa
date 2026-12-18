# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Driver run: how the driver uses the USB descriptors.  No tests yet, on purpose.

The inventory has no Host requirement about descriptors, so there is no TS-DRV case to
implement.  Candidates to decide on before any test is written here (each needs a requirement
first):

* the driver binds on the class triple 0xEF / 0x09 / 0x01 (device requirement USB-001);
* the driver never sends a message longer than wMaxWrTransferSize, and reads Bulk IN with a
  buffer of wMaxRdTransferSize (USB-011);
* the driver binds one instance for each node interface (USB-039);
* the driver checks the Interrupt IN length against the header Size (USB class spec 6.1 item 4);
* the driver accepts a Bulk IN message ended by a zero-length packet (USB-015).
"""
