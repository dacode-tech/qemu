# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu: Python coordinator for QEMU machines.

This package is the pure-Python side of pyqemu.  It never imports the
Cython extension ``qemu._qemu_<target>``: that module runs QEMU's
constructors when loaded (the call_rcu thread, atfork handlers) and is
single-shot per process, so it must only ever be loaded inside a machine
subprocess.

Each machine runs in its own process (D1); see `pyqemu.process`.  Its
QMP events are a `QMPEvents` object, ``machine.events`` (U317).  The
link protocol between instances (E8, D6 R2) is the subpackage
`pyqemu.link`; it is imported explicitly and needs the protobuf runtime
(D33).  `RTCPolicy` (`pyqemu.rtc`, U48, D5) is the composition's RTC
policy, the ``rtc=`` option of ``pyqemu.board.Machine.spawn``, and
`SyncPolicy` (`pyqemu.sync`, U47, D5) its synchronization policy, the
``sync=`` option of the link ``Coordinator`` and of ``Machine.spawn``.
The launcher CLI for a target script is `pyqemu.cli` (U445, D82):
``python -m pyqemu <target.py> [args]`` sets the build environment and
runs the script, which uses the high-level API itself.
The API is provisional: machine definitions (E5, D18-D20) are not part
of it yet.
"""

from .process import (
    CommandError,
    ExtensionLoadedError,
    LaunchError,
    MachineError,
    MachineExited,
    MachineProcess,
    QMPEvents,
)
from .rtc import RTCPolicy
from .sync import SyncPolicy

__all__ = (
    'CommandError',
    'ExtensionLoadedError',
    'LaunchError',
    'MachineError',
    'MachineExited',
    'MachineProcess',
    'QMPEvents',
    'RTCPolicy',
    'SyncPolicy',
)
