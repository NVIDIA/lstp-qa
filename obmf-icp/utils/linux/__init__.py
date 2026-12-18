# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a driver run can see of the Linux host: sysfs, the kernel log and usbmon.

Each module here is a thin, tested view of one standard Linux interface.  None of them knows
OBMF-ICP messages; ``utils/driver.py`` builds the OBMF-ICP view on top.
"""
