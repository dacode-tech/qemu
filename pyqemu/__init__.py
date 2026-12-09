# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu: Python coordinator for QEMU machines.

This package is the pure-Python side of pyqemu.  It never imports the
Cython extension ``qemu._qemu_<target>``: that module runs QEMU's
constructors when loaded (the call_rcu thread, atfork handlers) and is
single-shot per process, so it must only ever be loaded inside a machine
subprocess.

Each machine runs in its own process (D1); see `pyqemu.process`.  The
API is provisional: ports and links (E8, D6) and machine definitions
(E5, D18-D20) are not part of it yet.
"""

from .process import (
    CommandError,
    ExtensionLoadedError,
    LaunchError,
    MachineError,
    MachineExited,
    MachineProcess,
)

__all__ = (
    'CommandError',
    'ExtensionLoadedError',
    'LaunchError',
    'MachineError',
    'MachineExited',
    'MachineProcess',
)
