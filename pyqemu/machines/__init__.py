# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines: L3 machine files and their SoC helpers.

Pure Python data and helpers over `pyqemu.ir`: importing a module here
imports no extension and no QEMU code.  ``catalogue.toml`` beside this
package pins the SVD/DTS inputs (D22); the inputs themselves live in a
cache outside the QEMU tree.

Layering (D79): a SoC file holds the SoC constructor
(`pyqemu.machines.stm32mp157.soc_ir`), a board file imports it and
provides the board constructor (`pyqemu.machines.stm32mp157c_dk2`:
``machine_ir``/``prepare_machine`` and ``construct``, which returns the
live board with its load targets, `pyqemu.firmware`), and the
high-level runtime script assembles boards and loads firmware.
"""
