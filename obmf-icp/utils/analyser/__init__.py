# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A logic analyser on the bench, as the tests use one.

Three layers, each testable on its own:

* ``waveform.py``  samples and the edges in them.  Pure data.
* ``decode.py``    what is on a bus or a line: I2C transfers, the UART bit time.  Pure functions of
                   a ``Waveform``, tested with waveforms the unit tests draw.
* ``sigrok.py``    gets a ``Waveform`` out of any analyser that sigrok-cli supports.
* ``equipment.py`` the ``PadMonitor``, ``LineAnalyser`` and ``I2cAnalyser`` of
                   ``utils/stimulus.py``, built from the layers above.

The tests never see sigrok: they ask the bench for ``pad_monitor`` or ``i2c_analyser``.  Which
analyser, which channel is wired to which pin and how fast to sample is the ``analyser:`` section
of the device config.
"""
