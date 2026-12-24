# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines: L3 machine files and their SoC helpers.

Pure Python data and helpers over `pyqemu.ir`: importing a module here
imports no extension and no QEMU code.  ``catalogue.toml`` beside this
package pins the SVD/DTS inputs (D22); the inputs themselves live in a
cache outside the QEMU tree.
"""
