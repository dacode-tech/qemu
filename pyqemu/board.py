# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.board: machines built in Python (U17, U18).

The public high level over the low-level extension ``qemu._qemu_<target>``
(D8, D11; .agents/knowledge/patterns/high-level-api.md): `Machine`, `CPU`,
`Memory`/`Region`, and `Device`, `Bus`, `Clock` with their wiring
(`MMIO`, `IRQOut`, `IRQ`).  A machine is a ``pyqemu-board`` (D20, M1) whose
construction hook calls a Python ``build(m)`` once; the extension's
private construction driver runs the hook, this module owns the public
surface and the phases after it.

Two ways to make a machine, one machine per process (D1):

- `Machine.local(target, build, **opts)` builds the machine in this
  process: the test and single-machine path.  It imports the extension
  (lazily, on the call), initializes QEMU and keeps it: the process
  cannot host a second machine, and must not fork afterwards (D23).
- `Machine.spawn(target, "module:function", **opts)` builds it in a
  Python child process that imports ``pyqemu.board`` and the extension
  there, and controls it over QMP: the multi-machine path.  This process
  never imports the extension.

Importing this module imports no extension, so ``import pyqemu`` and the
coordinator stay extension-free.

Ownership (high-level-api.md section 3): every QOM reference a wrapper
holds is a low-level ``ObjectHandle``; a wrapper exposes it as
``.handle`` with the canonical QOM ``.path``.  The machine keeps a weak
registry of the wrappers it made; `Machine.close` releases them, newest
first, then its own reference, then calls ``qemu_cleanup()`` once.  A
closed wrapper raises ValueError.  Nothing here touches QEMU from a
``__del__``.  All calls run on the thread that called `Machine.local`,
which holds the BQL from ``qemu_init()`` on; `Machine.run` hands it to
the main loop and returns on shutdown.

Errors (section 4), in the process that builds the machine: a QEMU
``Error`` is the extension's ``QEMUError`` or one of its subclasses,
``UnknownPropertyError`` (also a KeyError) for a property an object
does not have, ``RealizeError`` (``.typename``, ``.path``) for a failed
realize and ``MemoryAccessError`` (``.addr``, ``.size``, ``.result``)
for a failed memory transaction; a failing ``build`` is its
``ConstructionError`` with the build's exception as ``__cause__``, and
so is a component that fails to be instantiated inside the hook even
if build catches it (D26); a call in the wrong phase or thread, on a
closed machine or a second machine in the process is RuntimeError, and
so is any QOM call through a low-level handle after `Machine.close`
(``qemu_cleanup()``); a bad argument is TypeError, ValueError or
KeyError, raised before QEMU is called.

Two ConstructionError classes exist, deliberately, one on each side of
the process boundary (U19): the extension's
``qemu._qemu_<target>.ConstructionError`` (a QEMUError), raised in the
process that built the machine (`Machine.local`, and in a spawned
child) with the live exception as ``__cause__``; and this module's
`ConstructionError` (a ``pyqemu.MachineError``), raised in the
coordinator by `Machine.spawn` with the child's error and cause type
names, exit code and output.  They are not related by inheritance: a
common base would make the extension import ``pyqemu`` or the
coordinator import the extension (D23).  `Machine.spawn` raises
`ConstructionError` only for a failure once ``build`` was called; a
child that fails before (the extension or the build module cannot be
imported, no firmware directory, an option QEMU refuses) is a
``pyqemu.LaunchError``.  A child that exits on its own after its ready
report, whether before the coordinator's QMP connect or while a later
QMP command is running as it shuts down (a guest that shuts the machine
down immediately), is reaped and reported as ``pyqemu.MachineExited``.

CPU clusters (D91 GD6, U490), inside ``build``: `Machine.add_cluster`
makes a QEMU ``cpu-cluster`` (`Cluster`, ``/machine/cluster[<id>]``)
and ``m.add_cpu(typename, cluster=c)`` parents a CPU under it,
unrealized; `Cluster.realize` (or the end of build) realizes the
cluster, then its CPUs.  A cluster groups identical CPUs with one view
of memory: TCG keys translated code on it, so CPUs of different types
(heterogeneous cores in one instance) go into different clusters, and
each cluster is its own inferior on the machine's gdb endpoint.  CPUs
in no cluster keep working as before (one default group).

Debugging (D91, U490): ``gdb=`` on `Machine.local` and `Machine.spawn`
gives the machine a gdb endpoint (QEMU's gdb stub; off by default):
``True`` (TCP on 127.0.0.1, a free port), ``'tcp:HOST:PORT'``,
``'unix:PATH'`` (in a 0700 directory), ``'chardev:NAME'`` (a socket
chardev of the build) or a `GdbEndpoint` (also ``wait=True``: the VM
stays stopped until the debugger continues it, or QMP ``cont``).
Without ``gdb=`` the launcher default applies (``pyqemu --gdb
tcp|unix [--gdb-wait]``, i.e. ``PYQEMU_GDB``/``PYQEMU_GDB_WAIT``;
`gdb_default`), one endpoint per machine.  `Machine.gdb` and
`SpawnedMachine.gdb` report it as a `ChardevInfo`.
`SpawnedMachine.start_gdb(endpoint=None)` starts the stub later over QMP
(HMP `gdbserver`) on a child launched without `gdb=`; the intended way
under a launcher `--gdb` default is to pass `gdb=False` at launch and
call `start_gdb()` once it runs; `Machine.local` is not extended (its
stub, if any, is fixed by `gdb=` at construction).  One instance is one
endpoint (one stub per process); a gdb stop stops that instance only,
all its CPUs
(all-stop), and in lockstep its peers wait at the barrier.
The endpoint is unauthenticated and equivalent to the monitor; under
TCG it gives code execution in the QEMU process: it binds loopback
unless ``allow_remote=True``.  Gdb memory reads reach device models on
the main loop with ``attrs.debug`` set (a Python peripheral should not
pop a FIFO on one).

Machine properties are read freely; only the `WRITABLE_PROPS`
allowlist is written, through ``props=`` before the hook (D27).

The guest RTC (U48, D5) follows a `pyqemu.rtc.RTCPolicy` given as
``rtc=``, re-exported here: by default the emulated timeline
(``-rtc base=<start>,clock=vm`` from a host UTC time captured once per
policy), or explicitly the host clock.  `Machine.spawn` resolves the
policy in the coordinator, so every peer launched with one policy object
starts from the identical explicit base; `Machine.rtc` and
`SpawnedMachine.rtc` report it.  A machine reset keeps the RTC on its
timeline; a new machine with the same policy starts it again at
``epoch + offset_s``.

Synchronization (U47, D5): ``icount=`` passes a ``-icount`` argument.
`Machine.spawn` with ``link=`` (a ``pyqemu.link.Coordinator``) and
``peer_id=`` connects the child to the coordinator over a socketpair
(its link session runs beside QMP); with a ``clock_synchronized``
`pyqemu.sync.SyncPolicy` (``sync=``, by default the coordinator's) the
peer runs in lockstep: the launch is checked first (the peer is
declared, ``-icount shift=N,sleep=off`` with a fixed N, by default from
the declared core clock), the child attaches the virtual-clock hook
before the VM starts, so no instruction runs before the first GRANT,
and its link DOWN stops the machine.  The policy's ``rtc`` is the
default ``rtc=``.  See virtual-clock-hook.md section 6.  With a
``performance`` policy (U46) there is no barrier: the child keeps its
own pacing (``icount=`` checked by `pyqemu.sync.icount_pacing`), stamps
its link frames with its virtual time, sends advisory CLOCK heartbeats
that the coordinator turns into a measured pace, and a link DOWN only
detaches it.

Devices (U18), inside ``build``: ``Device(typename, **props)`` creates
an unrealized device of this process's machine, `Machine.attach`
parents and realizes it (a failed realize is fatal, D26),
``dev.mmio[n].map``, ``dev.irq_out[n].connect(dev2.gpio_in(i))`` and
``dev.clock_in(name).connect(m.clock(name, hz))`` wire it, and
`Device.destroy` removes it again before machine-ready.  `Machine.sysbus`
and `Device.bus` are the buses.  Device properties are written before
realize only, checked before QEMU is called.

Python peripherals (U27, U28), inside ``build``: `Machine.add_peripheral`
binds an instance of a `Peripheral` subclass (pyqemu.peripheral,
re-exported here) to a ``pyqemu-peripheral`` sysbus device, attaches it
and returns its `Device`; the device's realize calls the instance's
``realize``, guest accesses to its `MMIORegion` regions its
``read``/``write``, resets its ``reset``, and `Device.destroy` or
`Machine.close` its ``unrealize``.  ``dev.mmio[n].map(addr,
container=region)`` maps any sysbus MMIO region into a container
`Region` instead of the system memory, and ``dev.mmio[n].unmap()``
removes a mapping the wrapper made.  Inside a peripheral callback, every
call of this module that would reach QEMU raises RuntimeError first
(U29).  A peripheral's ``IRQ_OUTPUTS`` are the device's ``irq_out``
(U217, D44), wired like any sysbus device's
(``dev.irq_out[0].connect(...)``); its ``LINK_PORTS`` are served on the
link of a spawned child (`Machine.spawn` with ``link=``): see
pyqemu.peripheral.

Register blocks (U257), inside ``build``: `Machine.add_register_block`
hosts the register block of an ``svd_stub`` device (a `pyqemu.ir`
`RegisterBlock`) in the generic ``pyqemu-regblock`` sysbus device, from
a construction-time descriptor (`pyqemu.regblock`); its guest accesses
run QEMU's Register API in C, without Python.

Address-space views and link properties (D65), inside ``build``:
`Machine.add_view` adds a `View`, an unmapped root container with an
AddressSpace of its own, optionally over the system memory at a low
priority; a view is accepted wherever ``container=`` is, and
``View.read``/``write`` (and `Memory.read`/``write``) take explicit
transaction attributes (``attrs=Attrs(...)``).  A link property of a CPU
or device takes a `Region`, `View` or `Device` before realize, e.g. a
CPU's ``memory`` and ``secure-memory``.  The primitives are generic: the
same serve TrustZone secure/non-secure views, x86 SMM or an M-profile
memory link.

Firmware loading (D68, D79, U442), inside ``build``: `Machine.load`
(and its shortcuts `View.load`, `Memory.load`) loads a raw blob (at an
address, from a byte offset of the file) or an ELF image (each segment
at its physical address plus ``load_address_offset``) into the system
memory or a view as QEMU's ROM blobs: written at machine-ready and
again at every system reset.  It is the primitive of the board and media
loaders of the high-level runtime script (D79); the machine IR has no
firmware lowering.

CAN (D77 O12, U425), inside ``build``: `Machine.add_can_bus` makes a
QEMU ``can-bus`` (`CanBus`, ``/objects/<name>``), which a CAN
controller's ``canbus`` link property takes; `Machine.add_can_host`
bridges a bus to a host SocketCAN interface (`CanHost`, QEMU's
``can-host-socketcan``; Linux only, the interface checked before QEMU
is called).  Both are user-creatable objects of this machine: the
wrappers hold one reference each, ``/objects`` the other until
`Machine.close` (``qemu_cleanup()``), which also closes the host
interface.  No Python runs on the frame path.

Console transport (D80, console option A; U443), inside ``build``:
`Machine.add_chardev` makes a QEMU chardev (`Chardev`,
``/chardevs/<name>``) through QMP ``chardev-add``'s own path: a
``file`` (log capture), a ``pty`` or a ``socket`` server (Unix or TCP)
that runs on its own beside the machine, for an external terminal to
attach to.  A UART's ``chardev`` property takes it.  `Chardev.info` (a
`ChardevInfo`: the pty device, the socket path or TCP port) tells the
script where; a spawned machine's are `SpawnedMachine.chardevs`, from
``query-chardev``.  ``/chardevs`` keeps them until `Machine.close`.
These are primitives: a terminal UI (tmux, an own TUI, a GUI) is a
later layer over them (D80).

Network backends (D92 Q7, N3; U492), inside ``build``:
`Machine.add_netdev` makes a QEMU netdev (`Netdev`) through QMP
``netdev_add``'s own path: ``tap``, ``bridge``, ``stream``, ``dgram``,
``socket``, ``hubport``, ``x-pyqemu-link`` (a ``--enable-pyqemu-link``
build) and, only with ``slirp=True``, ``user``.  A NIC's ``netdev``
property takes it.  The net layer keeps it until `Machine.close`
(``qemu_cleanup()``); a NIC built without one has no peer (QEMU warns
``nic ... has no peer``) and drops what it sends.  Host exposure is
the backend's own (``docs/system/security.rst``).

Boot media (D81, D86; U444), inside ``build``: `Machine.add_drive`
opens a qcow2 or raw image as a block node (`Drive`) through QMP
``blockdev-add``'s own path; a device's ``drive`` property takes it
(an ``sd-card`` on an SD host's ``sd-bus``), and `Drive.read`/
`Drive.write` reach the same node from Python while the machine is not
running.  Guest writes persist in the image unless ``snapshot=True``
(a fresh run over a temporary, already unlinked qcow2 overlay).  The
monitor keeps the node until `Machine.close` (``qemu_cleanup()``
closes every block node).  The in-house image API (D86) creates and
writes images with QEMU's own block layer, no external tool:
`Machine.create_image` (qcow2/raw of a size, or a qcow2 overlay of a
backing image) and `Machine.open_image` (an `Image`: read, write,
flush, allocation, close), in the hook or on a ready machine that is
not running; `pyqemu.media` generates boot media with them.
"""

import datetime
import importlib
import importlib.util
import ipaddress
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from typing import (Any, Callable, Dict, List, NamedTuple, Optional,
                    Sequence)

from qemu.qmp import ExecuteError

from .peripheral import (
    MAX_GPIO_INPUTS,
    MAX_IRQ_OUTPUTS,
    MAX_LINK_PORTS,
    MAX_REGIONS,
    PORT_QUEUE_MAX,
    MEMTX_ACCESS_ERROR,
    MEMTX_DECODE_ERROR,
    MEMTX_ERROR,
    MEMTX_OK,
    AccessSize,
    Attrs,
    Endian,
    LinkPort,
    MMIORegion,
    Peripheral,
    PeripheralAccessDenied,
    PeripheralAccessError,
    PeripheralBusError,
    PeripheralDecodeError,
    PeripheralHandle,
    ResetType,
    _clocks,
    _gpio_inputs,
    _irq_outputs,
    _link_ports,
    _regions,
    _sync_regions,
)
from .process import (
    EXIT_WITH_PARENT,
    CommandError,
    ExtensionLoadedError,
    LaunchError,
    MachineError,
    MachineExited,
    QMPEvents,
    loaded_extensions,
    # the async QMP client path shared with MachineProcess (U101, U312)
    _close_qmp_link,
    _LoopThread,
    _qmp_connect,
    _qmp_execute,
    _QMPClient,
    _refuse_on_loop_thread,
    _Timeout,
)
from .ir import netdev_json, netdev_problem, valid_can_ifname
from .regblock import RegBlockDescriptor
from .regblock import RegisterHooks as _RegisterHooks
from .regblock import descriptor as _regblock_descriptor
from .rtc import RTCPolicy, struct_tm_to_datetime
from .shared import PAGE_SIZE, SharedMemory, SharedWindow
from .sync import SyncPolicy, check_icount, icount_pacing

__all__ = ('CPU', 'IRQ', 'MMIO', 'Bus', 'CanBus', 'CanHost', 'Chardev',
           'ChardevInfo', 'Clock', 'Cluster', 'ConstructionError',
           'GDB_ENV', 'GDB_WAIT_ENV', 'GdbEndpoint', 'MAX_CLUSTERS',
           'gdb_default',
           'Device', 'Drive', 'Image', 'IRQOut', 'LoadedImage', 'Machine',
           'Netdev',
           'Memory', 'Region',
           'RTCPolicy', 'SharedMemory', 'SharedWindow', 'SpawnedMachine',
           'SyncPolicy', 'View',
           # Python peripherals (U27, U217, U300), from pyqemu.peripheral
           'MAX_GPIO_INPUTS', 'MAX_IRQ_OUTPUTS', 'MAX_LINK_PORTS',
           'MAX_REGIONS',
           'PORT_QUEUE_MAX',
           'MEMTX_ACCESS_ERROR', 'MEMTX_DECODE_ERROR',
           'MEMTX_ERROR', 'MEMTX_OK', 'AccessSize', 'Attrs', 'Endian',
           'LinkPort', 'MMIORegion', 'Peripheral', 'PeripheralAccessDenied',
           'PeripheralAccessError', 'PeripheralBusError',
           'PeripheralDecodeError', 'PeripheralHandle', 'ResetType')

_TARGET = re.compile(r'[a-z0-9_]+$')
_NAME = re.compile(r'[A-Za-z0-9_.-]+$')
# a QOM /objects id (qemu/id.h id_wellformed())
_OBJECT_ID = re.compile(r'[A-Za-z][A-Za-z0-9_.-]*\Z')
_SOCKETCAN_TYPE = 'can-host-socketcan'
# D80: the chardev kinds Machine.add_chardev makes (QAPI ChardevBackend
# types), and the id of a spawned child's own QMP chardev, which
# SpawnedMachine.chardevs leaves out
_CHARDEV_KINDS = ('file', 'pty', 'socket')
_QMP_CHARDEV = 'pyqemu-qmp'
# D81: the image formats Machine.add_drive opens, the longest block node
# name QEMU takes (block.c bdrv_assign_node_name(): 31 characters) and
# the most bytes one Drive.read/write moves
_DRIVE_FORMATS = ('qcow2', 'raw')
_NODE_NAME_MAX = 31
_DRIVE_IO_LIMIT = 64 << 20
_UINT64_MAX = (1 << 64) - 1
# D86: the node names of Machine.open_image (a per-machine counter); the
# prefix is reserved, add_drive refuses it
_IMAGE_PREFIX = 'pyqemu-image.'
_IMAGE_NODE = _IMAGE_PREFIX + '{}'
_CAN_BUS_TYPE = 'can-bus'
# D91 GD6: QEMU's CPU cluster (hw/cpu/cluster.h) and its id limit
# (MAX_CLUSTERS: TCG keeps the id in an 8-bit cflags field, all-ones
# meaning "no cluster")
_CLUSTER_TYPE = 'cpu-cluster'
MAX_CLUSTERS = 255
_BUILD_REF = re.compile(r'[A-Za-z_][\w.]*:[A-Za-z_]\w*$')
_LOCAL_OPTS = ('datadir', 'ram_size', 'props', 'rtc', 'icount', 'cpus',
               'tcg_thread', 'gdb')
_SPAWN_OPTS = _LOCAL_OPTS + ('build_args', 'pythonpath', 'launch_timeout',
                             'shutdown_timeout', 'sync', 'link', 'peer_id',
                             'shared_memory')
# Seconds to let a child that failed the QMP connect or a QMP command
# finish exiting before it is classified as an exit rather than a QMP
# failure.  A child that sent its ready report and then shut down is
# running qemu_cleanup(), not a full boot; this is the same one-second
# grace MachineProcess uses for a broken QMP link.  It stays short so a
# genuinely unresponsive child is reported quickly.
_EXIT_GRACE = 1.0
_UINT64_MASK = (1 << 64) - 1
# How many QMP events a spawned machine's QMPEvents buffer keeps
# (SpawnedMachine.events, U317); when full the oldest is dropped and
# counted (MachineProcess's default max_events).  The bound keeps the
# QMP stream drained without an unbounded backlog.
_SPAWN_MAX_EVENTS = 1024
# object_property_add_str() says "string", the qdev string property "str"
_STR_TYPES = ('str', 'string')
_INT_TYPES = ('int', 'int8', 'int16', 'int32', 'int64')
# qdev's "usize" is a host size_t (hw/core/qdev-properties.c)
_UINT_TYPES = ('uint8', 'uint16', 'uint32', 'uint64', 'size', 'usize')
# RAM granularity: -m rounds up to 8 KiB (hw/core/machine.c)
_RAM_SIZE_ALIGN = 8192
# pyqemu's own base granularity of add_ram/add_rom (and IR ram/rom
# nodes); not the target page size, which is 1 KiB to 16 KiB or
# variable by target.  A size need not be a multiple: QEMU rounds the
# RAMBlock up to max(host page, TARGET_PAGE_SIZE) and the region keeps
# the exact size.  A target page the region covers only partly is
# dispatched as a subpage: the tail page of such a size, and also the
# first page when a 4 KiB-aligned base is not aligned to an 8 KiB or
# 16 KiB target page.  TCG executes code from a subpage one instruction
# per TB (get_page_addr_code_hostp() returns -1 for it).
_REGION_ALIGN = 4096
_UINT64 = (1 << 64) - 1
# D67: pyqemu-board's MachineClass has max_cpus = 512 and default_cpus = 1
# (pyqemu/qemu/pyqemu-board.c).  cpus=N is emitted as -smp cpus=N,maxcpus=N
# (no separate max_cpus option; CPU hotplug is deferred) and add_cpu()
# checks against the machine's smp.max_cpus.
_SMP_MAX_CPUS = 512
_SMP_DEFAULT_CPUS = 1
# D27: the machine QOM properties that props= may write, with their
# Python type.  Each setter only stores a field (hw/core/machine.c) that
# is read later for a madvise() hint, the FDT phandle numbering or the
# migration stream; none loads a file or can exit the process.  Every
# other property, notably the string ones that name files or trigger
# work at machine-done (dumpdtb exits when the machine has no FDT;
# kernel, initrd, dtb, firmware, append load files), is refused.
WRITABLE_PROPS: Dict[str, type] = {
    'dump-guest-core': bool,
    'mem-merge': bool,
    'phandle-start': int,
    'suppress-vmdesc': bool,
}


def _module_name(target: str) -> str:
    if not isinstance(target, str) or not _TARGET.match(target):
        raise ValueError(f'invalid target {target!r}; e.g. "arm"')
    return f'qemu._qemu_{target}'


def _default_datadir(module: str) -> str:
    """<build>/pc-bios next to <build>/pyqemu/qemu/_qemu_<target>.so."""
    try:
        spec = importlib.util.find_spec(module)
    except ImportError:
        spec = None
    if spec is None or not spec.origin:
        raise ValueError(f'cannot find {module}; pass datadir=')
    build = os.path.dirname(os.path.dirname(os.path.dirname(spec.origin)))
    datadir = os.path.join(build, 'pc-bios')
    if not os.path.isdir(datadir):
        raise ValueError(f'no {datadir}; pass datadir=')
    return datadir


def _check_opts(opts: Dict[str, Any], allowed: Sequence[str]) -> None:
    unknown = sorted(set(opts) - set(allowed))
    if unknown:
        raise ValueError(f'unknown option(s) {", ".join(unknown)}; '
                         f'expected {", ".join(allowed)}')


def _check_writable(name: Any, value: Any) -> None:
    """D27: name is in WRITABLE_PROPS and value has its type."""
    if not isinstance(name, str):
        raise TypeError('property names must be strings')
    if name not in WRITABLE_PROPS:
        raise ValueError(f'machine property {name!r} is not writable '
                         f'here; writable: {", ".join(WRITABLE_PROPS)}')
    want = WRITABLE_PROPS[name]
    if want is int and (isinstance(value, bool) or
                        not isinstance(value, int)):
        raise TypeError(f'property {name}: value must be an int')
    if want is bool and not isinstance(value, bool):
        raise TypeError(f'property {name}: value must be a bool')


def _validate_local(module: str, opts: Dict[str, Any],
                    resolve_datadir: bool = True) -> Dict[str, Any]:
    """P1: check the options and build the extra argv, before QEMU."""
    datadir = opts.get('datadir')
    if datadir is None:
        if resolve_datadir:
            datadir = _default_datadir(module)
    elif not isinstance(datadir, str) or not os.path.isdir(datadir):
        raise ValueError(f'datadir {datadir!r} is not a directory')
    args: List[str] = []
    ram_size = opts.get('ram_size')
    if ram_size is not None:
        if isinstance(ram_size, bool) or not isinstance(ram_size, int):
            raise TypeError('ram_size must be an int (bytes)')
        if ram_size <= 0 or ram_size % _RAM_SIZE_ALIGN:
            raise ValueError(f'ram_size must be a positive multiple of '
                             f'{_RAM_SIZE_ALIGN}')
        args += ['-m', f'{ram_size}B']
    props = dict(opts.get('props') or {})
    for name, value in props.items():
        _check_writable(name, value)
    # U48, D5: the emulated-timeline RTC unless a policy says otherwise;
    # a default policy captures the host UTC time here, once
    rtc = opts.get('rtc')
    if rtc is None:
        rtc = RTCPolicy()
    elif not isinstance(rtc, RTCPolicy):
        raise TypeError(f'rtc must be a pyqemu.rtc.RTCPolicy, not '
                        f'{type(rtc).__name__}')
    args += rtc.qemu_args()
    icount = opts.get('icount')
    if icount is not None:
        if not isinstance(icount, str) or not icount:
            raise TypeError('icount must be a non-empty str (the -icount '
                            'argument)')
        args += ['-icount', icount]
    # D67: cpus=N is -smp cpus=N,maxcpus=N (CPU hotplug is deferred, so
    # there is no separate max_cpus option); tcg_thread selects the TCG
    # threading mode, None leaves QEMU's auto default (MTTCG on for Arm
    # when icount is off, RR when icount is on).
    cpus = opts.get('cpus')
    if cpus is not None:
        if isinstance(cpus, bool) or not isinstance(cpus, int):
            raise TypeError('cpus must be an int (-smp cpus=N)')
        if not 1 <= cpus <= _SMP_MAX_CPUS:
            raise ValueError(f'cpus must be in [1, {_SMP_MAX_CPUS}]')
        args += ['-smp', f'cpus={cpus},maxcpus={cpus}']
    tcg_thread = opts.get('tcg_thread')
    if tcg_thread is not None:
        if not isinstance(tcg_thread, str):
            raise TypeError("tcg_thread must be 'single', 'multi' or None")
        if tcg_thread not in ('single', 'multi'):
            raise ValueError("tcg_thread must be 'single' or 'multi'")
        if tcg_thread == 'multi' and icount is not None:
            raise ValueError("tcg_thread='multi' (MTTCG) cannot be used "
                             'with icount (icount disables MTTCG)')
        args += ['-accel', f'tcg,thread={tcg_thread}']
    # D91: the gdb endpoint is not an argv option: QEMU's -gdb exits the
    # process when the stub cannot start (a port in use), so the
    # machine starts it after its construction (Machine._start_gdb)
    gdb = _gdb_endpoint(opts.get('gdb'), 'gdb' in opts)
    if gdb is not None:
        gdb._check_host()  # pylint: disable=protected-access
    return {'datadir': datadir, 'args': args, 'props': props, 'rtc': rtc,
            'icount': icount, 'cpus': cpus, 'tcg_thread': tcg_thread,
            'gdb': gdb}


def _check_can_ifname(ifname: Any) -> str:
    """
    ``ifname`` if it is a valid Linux network interface name
    (`pyqemu.ir.valid_can_ifname`), else TypeError/ValueError.  Whether
    the host has the interface is not checked.
    """
    if not isinstance(ifname, str):
        raise TypeError('ifname must be a str')
    if not valid_can_ifname(ifname):
        raise ValueError(f'invalid network interface name {ifname!r}')
    return ifname


def _is_link(ptype: str) -> bool:
    """Whether a QOM property type is a link (``link<memory-region>``)."""
    return ptype.startswith('link<')


def _link_path(ext: Any, name: str, value: Any) -> str:
    """
    The canonical QOM path a link property name is set to for value, a
    `Region` (a `View`, `Machine.memory`), a `Device` (D65) or a `CanBus`
    (D77 O12), checked
    before QEMU is called: TypeError for another value, ValueError for a
    closed wrapper, an unparented device, or a region that does not live
    as long as the machine (a device's region: the device could go while
    the link still points into it).
    """
    if isinstance(value, Region):
        path = value.path
        if not ext.memory_region_info(path)['machine_lifetime']:
            raise ValueError(f'{name}: the region {path} is a device\'s '
                             f'region, which does not live as long as the '
                             f'machine; link a machine region or view')
        return path
    if isinstance(value, Device):
        path = value.path
        if path is None:
            raise ValueError(f'{name}: the device {value.type} is not in '
                             f'the QOM tree (attach it first)')
        return path
    if isinstance(value, CanBus):
        # D77 O12: a CAN controller's canbus link; /objects keeps the
        # bus as long as the machine
        return value.path
    raise TypeError(f'{name}: a link takes a Region, View, Device or '
                    f'CanBus (or a QOM path str), not '
                    f'{type(value).__name__}')


def _set_prop(ext: Any, handle: Any, name: str, value: Any) -> bool:
    """
    Set a QOM property by its type; UnknownPropertyError (a KeyError) if
    there is none.  A link property also takes a `Region`, `View` or
    `Device` (D65) or a `CanBus` (D77 O12), set with
    object_property_set_link() through its canonical path, or a QOM
    path str.  A `Chardev` (D80) sets a string property (a device's
    ``chardev``) to its id, a `Drive` (D81) one (a device's ``drive``)
    to its block node name, a `Netdev` (D92 Q7) one (a NIC's
    ``netdev``) to its id.  Whether the property is a link:
    the caller records a source outside the QOM tree for
    `Device.destroy`, which finds the links in QEMU itself.
    """
    ptype = ext.object_property_get_type(handle, name)
    if isinstance(value, (Chardev, Drive, Netdev)):
        # D80: a chardev property (qdev "str") names the chardev by id;
        # D81: a drive property (qdev "str") names the block node;
        # D92 Q7: a NIC's netdev property (qdev "str") names the netdev
        what = type(value).__name__
        if value.closed:
            raise ValueError(f'{name}: the {what.lower()} is closed')
        if ptype not in _STR_TYPES:
            raise TypeError(f'property {name} ({ptype}) does not take a '
                            f'{what} (a {what.lower()} property is a str)')
        ext.object_property_set_str(handle, name, value.name)
        return False
    if isinstance(value, (Region, Device, CanBus)):
        if not _is_link(ptype):
            raise TypeError(f'property {name} ({ptype}) is not a link; a '
                            f'{type(value).__name__} is a link value')
        path = _link_path(ext, name, value)
        ext._object_property_set_link_path(handle, name, path)
        return True
    if isinstance(value, bool):
        ext.object_property_set_bool(handle, name, value)
    elif isinstance(value, int):
        if ptype in _UINT_TYPES:
            if not 0 <= value <= _UINT64:
                raise ValueError(f'{name}: {value} is out of range')
            ext.object_property_set_uint(handle, name, value)
        else:
            if not -(1 << 63) <= value < (1 << 63):
                raise ValueError(f'{name}: {value} is out of range')
            ext.object_property_set_int(handle, name, value)
    elif isinstance(value, str):
        ext.object_property_set_str(handle, name, value)
    else:
        raise TypeError(f'{name}: value must be bool, int or str')
    return _is_link(ptype)


def _get_prop(ext: Any, handle: Any, name: str) -> Any:
    """
    A bool, str or integer property's value, or a link's target as its
    canonical QOM path (None if unset; D65); TypeError for other types
    (enumerations, array "list" properties: not read in v0).
    """
    ptype = ext.object_property_get_type(handle, name)
    if _is_link(ptype):
        return ext.object_property_get_str(handle, name) or None
    if ptype == 'bool':
        return ext.object_property_get_bool(handle, name)
    if ptype in _STR_TYPES:
        return ext.object_property_get_str(handle, name)
    if ptype in _INT_TYPES:
        return ext.object_property_get_int(handle, name)
    if ptype in _UINT_TYPES:
        return ext.object_property_get_uint(handle, name)
    raise TypeError(f'property {name} has type {ptype}, which is not '
                    f'read here (bool, str and integer types are)')


class _Wrapper:
    """One low-level ObjectHandle, released by close() (or the machine)."""

    def __init__(self, machine: 'Machine', handle: Any):
        self._machine = machine
        self._handle = handle
        machine._register(self)

    @property
    def handle(self) -> Any:
        """The low-level ObjectHandle; ValueError once closed."""
        if self._handle is None or self._handle.released:
            raise ValueError(f'{type(self).__name__} is closed')
        return self._handle

    @property
    def closed(self) -> bool:
        return self._handle is None or self._handle.released

    def close(self) -> None:
        """Drop the wrapper's reference; idempotent."""
        # before anything changes: inside a callback the wrapper stays
        self._machine._check_callback()
        handle, self._handle = self._handle, None
        if handle is not None and not handle.released:
            self._machine._ext.object_unref(handle)

    def __enter__(self) -> '_Wrapper':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


class CPU(_Wrapper):
    """
    A CPUState.  Made by `Machine.add_cpu` (inside the hook) or listed by
    `Machine.cpus`; the CPU lives as long as the machine (it is never
    unrealized), the wrapper holds one reference.
    """

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    @property
    def type(self) -> str:
        return self._machine._ext.object_get_typename(self.handle)

    @property
    def index(self) -> int:
        """cpu_index (-1 before realize)."""
        return self._machine._ext.cpu_index(self.handle)

    @property
    def cluster_index(self) -> Optional[int]:
        """
        The id of the `Cluster` the CPU was in when that cluster
        realized (QEMU's ``CPUState.cluster_index``, which TCG keys its
        code on), or None for a CPU in no cluster (D91 GD6).
        """
        index = self._machine._ext._cpu_cluster_index(self.handle)
        return None if index < 0 else index

    @property
    def pc(self) -> int:
        """The program counter; the VM must be stopped."""
        return self._machine._ext.cpu_get_pc(self.handle)

    @pc.setter
    def pc(self, value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError('pc must be an int')
        if not 0 <= value <= _UINT64:
            raise ValueError(f'pc {value:#x} is out of range')
        self._machine._ext.cpu_set_pc(self.handle, value)

    def reset(self) -> None:
        """cpu_reset(); the VM must be stopped."""
        self._machine._ext.cpu_reset(self.handle)

    def register(self, n: int) -> int:
        """
        The CPU's register n, numbered as its gdb stub numbers it (on
        Arm AArch32: r0..r15 are 0..15, the CPSR 25); the VM must be
        stopped.  ValueError for a number outside 0..2**31-1 (as
        `set_reset_registers`), QEMUError for a register the CPU does not
        have (D69).
        """
        if isinstance(n, bool) or not isinstance(n, int):
            raise TypeError('n must be an int')
        if not 0 <= n < (1 << 31):
            raise ValueError(f'register number {n} is out of range')
        return self._machine._ext.cpu_get_register(self.handle, n)

    def set_reset_registers(self, registers: Dict[int, int],
                            pc: Optional[int] = None) -> None:
        """
        Direct boot (D69): at every system reset, after the CPU's own
        reset, its registers (gdb stub numbers, as `register`) take
        the values of registers and, unless pc is None, its PC takes pc
        (CPUClass set_pc: on Arm bit 0 selects Thumb).  Inside the
        construction hook only, on a CPU of this machine; a second call
        replaces the first.  TypeError/ValueError for a number or value
        that is not an int in range (checked before QEMU); QEMUError for
        a register the CPU does not have, one it does not let the gdb
        stub write (probed by writing its current value back), or a
        value wider than it.  It replaces a firmware exception level
        an earlier private ``_set_boot_state`` call set as well.
        """
        self._set_boot_state(registers, pc, None,
                             'CPU.set_reset_registers()')

    def _set_boot_state(self, registers: Dict[int, int], pc: Optional[int],
                        firmware_el: Optional[int],
                        what: str = 'CPU._set_boot_state()') -> None:
        """
        `set_reset_registers` plus, unless firmware_el is None, the
        target's boot-firmware emulation for a kernel entered at that
        exception level, applied first at every reset (D69 amendment 1A:
        on Arm, arm_emulate_firmware_reset() drops a CPU with EL3 to a
        non-secure EL).  QEMUError if the target has none or the CPU has
        no such level.  Private: the direct-boot lowering's
        (pyqemu.construct), until a public surface is decided.
        """
        m = self._machine
        m._check_thread(what)
        m._check_hook(what)
        if firmware_el is not None and (
                isinstance(firmware_el, bool) or
                not isinstance(firmware_el, int) or
                not 1 <= firmware_el <= 3):
            raise ValueError(f'firmware_el {firmware_el!r} is not 1..3')
        items = []
        for n, v in dict(registers).items():
            for x, what in ((n, 'register number'), (v, 'register value')):
                if isinstance(x, bool) or not isinstance(x, int):
                    raise TypeError(f'a {what} must be an int')
            if not 0 <= n < (1 << 31):
                raise ValueError(f'register number {n} is out of range')
            if not 0 <= v <= _UINT64:
                raise ValueError(f'register {n}: {v:#x} is out of range')
            items.append((n, v))
        if pc is not None:
            if isinstance(pc, bool) or not isinstance(pc, int):
                raise TypeError('pc must be an int or None')
            if not 0 <= pc <= _UINT64:
                raise ValueError(f'pc {pc:#x} is out of range')
        m._ext._board_set_cpu_boot(
            m.handle, self.handle, items, pc,
            -1 if firmware_el is None else firmware_el)

    def _gpio_in(self, n: int, name: Optional[str] = None) -> 'IRQ':
        """
        The CPU's input GPIO line n (of the named list name), the target
        of an IRQ wire (pyqemu.construct, U24: an Arm CPU's IRQ/FIQ
        inputs); IndexError if it has none.  Private until a public CPU
        wiring surface is decided.
        """
        ext = self._machine._ext
        if name is None:
            handle = ext.qdev_get_gpio_in(self.handle, n)
        else:
            handle = ext.qdev_get_gpio_in_named(self.handle, name, n)
        return IRQ(self._machine, handle)

    def _connect_gpio_out(self, n: int, name: Optional[str],
                          line: Optional[IRQ]) -> None:
        """
        Connect the CPU's output GPIO line n of the list name (None: the
        unnamed list, e.g. the generic timer outputs) to line, None
        disconnects (pyqemu.construct, D67).  IndexError if the CPU has
        no such line.  Private until a public GPIO output surface is
        decided.
        """
        if line is not None and not isinstance(line, IRQ):
            raise TypeError('line must be an IRQ or None')
        self._machine._check_thread('CPU._connect_gpio_out()')
        self._machine._ext.qdev_connect_gpio_out_named(
            self.handle, name, n, None if line is None else line.handle)

    def __repr__(self) -> str:
        if self.closed:
            return '<CPU closed>'
        return f'<CPU {self.index} {self.type}>'


class Cluster(_Wrapper):
    """
    A QEMU ``cpu-cluster`` of this machine (D91 GD6), made by
    `Machine.add_cluster` inside the construction hook as
    ``/machine/cluster[<id>]``.  `Machine.add_cpu` with ``cluster=``
    parents CPUs under it, unrealized; `realize` (or the end of build)
    realizes the cluster, which assigns its id to every CPU below it,
    then the CPUs in the order they were added (their ``cpu_index``).
    A cluster lives as long as the machine; the wrapper holds one
    reference.
    """

    def __init__(self, machine: 'Machine', handle: Any, cluster_id: int):
        self._id = cluster_id
        self._realized = False
        # (CPU, link property names) in add order, realized by realize()
        self._cpus: List[Any] = []
        super().__init__(machine, handle)

    @property
    def id(self) -> int:
        """The cluster-id: its gdb process is pid id + 1."""
        return self._id

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    @property
    def realized(self) -> bool:
        return self._realized

    @property
    def cpus(self) -> List[CPU]:
        """The CPUs added to this cluster, in add order."""
        return [cpu for cpu, _ in self._cpus]

    def realize(self) -> None:
        """
        Realize the cluster, then each of its CPUs; inside the
        construction hook only, once.  ValueError, before QEMU is
        called, for a cluster without CPUs (QEMU asserts on one).  A
        CPU that fails to realize raises its RealizeError and poisons
        the construction (D26), as in `Machine.add_cpu`.  CPU work that
        needs a realized CPU (`CPU.set_reset_registers`, its index, GPIO
        lines, a device that looks the CPU up at its own realize, such
        as a GIC's ``num-cpu``) comes after this call.
        """
        m = self._machine
        m._check_thread('Cluster.realize()')
        m._check_hook('Cluster.realize()')
        if self._realized:
            raise RuntimeError(f'cluster {self._id} is already realized')
        if not self._cpus:
            raise ValueError(f'cluster {self._id} has no CPU; add one with '
                             f'add_cpu(..., cluster=c) before realize')
        ext = m._ext
        handle = self.handle
        try:
            ext.qdev_realize(handle)
        except BaseException as exc:
            m._construction._poison(exc)
            raise
        self._realized = True
        for cpu, links in self._cpus:
            m._realize_cpu(cpu.handle, links)

    def __repr__(self) -> str:
        if self.closed:
            return '<Cluster closed>'
        state = 'realized' if self._realized else 'unrealized'
        return f'<Cluster {self._id} {len(self._cpus)} CPUs {state}>'


class Region(_Wrapper):
    """
    A MemoryRegion, named by its canonical QOM path.  The wrapper holds a
    reference on the region's owner (memory_region_ref()), which keeps
    the region alive; a region without owner (the system memory) is
    never freed and holds none.  RAM and ROM are never freed; a region
    the machine created may be taken out of its container (`unmap`),
    and an alias or container of it destroyed (`remove`, U270).
    """

    # D70: the size known without a QEMU call, for
    # PeripheralHandle.flush_code inside a callback (add_shared_ram and
    # add_alias set it; the size of those regions never changes)
    _flush_size: Optional[int] = None

    def __init__(self, machine: 'Machine', path: str):
        self._path = path
        super().__init__(machine, machine._ext.memory_region_ref(path))

    @property
    def handle(self) -> Any:
        """The owner's ObjectHandle, or None for an ownerless region."""
        if self._path is None:
            raise ValueError('Region is closed')
        return self._handle

    @property
    def closed(self) -> bool:
        return self._path is None

    def close(self) -> None:
        super().close()
        self._path = None

    @property
    def path(self) -> str:
        if self._path is None:
            raise ValueError('Region is closed')
        return self._path

    def _info(self) -> Dict[str, Any]:
        return self._machine._ext.memory_region_info(self.path)

    @property
    def name(self) -> str:
        return self._info()['name']

    @property
    def size(self) -> int:
        return self._info()['size']

    @property
    def ram(self) -> bool:
        return self._info()['ram']

    @property
    def mapped(self) -> bool:
        return self._info()['container'] is not None

    @property
    def readonly(self) -> bool:
        """
        The region's own readonly flag (mr->readonly): True for a ROM.
        It is not what the guest sees through an alias: an alias of a
        ROM reports its own flag (False), while a guest write through it
        still reaches the ROM and fails.
        """
        return self._info()['readonly']

    @property
    def alias_of(self) -> Optional[str]:
        """The canonical QOM path of an alias's target, else None."""
        return self._info()['alias_of']

    @property
    def alias_offset(self) -> int:
        """The offset of an alias in its target (0 for other regions)."""
        return self._info()['alias_offset']

    @property
    def priority(self) -> int:
        """The priority of the region in its container."""
        return self._info()['priority']

    @property
    def container(self) -> Optional[str]:
        """The canonical QOM path of the region's container, or None."""
        return self._info()['container']

    @property
    def addr(self) -> Optional[int]:
        """The address in its container, None if it is not mapped."""
        info = self._info()
        return None if info['container'] is None else info['addr']

    def _check_change(self, what: str) -> Dict[str, Any]:
        """
        unmap()'s and remove()'s common checks, as for `MMIO.map`: the
        machine's thread, in its construction hook or ready (RuntimeError
        otherwise), an open wrapper (ValueError) and a region that no
        mapped alias shows (ValueError); the region's info.
        """
        m = self._machine
        m._check_thread(what)
        if m._phase not in ('hook', 'ready'):
            raise RuntimeError(f'{what} needs a machine in its construction '
                               f'hook or ready; it is {m._phase}')
        info = self._info()
        if info['aliased']:
            raise ValueError(f'{what}: the region {self.path} is the target '
                             f'of a mapped alias; unmap or remove the alias '
                             f'first')
        return info

    def flush_code(self, offset: int = 0, size: Optional[int] = None) -> None:
        """`Machine.flush_code` of this region (D70)."""
        self._machine.flush_code(self, offset, size)

    def unmap(self) -> None:
        """
        Take the region out of its container (memory_region_del_subregion())
        inside the construction hook or on a ready machine.  The region
        stays the machine's: its path resolves, `container` is None, and
        an alias keeps its reference on its target's owner (so
        `Device.destroy` of the target's device stays refused until the
        alias is removed).  Only a region the machine created (`add_ram`,
        `add_rom`, `add_container`, `add_alias`): QEMUError for another
        (a device's region, `Machine.ram`, the system memory); ValueError
        if it is not mapped or is the target of a mapped alias.  Nothing
        maps it again in v0.
        """
        info = self._check_change('Region.unmap()')
        if info['container'] is None:
            raise ValueError(f'Region.unmap(): the region {self.path} is not '
                             f'mapped')
        self._machine._ext._board_unmap_region(self._machine.handle,
                                               self.path)

    def remove(self) -> None:
        """
        Destroy an alias or a container the machine created
        (`add_alias`, `add_container`), inside the construction hook or
        on a ready machine: unmap it if it is mapped, release the
        reference an alias holds on its target's owner (so
        `Device.destroy` of that device is no longer refused for it),
        unparent and free it, then close this wrapper.  Other wrappers of
        the same path go stale: their path no longer resolves (KeyError),
        or resolves to a later region created under the same name.
        ValueError for RAM or ROM (never destroyed while the machine
        lives, docs/devel/memory.rst) or the target of a mapped alias;
        QEMUError, changing nothing, for a region the machine did not
        create, a container with subregions, the target of an unmapped
        alias, or a region something else references (a link property).
        """
        info = self._check_change('Region.remove()')
        if info['ram']:
            raise ValueError(f'Region.remove(): the region {self.path} is RAM '
                             f'or ROM, which is never removed; unmap() takes '
                             f'it out of the memory map')
        self._machine._ext._board_remove_region(self._machine.handle,
                                                self.path)
        self.close()

    def __repr__(self) -> str:
        if self.closed:
            return '<Region closed>'
        info = self._info()
        return (f'<Region {info["name"]} size={info["size"]:#x} '
                f'addr={info["addr"]:#x}>')


def _check_attrs(attrs: Any) -> None:
    if attrs is not None and not isinstance(attrs, Attrs):
        raise TypeError(f'attrs must be a pyqemu.peripheral.Attrs or None, '
                        f'not {type(attrs).__name__}')


def _as_read(region: Region, addr: int, size: int, attrs: Any,
             view: bool) -> bytes:
    """
    Memory.read and View.read: size bytes at addr in the address space
    of region (the system memory, or a view's root when view), with
    attrs (unspecified if None).
    """
    m = region._machine
    ext = m._ext
    path = region.path
    if isinstance(size, bool) or not isinstance(size, int):
        raise TypeError('size must be an int')
    if size < 0:
        raise ValueError('size must not be negative')
    _check_range(addr, max(size, 1))
    _check_attrs(attrs)
    if view or attrs is not None:
        result, data = ext._board_as_read(m.handle, path, addr, size, attrs)
    else:
        result, data = ext.address_space_read(addr, size)
    if result:
        raise ext.MemoryAccessError(f'memory read of {size} bytes at '
                                    f'{addr:#x} failed: MemTxResult '
                                    f'{result:#x}', addr, size, result)
    return data


def _as_write(region: Region, addr: int, data: Any, attrs: Any,
              view: bool) -> None:
    """Memory.write and View.write, as `_as_read`."""
    m = region._machine
    ext = m._ext
    path = region.path
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError('data must be bytes-like')
    data = bytes(data)
    _check_range(addr, max(len(data), 1))
    _check_attrs(attrs)
    if view or attrs is not None:
        result = ext._board_as_write(m.handle, path, addr, data, attrs)
    else:
        result = ext.address_space_write(addr, data)
    if result:
        raise ext.MemoryAccessError(f'memory write of {len(data)} bytes '
                                    f'at {addr:#x} failed: MemTxResult '
                                    f'{result:#x}', addr, len(data),
                                    result)


class Memory(Region):
    """
    The system memory (get_system_memory()) and its address space
    (address_space_memory), with unspecified transaction attributes
    unless attrs= gives them (D65).
    """

    def read(self, addr: int, size: int,
             attrs: Optional[Attrs] = None) -> bytes:
        """
        Read size bytes at addr, with the transaction attributes attrs
        (a `pyqemu.peripheral.Attrs`; unspecified if None), which only
        the devices that are accessed see; MemoryAccessError if it fails.
        """
        return _as_read(self, addr, size, attrs, False)

    def write(self, addr: int, data: bytes,
              attrs: Optional[Attrs] = None) -> None:
        """Write data at addr, attrs as for `read`; MemoryAccessError."""
        _as_write(self, addr, data, attrs, False)

    def load(self, path: Any, **kwargs: Any) -> 'LoadedImage':
        """
        Load a firmware file into the system memory as QEMU's ROM blobs,
        reloaded at every system reset: `Machine.load` (D68) with it.
        """
        return self._machine.load(self, path, **kwargs)

    def write_rom(self, addr: int, data: bytes) -> None:
        """
        Load data at addr as QEMU's loaders do (address_space_write_rom()):
        it writes RAM and ROM alike, ROM included (the guest's read-only
        check does not apply), the way to fill an `add_rom` region; the
        bytes that land on a region that is not RAM or ROM (MMIO, a
        register block, unassigned space) are skipped silently, without
        an error.  MemoryAccessError if QEMU reports a failure (it never
        does today).
        """
        ext = self._machine._ext
        self.path  # pylint: disable=pointless-statement
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError('data must be bytes-like')
        data = bytes(data)
        _check_range(addr, max(len(data), 1))
        result = ext.address_space_write_rom(addr, data)
        if result:
            raise ext.MemoryAccessError(f'ROM load of {len(data)} bytes at '
                                        f'{addr:#x} failed: MemTxResult '
                                        f'{result:#x}', addr, len(data),
                                        result)


class View(Region):
    """
    An address-space view of the machine (D65), made by `Machine.add_view`
    inside the construction hook: a root container of the whole 64-bit
    space, owned by the machine and mapped nowhere, with an AddressSpace
    of its own.  A view is a container wherever ``container=`` is taken
    (`Machine.add_ram`, `add_rom`, `add_container`, `add_alias`,
    `MMIO.map`, `add_peripheral`, `add_register_block`), a target of
    `Machine.add_alias`, and the value of a link property
    (``m.add_cpu(..., memory=view)``).  `read`/`write` access its
    address space with explicit transaction attributes.  The view, its
    base and its address space live as long as the machine: `unmap` and
    `remove` raise ValueError.
    """

    def read(self, addr: int, size: int,
             attrs: Optional[Attrs] = None) -> bytes:
        """
        Read size bytes at addr in the view's address space, with the
        transaction attributes attrs (a `pyqemu.peripheral.Attrs`;
        unspecified if None); MemoryAccessError if it fails (an address
        that no region of the view, nor its base, maps).
        """
        return _as_read(self, addr, size, attrs, True)

    def write(self, addr: int, data: bytes,
              attrs: Optional[Attrs] = None) -> None:
        """Write data at addr, attrs as for `read`; MemoryAccessError."""
        _as_write(self, addr, data, attrs, True)

    def load(self, path: Any, **kwargs: Any) -> 'LoadedImage':
        """
        Load a firmware file into this view as QEMU's ROM blobs, reloaded
        at every system reset: `Machine.load` (D68) with this view.
        """
        return self._machine.load(self, path, **kwargs)

    def unmap(self) -> None:
        raise ValueError(f'the view {self.path} is never mapped; it lives '
                         f'as long as the machine')

    def remove(self) -> None:
        raise ValueError(f'the view {self.path} lives as long as the '
                         f'machine; it is not removed')

    def __repr__(self) -> str:
        if self.closed:
            return '<View closed>'
        return f'<View {self.name} {self.path}>'


def _flush_range(region: 'Region', offset: Any, size: Any) -> tuple:
    """The (offset, size) of a code flush of region, checked (D70)."""
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise TypeError('offset must be an int')
    total = region.size
    if size is None:
        size = total - offset
    if isinstance(size, bool) or not isinstance(size, int):
        raise TypeError('size must be an int')
    if offset < 0 or size <= 0 or offset + size > total:
        raise ValueError(f'flush_code: {offset:#x}+{size:#x} is empty or '
                         f'outside the region {region.path} '
                         f'(size {total:#x})')
    return offset, size


class LoadedImage(NamedTuple):
    """
    What `Machine.load` loaded (D68): the image ``format`` ('raw' or
    'elf') and file ``path``, the canonical QOM path of the ``view`` it
    went into, the address range [``low``, ``high``) of the view that
    it spans (``high`` exclusive, up to 2**64), the ``size`` in bytes it
    loads (an ELF's segments, zero fill included) and, for an ELF, the
    ``entry`` point (None for a raw blob): e_entry, moved from virtual
    to physical by the executable segment that holds it as QEMU's ELF
    loader moves it, plus ``load_address_offset``, modulo 2**64.
    """
    format: str
    path: str
    view: str
    low: int
    high: int
    size: int
    entry: Optional[int]


_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1


def _check_range(base: Any, size: Any) -> None:
    for what, value in (('address', base), ('size', size)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f'{what} must be an int')
    if base < 0 or size <= 0 or base + size - 1 > _UINT64:
        raise ValueError(f'range {base:#x}+{size:#x} is empty, negative '
                         f'or wraps')


# Integer ranges of the qdev/QOM integer property types; "int"/"uint64"
# and "size" are 64-bit
_INT_RANGES: Dict[str, Any] = {
    'int8': (-(1 << 7), (1 << 7) - 1),
    'int16': (-(1 << 15), (1 << 15) - 1),
    'int32': (-(1 << 31), (1 << 31) - 1),
    'int': (-(1 << 63), (1 << 63) - 1),
    'int64': (-(1 << 63), (1 << 63) - 1),
    'uint8': (0, (1 << 8) - 1),
    'uint16': (0, (1 << 16) - 1),
    'uint32': (0, (1 << 32) - 1),
    'uint64': (0, _UINT64),
    'size': (0, _UINT64),
    'usize': (0, 2 * sys.maxsize + 1),
}
_CLOCK_HZ_MAX = (1 << 32) - 1


def _check_prop_value(ext: Any, handle: Any, name: str, value: Any) -> None:
    """
    UnknownPropertyError for a property handle does not have, TypeError
    for a value of the wrong Python type, ValueError for an integer out
    of the property type's range, before QEMU is called.  A link takes
    a `Region`, `View`, `Device` (D65, `_link_path`), a `CanBus` (D77
    O12; QEMU checks the link type) or a QOM path
    string, and a wrapper value on a property that is not a link is a
    TypeError; a string property also takes a `Chardev` (D80, a
    device's ``chardev``), a `Drive` (D81, a device's ``drive``) or a
    `Netdev` (D92 Q7, a NIC's ``netdev``);
    properties of other types (enumerations,
    ...) take a string; QEMU checks its value.  Array ("list")
    properties are not
    supported in v0: a str is passed and QEMU refuses it.
    """
    ptype = ext.object_property_get_type(handle, name)
    if ptype == 'bool':
        if not isinstance(value, bool):
            raise TypeError(f'property {name} ({ptype}): value must be a '
                            f'bool')
    elif ptype in _INT_RANGES:
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f'property {name} ({ptype}): value must be an '
                            f'int')
        low, high = _INT_RANGES[ptype]
        if not low <= value <= high:
            raise ValueError(f'property {name} ({ptype}): {value} is out of '
                             f'range [{low}, {high}]')
    elif isinstance(value, (Region, Device, CanBus)):
        # D65, D77 O12: checked here, set by _set_prop()
        if not _is_link(ptype):
            raise TypeError(f'property {name} ({ptype}) is not a link; a '
                            f'{type(value).__name__} is a link value')
        _link_path(ext, name, value)
    elif isinstance(value, (Chardev, Drive, Netdev)):
        # D80: a device's chardev property (qdev "str") takes its id;
        # D81: a drive property (qdev "str") its block node name;
        # D92 Q7: a NIC's netdev property (qdev "str") its netdev id
        what = type(value).__name__
        if ptype not in _STR_TYPES:
            raise TypeError(f'property {name} ({ptype}) does not take a '
                            f'{what} (a {what.lower()} property is a str)')
        if value.closed:
            raise ValueError(f'{name}: the {what.lower()} is closed')
    elif not isinstance(value, str):
        raise TypeError(f'property {name} ({ptype}): value must be a str')


class _DeviceProps:
    """
    A device's QOM properties: read anytime, written before the device
    is realized only (Device.props).
    """

    def __init__(self, device: 'Device'):
        self._device = device

    def __getitem__(self, name: str) -> Any:
        dev = self._device
        return _get_prop(dev._machine._ext, dev.handle, name)

    def __setitem__(self, name: str, value: Any) -> None:
        dev = self._device
        handle = dev.handle
        if not isinstance(name, str):
            raise TypeError('property names must be strings')
        _check_prop_value(dev._machine._ext, handle, name, value)
        if dev.realized:
            raise ValueError(f'{dev.type}: property {name} is set before '
                             f'the device is realized only')
        if _set_prop(dev._machine._ext, handle, name, value):
            dev._machine._note_link_source(dev)

    def __contains__(self, name: str) -> bool:
        dev = self._device
        try:
            dev._machine._ext.object_property_get_type(dev.handle, name)
        except KeyError:
            return False
        return True


class Clock(_Wrapper):
    """
    A clock of qdev's clock tree (a TYPE_CLOCK object; not simulated
    time).  Made by `Machine.clock` (a source clock the machine owns),
    `Device.clock_in` and `Device.clock_out`; the clock's parent owns
    it, the wrapper holds one reference.
    """

    def __init__(self, machine: 'Machine', handle: Any,
                 device: Optional['Device'] = None,
                 input_name: Optional[str] = None, source: bool = False):
        # for an input clock: the device and the name to connect it by
        self._device = device
        self._input_name = input_name
        # a source clock of Machine.clock(), the only one hz= writes
        self._source = source
        super().__init__(machine, handle)

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    @property
    def hz(self) -> int:
        """The frequency in Hz; 0 if the clock is disabled."""
        return self._machine._ext.clock_get_hz(self.handle)

    @hz.setter
    def hz(self, value: int) -> None:
        """
        Set the frequency of a source clock of `Machine.clock` and
        propagate it to the clocks it drives.  ValueError for any other
        clock (a device's input or output clock: QEMU's propagation does
        not call the clock's own callback, so the device would keep a
        stale model) or an out-of-range value.
        """
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError('hz must be an int')
        if not 0 <= value <= _CLOCK_HZ_MAX:
            raise ValueError(f'hz {value} is out of range')
        self.handle  # pylint: disable=pointless-statement
        if not self._source:
            raise ValueError('only a source clock of Machine.clock() is '
                             'written; this clock belongs to a device')
        self._machine._check_thread('Clock.hz')
        self._machine._ext.clock_set_hz(self.handle, value)

    @property
    def has_source(self) -> bool:
        return self._machine._ext.clock_has_source(self.handle)

    def connect(self, source: 'Clock') -> None:
        """
        Connect this input clock of a device to source, before the
        device is realized.  TypeError for a clock that is not a device
        input; ValueError if it is connected already or the device is
        realized.
        """
        if not isinstance(source, Clock):
            raise TypeError('source must be a Clock')
        if self._device is None or self._input_name is None:
            raise TypeError('only a device input clock (Device.clock_in) '
                            'is connected')
        self.handle  # pylint: disable=pointless-statement
        self._machine._check_thread('Clock.connect()')
        self._machine._ext.qdev_connect_clock_in(
            self._device.handle, self._input_name, source.handle)

    def __repr__(self) -> str:
        if self.closed:
            return '<Clock closed>'
        return f'<Clock {self.path} {self.hz} Hz>'


class IRQ(_Wrapper):
    """
    An input GPIO line of a device (Device.gpio_in), the target of an
    `IRQOut.connect`.  The device owns the line; the wrapper holds one
    reference.  `Device.destroy` closes the lines it handed out.
    """

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    def _inverted(self) -> 'IRQ':
        """
        A new IRQ that drives this line with its level inverted (an
        active-low board line, `pyqemu.ir.IRQLink` ``invert``); this line
        is raised now and stays high until the new one is first set.  The
        new IRQ holds a strong QOM link on this line; connecting it parents
        it in the machine (``/machine/unattached``), which owns it until
        teardown, so `Device.destroy` of this line's device is refused
        while it lives (the line is held).  Private until a public GPIO
        output surface is decided (pyqemu.construct, U455).
        """
        self._machine._check_thread('IRQ._inverted()')
        return IRQ(self._machine, self._machine._ext.irq_invert(self.handle))

    def __repr__(self) -> str:
        if self.closed:
            return '<IRQ closed>'
        return f'<IRQ {self.path}>'


class MMIO:
    """A sysbus device's MMIO region n (Device.mmio[n])."""

    def __init__(self, device: 'Device', n: int):
        self._device = device
        self.index = n

    def _info(self) -> Dict[str, Any]:
        dev = self._device
        return dev._machine._ext.sysbus_mmio_info(dev.handle, self.index)

    @property
    def size(self) -> int:
        return self._info()['size']

    @property
    def mapped(self) -> bool:
        """Whether sysbus mapped the region in the system memory."""
        return self._info()['mapped']

    @property
    def addr(self) -> Optional[int]:
        """The address in the system memory, None if not mapped."""
        return self._info()['addr']

    @property
    def contained(self) -> bool:
        """Whether the region is in any container (system memory too)."""
        return self._info()['contained']

    @property
    def container(self) -> Optional[str]:
        """The canonical QOM path of the region's container, or None."""
        return self._info()['container']

    def _check_phase(self, what: str) -> None:
        m = self._device._machine
        m._check_thread(what)
        if m._phase not in ('hook', 'ready'):
            raise RuntimeError(f'{what} needs a machine in its '
                               f'construction hook or ready; it is '
                               f'{m._phase}')

    def map(self, addr: int, priority: Optional[int] = None,
            container: Optional[Region] = None) -> None:
        """
        Map the region at addr in the system memory, or at offset addr
        in the container `Region` container, once the device is realized
        (attached).  Without priority, ValueError for an overlap with a
        mapped region of the same container (QEMU accepts one silently);
        with priority, the region may overlap (sysbus_mmio_map_overlap()
        or memory_region_add_subregion_overlap()).  ValueError if the
        region is in a container already, if the container is an alias,
        if it does not live as long as the machine (a device's region:
        the container is the machine's, `Machine.ram` or the system
        memory; U268), or if it does not fit in the container.  The
        system memory
        (`Machine.memory`) as container is the same as None.  The
        mapping is tracked: `unmap` and
        `Device.destroy` remove it again.
        """
        dev = self._device
        m = dev._machine
        ext = m._ext
        handle = dev.handle
        self._check_phase('MMIO.map()')
        if priority is not None and (isinstance(priority, bool) or
                                     not isinstance(priority, int)):
            raise TypeError('priority must be an int or None')
        if priority is not None and not -(1 << 31) <= priority < (1 << 31):
            raise ValueError(f'priority {priority} is out of range')
        if container is not None and not isinstance(container, Region):
            raise TypeError('container must be a Region or None')
        cpath = None
        if container is not None:
            cpath = container.path
            if isinstance(container, Memory) or \
                    cpath == ext.system_memory_path():
                cpath = None
        if not dev.realized:
            raise ValueError(f'{dev.type}: map the MMIO regions once the '
                             f'device is realized (Machine.attach)')
        info = self._info()
        if info['mapped']:
            raise ValueError(f'{dev.type}: MMIO region {self.index} is '
                             f'mapped at {info["addr"]:#x} already')
        if info['contained']:
            raise ValueError(f'{dev.type}: MMIO region {self.index} is in '
                             f'the container {info["container"]} already')
        _check_range(addr, info['size'])
        if cpath is None:
            if priority is None:
                other = ext.memory_region_overlap(addr, info['size'])
                if other is not None:
                    raise ValueError(f'{dev.type}: MMIO region {self.index} '
                                     f'at {addr:#x}+{info["size"]:#x} '
                                     f'overlaps the region '
                                     f'{other or "(unnamed)"}; pass a '
                                     f'priority to overlap it')
                ext.sysbus_mmio_map(handle, self.index, addr)
            else:
                ext.sysbus_mmio_map_overlap(handle, self.index, addr,
                                            priority)
        else:
            cinfo = ext.memory_region_info(cpath)
            if cinfo['alias']:
                raise ValueError(f'{dev.type}: the container {cpath} is an '
                                 f'alias, whose subregions are not '
                                 f'rendered')
            if not cinfo['machine_lifetime']:
                raise ValueError(f'{dev.type}: the container {cpath} is a '
                                 f'device\'s region, which does not live '
                                 f'as long as the machine')
            csize = cinfo['size']
            if addr + info['size'] > csize:
                raise ValueError(f'{dev.type}: MMIO region {self.index} at '
                                 f'{addr:#x}+{info["size"]:#x} does not fit '
                                 f'in the container {cpath} '
                                 f'(size {csize:#x})')
            if priority is None:
                other = ext.memory_region_overlap_in(cpath, addr,
                                                     info['size'])
                if other is not None:
                    raise ValueError(f'{dev.type}: MMIO region {self.index} '
                                     f'at {addr:#x}+{info["size"]:#x} '
                                     f'overlaps the region '
                                     f'{other or "(unnamed)"} in {cpath}; '
                                     f'pass a priority to overlap it')
            ext._mmio_map_in(handle, self.index, cpath, addr, priority)
        dev._mapped[self.index] = cpath

    def unmap(self) -> None:
        """
        Remove the mapping this wrapper made with `map` (the system
        memory or a container, found again by its QOM path).  ValueError
        if this wrapper did not map the region or the region is no
        longer in that container.
        """
        dev = self._device
        ext = dev._machine._ext
        handle = dev.handle
        self._check_phase('MMIO.unmap()')
        if self.index not in dev._mapped:
            raise ValueError(f'{dev.type}: MMIO region {self.index} was not '
                             f'mapped by this wrapper')
        cpath = dev._mapped[self.index]
        # if the call raises, the mapping and its record both stay
        if cpath is None:
            done = ext._sysbus_mmio_unmap(handle, self.index)
        else:
            done = ext._mmio_unmap_in(handle, self.index, cpath)
        # removed now, or not there any more: either way not ours
        del dev._mapped[self.index]
        if not done:
            raise ValueError(f'{dev.type}: MMIO region {self.index} is no '
                             f'longer in {cpath or "the system memory"}')

    def __repr__(self) -> str:
        return f'<MMIO {self.index} of {self._device!r}>'


class IRQOut:
    """A sysbus device's IRQ output n (Device.irq_out[n])."""

    def __init__(self, device: 'Device', n: int):
        self._device = device
        self.index = n

    def connect(self, line: Optional[IRQ]) -> None:
        """Connect the output to line (an IRQ); None disconnects it."""
        dev = self._device
        if line is not None and not isinstance(line, IRQ):
            raise TypeError('line must be an IRQ (Device.gpio_in()) or None')
        dev._machine._check_thread('IRQOut.connect()')
        dev._machine._ext.sysbus_connect_irq(
            dev.handle, self.index, None if line is None else line.handle)

    def __repr__(self) -> str:
        return f'<IRQOut {self.index} of {self._device!r}>'


class _Ports:
    """Device.mmio and Device.irq_out: an indexable, sized view."""

    def __init__(self, device: 'Device', count: Callable[[], int],
                 make: Callable[['Device', int], Any], what: str):
        self._device = device
        self._count = count
        self._make = make
        self._what = what

    def __len__(self) -> int:
        return self._count()

    def __getitem__(self, n: int) -> Any:
        if isinstance(n, bool) or not isinstance(n, int):
            raise TypeError(f'{self._what} index must be an int')
        if not 0 <= n < len(self):
            raise IndexError(f'{self._device.type} has no {self._what} {n}')
        return self._make(self._device, n)

    def __iter__(self) -> Any:
        for n in range(len(self)):
            yield self._make(self._device, n)


class _Span:
    """The name and size of a region to map (add_register_block)."""

    __slots__ = ('name', 'size')

    def __init__(self, name: str, size: int):
        self.name = name
        self.size = size


class Device(_Wrapper):
    """
    A qdev device.  ``Device(typename, **props)`` creates an unrealized
    device (qdev_new; the wrapper owns the creation reference) inside
    the construction hook of this process's machine, and sets props
    (see `props`).  `Machine.attach` parents and realizes it; then its
    MMIO regions are mapped (``mmio[n].map``), its IRQ outputs connected
    (``irq_out[n].connect``).  `Bus.devices` wraps existing devices as
    views: they are inspected and wired, never attached or destroyed.

    KeyError for an unknown type, TypeError for one that is not an
    instantiable device type or is a CPU (use `Machine.add_cpu`),
    RuntimeError outside the hook or without a machine; the property
    errors of `props`.
    """

    def __init__(self, typename: str, **props: Any):
        machine = _live_machine()
        machine._check_thread('Device()')
        machine._check_hook('Device()')
        if not isinstance(typename, str):
            raise TypeError('typename must be a str')
        ext = machine._ext
        cls = ext.object_class_by_name(typename)
        if cls is not None and \
                ext.object_class_dynamic_cast(cls, 'cpu') is not None:
            raise TypeError(f'{typename!r} is a CPU type; use '
                            f'Machine.add_cpu()')
        handle = ext.qdev_new(typename)
        linked = False
        try:
            for name, value in props.items():
                _check_prop_value(ext, handle, name, value)
                linked |= _set_prop(ext, handle, name, value)
        except BaseException:
            # the last reference: the finalize releases any link set
            ext.object_unref(handle)
            raise
        self._init(machine, handle)
        if linked:
            machine._note_link_source(self)

    @classmethod
    def _wrap(cls, machine: 'Machine', handle: Any) -> 'Device':
        """A view of an existing device (Bus.devices); not a CPU."""
        ext = machine._ext
        if ext.object_class_dynamic_cast(ext.object_get_class(handle),
                                         'cpu') is not None:
            typename = ext.object_get_typename(handle)
            ext.object_unref(handle)
            raise TypeError(f'{typename!r} is a CPU; use Machine.cpus')
        dev = cls.__new__(cls)
        dev._init(machine, handle, view=True)
        return dev

    def _init(self, machine: 'Machine', handle: Any,
              view: bool = False) -> None:
        # the MMIO regions this wrapper mapped, index: container path
        # (None: the system memory, through sysbus); destroy() unmaps
        # them, resolving the container by its path
        self._mapped: Dict[int, Optional[str]] = {}
        # Machine.add_peripheral: the Python peripheral and its binding
        self._peripheral: Any = None
        self._binding: Any = None
        # Machine.add_register_block: the hook runner of a hooked block
        self._reg_hooks: Any = None
        # (line label, IRQ) of the input lines this wrapper handed out;
        # destroy() closes them
        self._lines: List[Any] = []
        # a view of a device this wrapper did not create: never attached
        # or destroyed through it
        self._view = view
        # attach() failed on a realize error: never attached again
        self._realize_failed = False
        super().__init__(machine, handle)

    def _check_owned(self, what: str) -> None:
        if self._view:
            raise ValueError(f'{what}: this wrapper is a view (Bus.devices) '
                             f'of a device it did not create')

    @property
    def path(self) -> Optional[str]:
        """The canonical QOM path, None if the device is not parented."""
        return self._machine._ext.object_get_canonical_path(self.handle)

    @property
    def type(self) -> str:
        return self._machine._ext.object_get_typename(self.handle)

    @property
    def realized(self) -> bool:
        return self._machine._ext.object_property_get_bool(self.handle,
                                                           'realized')

    @property
    def peripheral(self) -> Any:
        """
        The Python peripheral of `Machine.add_peripheral`, on the wrapper
        that call returned only; any other wrapper of the same device
        (one from ``m.sysbus.devices``, say) reports None.
        """
        self.handle  # pylint: disable=pointless-statement
        return self._peripheral

    @property
    def register_hooks(self) -> Any:
        """
        The `pyqemu.regblock.RegisterHooks` of a register block with
        runtime register/field hooks (`Machine.add_register_block`,
        U266), on the wrapper that call returned only; None otherwise.
        Its ``hook_state(id)``, ``failures`` and ``last_failure`` are
        for the caller to read outside a hook.
        """
        self.handle  # pylint: disable=pointless-statement
        return self._reg_hooks

    @property
    def props(self) -> _DeviceProps:
        """
        The QOM properties: read anytime, written before realize only.
        A link property (D65) reads as its target's canonical QOM path,
        or None if it is unset, and takes a `Region`, `View`, `Device`
        or QOM path str.  UnknownPropertyError (a KeyError) for an
        unknown name, TypeError for a value of the wrong type (a wrapper
        on a property that is not a link), ValueError for an integer out
        of the property's range or a write once realized.
        """
        return _DeviceProps(self)

    @property
    def mmio(self) -> _Ports:
        """The sysbus MMIO regions; TypeError for a non-sysbus device."""
        ext = self._machine._ext
        handle = self.handle
        ext.sysbus_mmio_count(handle)
        return _Ports(self, lambda: ext.sysbus_mmio_count(self.handle),
                      MMIO, 'MMIO region')

    @property
    def irq_out(self) -> _Ports:
        """
        The sysbus IRQ outputs; TypeError for a non-sysbus device.  A
        Python peripheral's are its ``IRQ_OUTPUTS`` once it is realized
        (U217).
        """
        ext = self._machine._ext
        handle = self.handle
        ext.sysbus_irq_count(handle)
        return _Ports(self, lambda: ext.sysbus_irq_count(self.handle),
                      IRQOut, 'IRQ output')

    def gpio_in(self, n: int, name: Optional[str] = None) -> IRQ:
        """
        The input GPIO line n (of the named list name); IndexError.  A
        Python peripheral's unnamed lines are its ``GPIO_INPUTS`` once it
        is realized (U300).
        """
        ext = self._machine._ext
        if name is None:
            handle = ext.qdev_get_gpio_in(self.handle, n)
        else:
            handle = ext.qdev_get_gpio_in_named(self.handle, name, n)
        line = IRQ(self._machine, handle)
        label = f'{"(unnamed)" if name is None else name}[{n}]'
        self._lines.append((label, weakref.ref(line)))
        return line

    def _connect_gpio_out(self, n: int, name: Optional[str],
                          line: Optional[IRQ]) -> None:
        """
        Connect the output GPIO line n of the list name (None: the
        unnamed list; sysbus IRQs are `irq_out`) to line, None
        disconnects (pyqemu.construct, U24).  IndexError if the device
        has no such line.  Private until a public GPIO output surface is
        decided.
        """
        if line is not None and not isinstance(line, IRQ):
            raise TypeError('line must be an IRQ or None')
        self._machine._check_thread('Device._connect_gpio_out()')
        self._machine._ext.qdev_connect_gpio_out_named(
            self.handle, name, n, None if line is None else line.handle)

    def clock_in(self, name: str) -> Clock:
        """The input clock name, to connect; KeyError if none."""
        handle = self._machine._ext.qdev_get_clock_in(self.handle, name)
        return Clock(self._machine, handle, self, name)

    def clock_out(self, name: str) -> Clock:
        """The output clock name; KeyError if none."""
        handle = self._machine._ext.qdev_get_clock_out(self.handle, name)
        return Clock(self._machine, handle)

    def bus(self, name: str) -> 'Bus':
        """The child bus name; KeyError if the device has none."""
        handle = self._machine._ext.qdev_get_child_bus(self.handle, name)
        return Bus(self._machine, handle)

    def reset(self) -> None:
        """Cold reset of the realized device and its child buses."""
        self._machine._check_thread('Device.reset()')
        self._machine._ext.device_cold_reset(self.handle)

    def destroy(self) -> None:
        """
        Remove the device from the machine and release the wrapper,
        inside the construction hook (before machine-ready) only: unmap
        the MMIO regions this wrapper mapped, unrealize, unparent, close
        the input lines this wrapper handed out.  RuntimeError after
        machine-ready (hot-unplug is not supported).  Refused before
        anything is changed: ValueError for a view (Bus.devices);
        RuntimeError for a device that is not a top-level device of the
        machine (/machine/<name> or /machine/unattached: an embedded
        child belongs to its parent), that provides a bus (its devices
        would be unrealized with it), whose MMIO region is mapped by
        another wrapper, is in a container this wrapper did not map it
        into or is the target of a mapped alias, which a region of it
        or of an embedded child (``/machine/mp/gic``) is the target of
        a `Machine.add_alias` alias for (U268: remove the alias first),
        or whose input line another device's output, or a handle other
        than this wrapper's lines, still references, or which a link
        property of another object points at or into (D65: an embedded
        child or a region of it included; any link in the QOM tree,
        however it was set, and the links of the not yet attached devices
        that this module set).  The mapped-alias
        check (``mr->mapped_via_alias``) also counts aliases that QEMU
        code outside this module made, which the high-level API cannot
        remove: such a device is refused conservatively.  The
        unrealize of a Python peripheral (`Machine.add_peripheral`)
        calls its ``unrealize()`` once and releases it; its regions no
        longer reach it.
        """
        m = self._machine
        ext = m._ext
        handle = self.handle
        m._check_thread('Device.destroy()')
        self._check_owned('Device.destroy()')
        if m._phase != 'hook':
            raise RuntimeError('Device.destroy() runs inside the construction '
                               'hook only (before machine-ready); hot-unplug '
                               'is not supported')
        path = self.path
        if path is not None and \
                path.rsplit('/', 1)[0] not in ('/machine',
                                               '/machine/unattached'):
            raise RuntimeError(f'{self.type} at {path} is not a top-level '
                               f'device of the machine; it is not destroyed')
        if ext.device_child_bus_count(handle):
            raise RuntimeError(f'{self.type} provides a bus; destroying it '
                               f'would unrealize the devices on it')
        own: Dict[str, int] = {}
        for label, ref in self._lines:
            line = ref()
            if line is not None and not line.closed:
                own[label] = own.get(label, 0) + 1
        held = [label for label, count in ext._gpio_in_refs(handle).items()
                if count > own.get(label, 0)]
        if held:
            raise RuntimeError(f'{self.type}: input lines '
                               f'{", ".join(held)} are still connected or '
                               f'held; disconnect them first')
        sysbus = ext.object_class_dynamic_cast(
            ext.object_get_class(handle), 'sys-bus-device') is not None
        if sysbus:
            for n in range(ext.sysbus_mmio_count(handle)):
                info = ext.sysbus_mmio_info(handle, n)
                mine = n in self._mapped
                if info['mapped'] and not (mine and
                                           self._mapped[n] is None):
                    raise RuntimeError(f'{self.type}: MMIO region {n} was '
                                       f'mapped by another wrapper')
                if info['contained'] and not info['mapped'] and \
                        not (mine and self._mapped[n] is not None and
                             self._mapped[n] == info['container']):
                    raise RuntimeError(f'{self.type}: MMIO region {n} is in '
                                       f'a container this wrapper did not '
                                       f'map it into')
                if info['aliased']:
                    raise RuntimeError(f'{self.type}: MMIO region {n} is the '
                                       f'target of a mapped alias; remove '
                                       f'the alias first')
        alias = ext._board_alias_holding(m.handle, handle)
        if alias is not None:
            raise RuntimeError(f'{self.type}: the alias {alias} shows a '
                               f'region of the device or of a child of '
                               f'it; remove the alias first')
        link = ext._board_link_holding(handle)
        for src in m._live_link_sources():
            if link is not None:
                break
            # a source outside the QOM tree (not attached, or a failed
            # attach) is not in the scan of the tree
            if src is not self and src.path is None:
                link = ext._board_link_holding(handle, src.handle)
        if link is not None:
            raise RuntimeError(f'{self.type}: the link property {link[1]} '
                               f'of {link[0] or "an unparented object"} '
                               f'points at the device or into it; clear '
                               f'or remove it first')
        # the checks passed: from here on, the device goes
        for _, ref in self._lines:
            line = ref()
            if line is not None:
                line.close()
        self._lines = []
        if sysbus:
            for n, cpath in sorted(self._mapped.items()):
                if cpath is None:
                    ext._sysbus_mmio_unmap(handle, n)
                else:
                    ext._mmio_unmap_in(handle, n, cpath)
        self._mapped = {}
        ext._device_quiesce_clocks(handle)
        if self.realized:
            ext.qdev_unrealize(handle)
        ext.object_unparent(handle)
        m._construction._forget_child(handle)
        self.close()

    def close(self) -> None:
        """
        Drop the wrapper's reference; idempotent.  The wrapper also lets
        go of what it holds for the device: the Python peripheral and
        its binding (``_binding``), or a register block's hook runner and
        its hook binding (``_binding`` holds either kind), so a wrapper
        kept past `Machine.close` does not keep them alive.  The
        device's own reference is a separate one, released by its
        unrealize (`destroy`), by `Machine.close` (qemu_cleanup() does
        not finalize devices, so the close releases it first: U229 for a
        peripheral, U274 for a hooked register block's binding and its
        runner; no hook runs after the close) or at finalize.
        """
        super().close()
        self._peripheral = None
        self._binding = None
        self._reg_hooks = None
        # U217: the machine's link-port record of this device goes too
        linked = self._machine._linked
        if any(e[1] is self for e in linked):
            self._machine._linked = [e for e in linked if e[1] is not self]

    def __repr__(self) -> str:
        if self.closed:
            return '<Device closed>'
        return f'<Device {self.type} {self.path}>'


class Bus(_Wrapper):
    """
    A qbus (BusState): `Machine.sysbus` or `Device.bus`.  Its parent
    device owns it; the wrapper holds one reference.
    """

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    @property
    def name(self) -> str:
        return self._machine._ext.bus_get_name(self.handle)

    @property
    def type(self) -> str:
        return self._machine._ext.object_get_typename(self.handle)

    @property
    def devices(self) -> List[Device]:
        """The devices on the bus, in plug order; each a new wrapper."""
        m = self._machine
        return [Device._wrap(m, h) for h in m._ext.bus_children(self.handle)]

    def reset(self) -> None:
        """Cold reset of the bus and its devices."""
        self._machine._check_thread('Bus.reset()')
        self._machine._ext.bus_cold_reset(self.handle)

    def __repr__(self) -> str:
        if self.closed:
            return '<Bus closed>'
        return f'<Bus {self.name} {self.type}>'


class CanBus(_Wrapper):
    """
    A QEMU CAN bus, the user-creatable ``can-bus`` object (D77 O12),
    made by `Machine.add_can_bus` as ``/objects/<name>``.  A CAN
    controller's ``canbus`` link property takes it (``Device(...,
    canbus=bus)``); `Machine.add_can_host` bridges it to the host.

    Lifetime: QOM's ``/objects`` holds it until the machine closes
    (``qemu_cleanup()`` unparents ``/objects``); a CAN bus is never
    deleted before (QEMU refuses it).  The wrapper holds one reference,
    released by `close` or `Machine.close`; the controllers' and hosts'
    links hold their own.
    """

    def __init__(self, machine: 'Machine', handle: Any, name: str):
        self._name = name
        super().__init__(machine, handle)

    @property
    def name(self) -> str:
        """The bus name, its id under ``/objects``."""
        return self._name

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    def __repr__(self) -> str:
        if self.closed:
            return '<CanBus closed>'
        return f'<CanBus {self._name}>'


class CanHost(_Wrapper):
    """
    A host CAN bridge on a `CanBus` (D77 O2 stage A, O12): the
    ``can-host-socketcan`` object, made by `Machine.add_can_host` as
    ``/objects/<name>``, connected to the host SocketCAN interface
    ``ifname`` once made.  Frames go both ways between the bus and the
    interface; the host interface is closed when ``qemu_cleanup()``
    unparents ``/objects`` (`Machine.close`).  The wrapper holds one
    reference, released by `close` or `Machine.close`.
    """

    def __init__(self, machine: 'Machine', handle: Any, name: str,
                 bus: CanBus, kind: str, ifname: str):
        self._name = name
        self._bus = bus
        self._kind = kind
        self._ifname = ifname
        super().__init__(machine, handle)

    @property
    def name(self) -> str:
        return self._name

    @property
    def bus(self) -> CanBus:
        return self._bus

    @property
    def kind(self) -> str:
        return self._kind

    @property
    def ifname(self) -> str:
        return self._ifname

    @property
    def path(self) -> Optional[str]:
        return self._machine._ext.object_get_canonical_path(self.handle)

    def __repr__(self) -> str:
        if self.closed:
            return '<CanHost closed>'
        return f'<CanHost {self._name} {self._kind}:{self._ifname}>'


class ChardevInfo:
    """
    Where a chardev of a machine can be reached (D80), from QEMU's own
    description of it: ``filename`` is what QMP ``query-chardev``
    reports (``pty:/dev/pts/3``, ``disconnected:unix:/run/c.sock,
    server=on``, ``disconnected:tcp:127.0.0.1:40123,server=on``,
    ``file``), the rest is parsed from it.  `Chardev.info` (in the
    process that built the machine) and `SpawnedMachine.chardevs` (in
    the coordinator) return it.  A snapshot: a socket's ``connected``
    and its peer change as clients come and go.

    - ``pty``: the pty device a terminal opens (``screen``, ``picocom``,
      ``minicom -p``), or None;
    - ``unix``: the path of a Unix socket server (``socat -,raw,echo=0
      UNIX-CONNECT:<path>``), or None.  QEMU does not escape the path
      in its description (``unix:<path>[,abstract=on][,tight=on]
      [,server=on]``), so the known option suffixes are removed from
      its right end: a path with commas is kept whole, but one that
      itself ends in such a suffix is ambiguous and comes back cut;
      `Chardev.host_path` is the exact one in the building process;
    - ``tcp``: ``(host, port)`` a TCP socket server listens on (the
      port QEMU bound for a requested port 0), or None;
    - ``connected``: for a socket, whether a client is attached; None
      for any other chardev.
    """

    __slots__ = ('name', 'filename', 'pty', 'unix', 'tcp', 'connected')

    def __init__(self, name: str, filename: str):
        self.name = name
        self.filename = filename
        self.pty: Optional[str] = None
        self.unix: Optional[str] = None
        self.tcp: Optional[tuple] = None
        self.connected: Optional[bool] = None
        rest = filename
        disconnected = rest.startswith('disconnected:')
        if disconnected:
            rest = rest[len('disconnected:'):]
        if rest.startswith('pty:'):
            self.pty = rest[len('pty:'):]
        elif rest.startswith('unix:'):
            # "unix:<path>[,abstract=on][,tight=on][,server=on]"
            # (chardev/char-socket.c): the path is not escaped, so only
            # the known option suffixes are taken off its right end
            path = rest[len('unix:'):]
            for suffix in (',server=on', ',tight=on', ',abstract=on'):
                if path.endswith(suffix):
                    path = path[:-len(suffix)]
            self.unix = path
            self.connected = not disconnected
        elif rest.startswith('tcp:'):
            addr = re.split(r'[, ]', rest[len('tcp:'):], maxsplit=1)[0]
            host, _, port = addr.rpartition(':')
            if host.startswith('[') and host.endswith(']'):
                host = host[1:-1]
            if host and port.isdigit():
                self.tcp = (host, int(port))
            self.connected = not disconnected
        elif rest == 'socket':
            self.connected = not disconnected

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ChardevInfo):
            return NotImplemented
        return (self.name, self.filename) == (other.name, other.filename)

    def __hash__(self) -> int:
        return hash((self.name, self.filename))

    def __repr__(self) -> str:
        return f'<ChardevInfo {self.name} {self.filename!r}>'


# D91: the gdb endpoint.  The stub's chardev id (gdbstub/system.c), the
# launcher's default-transport environment (pyqemu.cli --gdb,
# --gdb-wait), the AF_UNIX path limit (sun_path minus its NUL) and the
# accepted string grammar.
_GDB_CHARDEV = 'gdb'
GDB_ENV = 'PYQEMU_GDB'
GDB_WAIT_ENV = 'PYQEMU_GDB_WAIT'
GDB_TRANSPORTS = ('tcp', 'unix')
_UNIX_PATH_MAX = 107
_GDB_TCP = re.compile(r'tcp:(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9_.-]+):([0-9]+)\Z')
_TRUE_WORDS = ('1', 'on', 'yes', 'true')
_FALSE_WORDS = ('', '0', 'off', 'no', 'false')


def _is_loopback(host: str) -> bool:
    """Whether host names the loopback interface (no DNS lookup)."""
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_private_dir(path: str) -> None:
    """
    D91 GD5: the directory of a gdb Unix socket exists, belongs to this
    user and is not accessible to its group or others (0700).
    """
    try:
        st = os.stat(path)
    except OSError as exc:
        raise ValueError(f'gdb: the socket directory {path!r} does not '
                         f'exist') from exc
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError(f'gdb: {path!r} is not a directory')
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError(f'gdb: the socket directory {path!r} must belong '
                         f'to this user with mode 0700 (it is '
                         f'{stat.S_IMODE(st.st_mode):o}): the socket gives '
                         f'control of the machine')


class GdbEndpoint:
    """
    Where a machine's gdb stub listens (D91 GD2, GD5): exactly one of

    - ``tcp=(host, port)``: a TCP server; port 0 lets the kernel pick
      one (`Machine.gdb` reports it).  host must be a loopback address
      (``127.0.0.1``, ``::1``, ``localhost``) unless ``allow_remote``;
    - ``unix=path``: a Unix socket server; the directory must exist,
      belong to this user and have mode 0700, and path must not exist
      unless it is a socket (QEMU replaces it).  ``unix=True`` is a
      fresh path in a new 0700 directory under ``PYQEMU_STATE_DIR`` (or,
      when that is unset or not a directory, the temporary directory),
      removed when the machine closes;
    - ``chardev=name``: a ``socket`` chardev the build made with
      `Machine.add_chardev`, with no other frontend.  The same rules
      apply to it, checked once the build made it: a TCP chardev must
      listen on a loopback address, a Unix one must sit in this user's
      0700 directory, unless ``allow_remote``.

    ``wait=True`` keeps the VM stopped until a debugger continues it
    (gdb ``continue``) or, for a spawned machine, QMP ``cont`` (GD3).
    The endpoint is unauthenticated and is equivalent to the monitor:
    it can read and write guest memory and registers and run monitor
    commands, and under TCG it gives code execution in the QEMU process,
    so expose it only to trusted local users (GD5).  ``allow_remote``
    lifts the loopback and 0700-directory rules; it is a deliberate
    exposure.

    An endpoint is immutable once checked (AttributeError on
    assignment): a field changed after the checks would bypass them.
    """

    __slots__ = ('tcp', 'unix', 'chardev', 'wait', 'allow_remote', '_auto',
                 '_frozen')

    def __setattr__(self, name: str, value: Any) -> None:
        if getattr(self, '_frozen', False):
            raise AttributeError(f'GdbEndpoint is immutable: cannot set '
                                 f'{name}')
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        raise AttributeError(f'GdbEndpoint is immutable: cannot delete '
                             f'{name}')

    def __init__(self, *, tcp: Optional[tuple] = None,
                 unix: Any = None, chardev: Optional[str] = None,
                 wait: bool = False, allow_remote: bool = False):
        given = [k for k, v in (('tcp', tcp), ('unix', unix),
                                ('chardev', chardev)) if v is not None]
        if len(given) != 1:
            raise ValueError('GdbEndpoint takes exactly one of tcp=, unix= '
                             'and chardev=')
        for name, flag in (('wait', wait), ('allow_remote', allow_remote)):
            if not isinstance(flag, bool):
                raise TypeError(f'GdbEndpoint {name} must be a bool')
        self.tcp: Optional[tuple] = None
        self.unix: Optional[str] = None
        self.chardev: Optional[str] = None
        self.wait = wait
        self.allow_remote = allow_remote
        self._auto = False
        if tcp is not None:
            if not isinstance(tcp, tuple) or len(tcp) != 2:
                raise TypeError('GdbEndpoint tcp must be (host, port)')
            host, port = tcp
            if not isinstance(host, str) or \
                    not re.fullmatch(r'[A-Za-z0-9_.:-]+', host):
                raise ValueError(f'gdb: invalid TCP host {host!r} (an '
                                 f'empty host would listen on every '
                                 f'interface)')
            if isinstance(port, bool) or not isinstance(port, int):
                raise TypeError('GdbEndpoint port must be an int')
            if not 0 <= port <= 65535:
                raise ValueError(f'gdb: TCP port {port} is out of range')
            if not allow_remote and not _is_loopback(host):
                raise ValueError(f'gdb: {host!r} is not a loopback address; '
                                 f'the endpoint is unauthenticated and '
                                 f'equivalent to the monitor, pass '
                                 f'allow_remote=True to expose it')
            self.tcp = (host, port)
        elif unix is not None:
            if unix is True:
                self._auto = True
            else:
                if not isinstance(unix, (str, os.PathLike)):
                    raise TypeError('GdbEndpoint unix must be a path or True')
                path = os.fspath(unix)
                if not isinstance(path, str):
                    raise TypeError('GdbEndpoint unix must be a str path')
                path = os.path.abspath(path)
                # QEMU parses the device as "unix:PATH,server=on,..."
                # (a QemuOpts string): a comma or "=" in the path would
                # be parsed as an option, a NUL ends it
                bad = [c for c in (',', '=', '\0') if c in path]
                if bad:
                    raise ValueError(f'gdb: a Unix socket path with '
                                     f'{bad[0]!r} is refused (QEMU parses '
                                     f'it as an option): {path!r}')
                if len(path.encode()) > _UNIX_PATH_MAX:
                    raise ValueError(f'gdb: the Unix socket path is longer '
                                     f'than {_UNIX_PATH_MAX} bytes: '
                                     f'{path!r}')
                self.unix = path
        else:
            if not isinstance(chardev, str) or not _OBJECT_ID.match(chardev):
                raise ValueError(f'gdb: invalid chardev name {chardev!r}')
            if chardev == _QMP_CHARDEV:
                raise ValueError(f'gdb: the chardev {chardev!r} is the '
                                 f'machine\'s QMP monitor')
            self.chardev = chardev
        self._frozen = True

    def _check_host(self) -> None:
        """The host-side checks of a Unix path, before QEMU runs."""
        if self.unix is None:
            return
        _check_private_dir(os.path.dirname(self.unix))
        try:
            st = os.lstat(self.unix)
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(st.st_mode):
            raise ValueError(f'gdb: {self.unix!r} exists and is not a '
                             f'socket')

    def _resolve(self) -> tuple:
        """
        ``(endpoint, rundir)``: for ``unix=True`` a new endpoint with a
        fresh path in a new 0700 directory rundir (the caller removes it
        when the machine is gone), so one default endpoint never gives
        two machines one path; else (self, None).
        """
        if not self._auto:
            return self, None
        # PYQEMU_STATE_DIR (the launcher's per-user state root); when it
        # is unset or not an existing directory, silently the temporary
        # directory (tempfile.gettempdir()): the 0700 directory is what
        # protects the socket either way
        base = os.environ.get('PYQEMU_STATE_DIR') or tempfile.gettempdir()
        if not os.path.isdir(base):
            base = tempfile.gettempdir()
        # mkdtemp() creates the directory with mode 0700
        rundir = tempfile.mkdtemp(prefix='pyqemu-gdb-', dir=base)
        path = os.path.join(rundir, 'gdb.sock')
        if len(path.encode()) > _UNIX_PATH_MAX:
            os.rmdir(rundir)
            rundir = tempfile.mkdtemp(prefix='pyqemu-gdb-')
            path = os.path.join(rundir, 'gdb.sock')
        return (GdbEndpoint(unix=path, wait=self.wait,
                            allow_remote=self.allow_remote), rundir)

    @property
    def device(self) -> str:
        """The device string of QEMU's gdbserver_start() (-gdb)."""
        if self.tcp is not None:
            host, port = self.tcp
            if ':' in host:
                host = f'[{host}]'
            return f'tcp:{host}:{port}'
        if self.unix is not None:
            return f'unix:{self.unix},server=on,wait=off'
        if self.chardev is not None:
            return f'chardev:{self.chardev}'
        raise ValueError('gdb: the endpoint has no path yet')

    @property
    def label(self) -> str:
        """The id of the stub's chardev: ``gdb``, or the chardev name."""
        return self.chardev if self.chardev is not None else _GDB_CHARDEV

    def _config(self) -> Dict[str, Any]:
        """JSON for a spawned child (its unix=True already resolved)."""
        return {'tcp': None if self.tcp is None else list(self.tcp),
                'unix': self.unix, 'chardev': self.chardev,
                'wait': self.wait, 'allow_remote': self.allow_remote}

    @classmethod
    def _from_config(cls, config: Dict[str, Any]) -> 'GdbEndpoint':
        tcp = config.get('tcp')
        return cls(tcp=None if tcp is None else tuple(tcp),
                   unix=config.get('unix'), chardev=config.get('chardev'),
                   wait=config['wait'], allow_remote=config['allow_remote'])

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GdbEndpoint):
            return NotImplemented
        return self._config() == other._config() and \
            self._auto == other._auto

    def __hash__(self) -> int:
        return hash((self.tcp, self.unix, self.chardev, self.wait,
                     self.allow_remote, self._auto))

    def __repr__(self) -> str:
        where = (f'tcp={self.tcp!r}' if self.tcp is not None else
                 f'chardev={self.chardev!r}' if self.chardev is not None else
                 'unix=True' if self._auto else f'unix={self.unix!r}')
        return (f'GdbEndpoint({where}, wait={self.wait}, '
                f'allow_remote={self.allow_remote})')


def _check_gdb_chardev(chr_: 'Chardev') -> None:
    """
    D91 GD5 for a ``chardev:`` endpoint: the socket chardev listens on a
    loopback address (TCP, as QEMU describes it) or is a Unix socket in
    this user's 0700 directory (the path add_chardev was given).
    ValueError otherwise, and for one whose address cannot be verified;
    ``allow_remote=True`` skips the check.
    """
    hint = ('; the endpoint is unauthenticated and equivalent to the '
            'monitor, use GdbEndpoint(chardev=..., allow_remote=True) to '
            'expose it')
    if chr_.host_path is not None:
        try:
            _check_private_dir(os.path.dirname(
                os.path.abspath(chr_.host_path)))
        except ValueError as exc:
            raise ValueError(f'gdb: chardev:{chr_.name}: {exc}{hint}') \
                from exc
        return
    tcp = chr_.info().tcp
    if tcp is None:
        raise ValueError(f'gdb: chardev:{chr_.name}: cannot verify where '
                         f'it listens ({chr_.filename!r}){hint}')
    if not _is_loopback(tcp[0]):
        raise ValueError(f'gdb: chardev:{chr_.name} listens on {tcp[0]!r}, '
                         f'not a loopback address{hint}')


def _start_gdb_endpoint(value: Any) -> GdbEndpoint:
    """
    The endpoint argument of `SpawnedMachine.start_gdb()`: None is TCP
    127.0.0.1 port 0 (never the launcher default); otherwise the
    ``gdb=`` grammar (`_gdb_endpoint`), with the same refusals.  False
    is refused: it means no endpoint at launch, not "start one".
    """
    if value is None:
        return GdbEndpoint(tcp=('127.0.0.1', 0))
    if value is False:
        raise TypeError('start_gdb endpoint must be True, a str, a '
                        'GdbEndpoint or None (False means no endpoint at '
                        'launch)')
    if value is not True and not isinstance(value, (str, GdbEndpoint)):
        raise TypeError(f'start_gdb endpoint must be True, a str, a '
                        f'GdbEndpoint or None, not {type(value).__name__}')
    ep = _gdb_endpoint(value, True)
    if ep is None:
        raise TypeError('start_gdb endpoint must be True, a str, a '
                        'GdbEndpoint or None')
    return ep


def _is_chardev_prop_name(name: str) -> bool:
    """Whether a QOM property name is a qdev chardev property
    (DEFINE_PROP_CHR in hw/): ``chardev``, ``chardev0``..``chardev7``,
    ``chrA``, ``chrB``, ``chrdev``, ``serialN`` or ``parallel``.  A
    bare ``serial``/``serial-number`` or other unrelated string
    property is not one."""
    return bool(re.fullmatch(
        r'chardev[0-7]?|chrA|chrB|chrdev|serial[0-9]+|parallel', name))


def _hmp_arg(text: str) -> str:
    """text as one quoted HMP argument (monitor/hmp.c get_str())."""
    out = []
    for ch in text:
        if ch in ('\\', '"'):
            out.append('\\' + ch)
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        else:
            out.append(ch)
    return '"' + ''.join(out) + '"'


def gdb_default(env: Optional[Dict[str, str]] = None
                ) -> Optional[GdbEndpoint]:
    """
    The default gdb endpoint of a machine without ``gdb=`` (D91 GD1):
    from the launcher's ``PYQEMU_GDB`` (``tcp``: loopback port 0;
    ``unix``: a fresh socket in a new 0700 directory; unset or empty:
    none) and ``PYQEMU_GDB_WAIT`` (1/on/yes/true: ``wait=True``; read
    only when ``PYQEMU_GDB`` is set, so a stray inherited value alone
    changes nothing).  Each machine gets its own endpoint, never a fixed
    port or path.  ValueError for another value.
    """
    env = os.environ if env is None else env
    transport = env.get(GDB_ENV, '')
    if transport == '':
        return None
    wait_word = env.get(GDB_WAIT_ENV, '').lower()
    if wait_word not in _TRUE_WORDS + _FALSE_WORDS:
        raise ValueError(f'{GDB_WAIT_ENV}={env.get(GDB_WAIT_ENV)!r} is not '
                         f'a boolean')
    wait = wait_word in _TRUE_WORDS
    if transport == 'tcp':
        return GdbEndpoint(tcp=('127.0.0.1', 0), wait=wait)
    if transport == 'unix':
        return GdbEndpoint(unix=True, wait=wait)
    raise ValueError(f'{GDB_ENV}={transport!r}: expected one of '
                     f'{", ".join(GDB_TRANSPORTS)} (or unset)')


def _gdb_endpoint(value: Any, given: bool) -> Optional[GdbEndpoint]:
    """
    D91 GD2: the gdb= option as a `GdbEndpoint`, or None for no
    endpoint; checked before QEMU.  Without the option (given False) the
    launcher default (`gdb_default`); an explicit value wins, False and
    None included.  True is TCP 127.0.0.1 port 0; a str is
    ``tcp:HOST:PORT``, ``unix:PATH`` or ``chardev:NAME``.  QEMU's own
    -gdb spellings (``stdio``, ``tcp::PORT``, ``none``, options after a
    comma, a bare port) are refused.
    """
    if not given:
        return gdb_default()
    if value is None or value is False:
        return None
    if value is True:
        return GdbEndpoint(tcp=('127.0.0.1', 0))
    if isinstance(value, GdbEndpoint):
        return value
    if not isinstance(value, str):
        raise TypeError(f'gdb must be True, False, a str or a GdbEndpoint, '
                        f'not {type(value).__name__}')
    if value == 'stdio':
        raise ValueError("gdb='stdio' is refused: a spawned machine's stdio "
                         "is its captured output and QEMU's stdio stub "
                         "takes SIGINT; use a TCP or Unix socket")
    if value.startswith('tcp::'):
        raise ValueError(f'gdb={value!r} is refused: an empty host listens '
                         f'on every interface; use tcp:127.0.0.1:PORT')
    if value.startswith('unix:'):
        if value == 'unix:':
            raise ValueError("gdb='unix:' has no path; use unix:PATH or "
                             "GdbEndpoint(unix=True)")
        return GdbEndpoint(unix=value[len('unix:'):])
    if value.startswith('chardev:'):
        return GdbEndpoint(chardev=value[len('chardev:'):])
    match = _GDB_TCP.match(value)
    if match:
        host = match.group(1)
        if host.startswith('['):
            host = host[1:-1]
        return GdbEndpoint(tcp=(host, int(match.group(2))))
    raise ValueError(f'gdb={value!r} is not tcp:HOST:PORT, unix:PATH or '
                     f'chardev:NAME (raw -gdb strings are refused)')


class Chardev(_Wrapper):
    """
    A QEMU character device of this machine (D80, console option A),
    made by `Machine.add_chardev` as ``/chardevs/<name>``: a ``file``
    (log capture), a ``pty`` or a ``socket`` server (Unix or TCP) that an
    external terminal attaches to while the machine runs.  A device's
    ``chardev`` property takes it (``Device('stm32mp1-usart',
    chardev=chr)``, or its name); one chardev has one frontend (QEMU
    refuses a second).  `info` tells where to attach.

    Lifetime: QEMU's ``/chardevs`` holds it until the machine closes
    (``qemu_cleanup()`` unparents ``/chardevs``: the file is closed, the
    pty released, a Unix socket path unlinked); there is no removal
    before.  The wrapper holds one reference, released by `close` or
    `Machine.close`.  The I/O runs in QEMU's main loop: guest output to
    a file is written at once, a socket accepts its client and input
    reaches the guest only while the machine runs (`Machine.run`, or a
    spawned machine).
    """

    def __init__(self, machine: 'Machine', handle: Any, name: str,
                 kind: str, host_path: Optional[str]):
        self._name = name
        self._kind = kind
        self._host_path = host_path
        super().__init__(machine, handle)

    @property
    def name(self) -> str:
        """The chardev id (``/chardevs/<name>``)."""
        return self._name

    @property
    def kind(self) -> str:
        """``'file'``, ``'pty'`` or ``'socket'``."""
        return self._kind

    @property
    def path(self) -> Optional[str]:
        """The canonical QOM path, ``/chardevs/<name>``."""
        return self._machine._ext.object_get_canonical_path(self.handle)

    @property
    def host_path(self) -> Optional[str]:
        """
        The host path given to `Machine.add_chardev`: the output file, the
        Unix socket or the pty's symlink; None for a TCP socket or a pty
        without one.
        """
        return self._host_path

    @property
    def filename(self) -> str:
        """QEMU's description of it, as QMP ``query-chardev`` reports."""
        return self._machine._ext._chardev_filename(self.handle)

    def info(self) -> ChardevInfo:
        """Where to attach, now (`ChardevInfo`)."""
        return ChardevInfo(self._name, self.filename)

    @property
    def pty(self) -> Optional[str]:
        """The pty device of a ``pty`` chardev, else None."""
        return self.info().pty

    @property
    def tcp(self) -> Optional[tuple]:
        """``(host, port)`` of a TCP socket server, else None."""
        return self.info().tcp

    def __repr__(self) -> str:
        if self.closed:
            return '<Chardev closed>'
        return f'<Chardev {self._name} {self._kind}>'


class Netdev:
    """
    A network backend of this machine (D92 Q7, N3), made by
    `Machine.add_netdev` through QMP ``netdev_add``'s own path and named
    by its id only (no pointer to it crosses into Python).  A NIC's
    ``netdev`` property takes it (``Device('stm32mp1-eth', netdev=nd)``,
    or its id).  The net layer owns it until the machine closes
    (``qemu_cleanup()``, ``net_cleanup()``); there is no removal
    before.  `close` (or `Machine.close`) only marks the wrapper closed.
    """

    def __init__(self, machine: 'Machine', name: str, kind: str,
                 options: Dict[str, Any]):
        self._machine: Optional['Machine'] = machine
        self._name = name
        self._kind = kind
        self._options = options

    @property
    def closed(self) -> bool:
        return self._machine is None or self._machine._phase == 'closed'

    @property
    def name(self) -> str:
        """The netdev id."""
        return self._name

    @property
    def kind(self) -> str:
        """The netdev type (``'socket'``, ``'tap'``, ...)."""
        return self._kind

    @property
    def options(self) -> Dict[str, Any]:
        """The QAPI options it was made with, but ``id`` and ``type``
        (a copy)."""
        return json.loads(json.dumps(self._options))

    def close(self) -> None:
        """Mark the wrapper closed; the netdev stays.  Idempotent."""
        self._machine = None

    def __repr__(self) -> str:
        state = ' closed' if self.closed else ''
        return f'<Netdev {self._name} {self._kind}{state}>'


class _BlockNode:
    """
    A block node of this machine, named by its node name only (no
    pointer to it crosses into Python): `Drive` and `Image` (D81, D86).
    `read`, `write` and `size` run on the thread that built the machine
    with the BQL held: inside the hook or while the machine is not
    running (`Machine.run` hands the BQL to the main loop).  Each request
    runs to completion through a BlockBackend of the call's own that
    shares every permission, so a device attached to the node keeps it.
    """

    _kind = 'block node'

    def __init__(self, machine: 'Machine', name: str, path: str,
                 fmt: str, read_only: bool):
        self._machine: Optional['Machine'] = machine
        self._name = name
        self._path = path
        self._format = fmt
        self._read_only = read_only

    @property
    def closed(self) -> bool:
        return self._machine is None or self._machine._phase == 'closed'

    def _live(self, what: str) -> 'Machine':
        m = self._machine
        if m is None or m._phase == 'closed':
            raise ValueError(f'{type(self).__name__} is closed')
        m._check_thread(what)
        return m

    @property
    def name(self) -> str:
        """The block node name."""
        return self._name

    @property
    def path(self) -> str:
        """The (absolute) image file."""
        return self._path

    @property
    def format(self) -> str:
        """The image format, ``'qcow2'`` or ``'raw'``."""
        return self._format

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def size(self) -> int:
        """The media size in bytes (the image's virtual size)."""
        m = self._live(f'{type(self).__name__}.size')
        return m._ext._block_length(self._name)

    @staticmethod
    def _range(offset: int, size: int) -> None:
        for what, v in (('offset', offset), ('size', size)):
            if isinstance(v, bool) or not isinstance(v, int):
                raise TypeError(f'{what} must be an int')
            if v < 0:
                raise ValueError(f'{what} must not be negative')
        if offset + size > _UINT64_MAX:
            raise ValueError(f'offset {offset:#x} + size {size:#x} is past '
                             f'the 64-bit range')
        if size > _DRIVE_IO_LIMIT:
            raise ValueError(f'one access moves at most '
                             f'{_DRIVE_IO_LIMIT:#x} bytes')

    def read(self, offset: int, size: int) -> bytes:
        """
        ``size`` bytes at ``offset`` (unallocated qcow2 clusters, the gaps
        of generated media, read as zeroes; a qcow2 overlay reads through
        to its backing image).  TypeError/ValueError for a bad argument
        (at most 64 MiB a call, within 64 bits); the extension's
        QEMUError for a range past the end or an I/O error (the
        construction is not poisoned).
        """
        self._range(offset, size)
        m = self._live(f'{type(self).__name__}.read()')
        return m._ext._block_read(self._name, offset, size)

    def _write(self, offset: int, data: Any) -> Any:
        if isinstance(data, (int, str)):
            raise TypeError('data must be bytes-like')
        data = bytes(data)
        self._range(offset, len(data))
        m = self._live(f'{type(self).__name__}.write()')
        m._ext._block_write(self._name, offset, data)
        return m

    def allocation(self, offset: int = 0,
                   size: Optional[int] = None) -> List[tuple]:
        """
        The allocation map of ``size`` bytes at ``offset`` (default: to
        the end) in the node's own image, as ``(start, length,
        allocated)`` runs (``bdrv_is_allocated()``): an unallocated
        qcow2 cluster (a gap, or what an overlay leaves to its backing)
        is False.  Errors as `read`, without the 64 MiB limit.
        """
        m = self._live(f'{type(self).__name__}.allocation()')
        end = m._ext._block_length(self._name)
        if size is None:
            if isinstance(offset, bool) or not isinstance(offset, int):
                raise TypeError('offset must be an int')
            size = max(end - offset, 0)
        for what, v in (('offset', offset), ('size', size)):
            if isinstance(v, bool) or not isinstance(v, int):
                raise TypeError(f'{what} must be an int')
            if v < 0:
                raise ValueError(f'{what} must not be negative')
        if offset + size > _UINT64_MAX:
            raise ValueError(f'offset {offset:#x} + size {size:#x} is past '
                             f'the 64-bit range')
        stop = min(offset + size, end)
        runs: List[tuple] = []
        pos = offset
        while pos < stop:
            alloc, n = m._ext._block_allocated(self._name, pos, stop - pos)
            if n == 0:
                break
            if runs and runs[-1][2] == alloc and \
                    runs[-1][0] + runs[-1][1] == pos:
                runs[-1] = (runs[-1][0], runs[-1][1] + n, alloc)
            else:
                runs.append((pos, n, alloc))
            pos += n
        return runs


class Drive(_BlockNode):
    """
    A block node of this machine that serves media to a device (D81
    boot media), opened by `Machine.add_drive` through QMP
    ``blockdev-add``'s own path: a ``qcow2`` or ``raw`` image file.  A
    device's ``drive`` property takes it (``Device('sd-card',
    drive=d)``, or its name), which gives the device its own BlockBackend
    on the node; `read`, `write`, `size` and `allocation` reach the same
    node from Python (the media instance API the board's firmware
    loading builds on, D79).

    Lifetime: the QEMU monitor owns the node until the machine closes
    (``qemu_cleanup()`` closes every block node, ``bdrv_close_all()``,
    which flushes the image); there is no removal before.  A device on
    it releases its BlockBackend when it goes.  `close` (or
    `Machine.close`) only marks the wrapper closed.  Guest writes reach
    the image file (`path`) unless the drive is a ``snapshot`` (fresh
    run): then they go to a temporary qcow2 overlay (`overlay`, made by
    the in-house image API) that was unlinked as soon as QEMU opened it,
    and are gone when the machine closes, the image unchanged.
    """

    def __init__(self, machine: 'Machine', name: str, path: str,
                 fmt: str, read_only: bool, overlay: Optional[str]):
        super().__init__(machine, name, path, fmt, read_only)
        self._overlay = overlay

    def close(self) -> None:
        """Mark the wrapper closed; the node stays (`Drive`).  Idempotent."""
        self._machine = None

    @property
    def snapshot(self) -> bool:
        """Whether guest writes go to a temporary overlay (fresh run)."""
        return self._overlay is not None

    @property
    def overlay(self) -> Optional[str]:
        """
        The (already unlinked) path of the fresh-run overlay, or None;
        for diagnostics only, the file is no longer there.
        """
        return self._overlay

    def write(self, offset: int, data: Any) -> None:
        """
        Write the bytes-like ``data`` at ``offset`` and flush it: to the
        image, or to the fresh-run overlay of a ``snapshot`` drive.
        QEMUError for a read-only drive, a range past the end or an I/O
        error; TypeError/ValueError as `read`.
        """
        m = self._write(offset, data)
        m._ext._block_flush(self._name)

    def __repr__(self) -> str:
        if self.closed:
            return '<Drive closed>'
        return f'<Drive {self._name} {self._format}>'


class Image(_BlockNode):
    """
    An image file open through the in-house image API (D86):
    `Machine.open_image` opens it as a block node of QEMU's block layer
    (``blockdev-add``'s path, the qcow2/raw drivers), `Machine.
    create_image` creates one (``bdrv_img_create()``).  `write` allocates
    only the clusters it touches (a range never written stays an
    unallocated cluster, `allocation`) and is not flushed until `flush`
    or `close`; `read`/`size` as `Drive`.  This is how `pyqemu.media`
    generates boot media; no external tool is involved.

    Lifetime: the node is the monitor's until `close` (QMP
    ``blockdev-del``'s path: flushed and closed, the file released for
    a rename or another open) or the machine's close
    (``qemu_cleanup()``).  A device must not use it: serve media to a
    device with `Machine.add_drive`.  A context manager closes it.
    """

    def write(self, offset: int, data: Any) -> None:
        """
        Write the bytes-like ``data`` at ``offset``, unflushed; errors as
        `Drive.write`.
        """
        self._write(offset, data)

    def flush(self) -> None:
        """Flush the image file; QEMUError if it fails."""
        m = self._live('Image.flush()')
        m._ext._block_flush(self._name)

    def close(self) -> None:
        """
        Flush and close the node (``blockdev-del``); idempotent, and a
        no-op once the machine is closed.  QEMUError (the wrapper stays
        open) if QEMU refuses, e.g. an overlay still uses it.
        """
        m = self._machine
        if m is None:
            return
        if m._phase == 'closed':
            self._machine = None
            return
        m._check_thread('Image.close()')
        m._ext._blockdev_del(self._name)
        self._machine = None
        m._images.pop(self._name, None)

    def __enter__(self) -> 'Image':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        if self.closed:
            return '<Image closed>'
        return f'<Image {self._path} {self._format}>'


# The process's one live in-process Machine (D1: QEMU allows one machine
# per process, and Machine.local refuses a second), so that Device() can
# find it.  A weak reference, set by Machine._hook once the one-machine
# guard passed and cleared when the machine closes; it cannot couple two
# machines because there are never two.
_live: Optional['weakref.ref[Machine]'] = None


def _live_machine() -> 'Machine':
    m = None if _live is None else _live()
    if m is None or m._phase == 'closed':
        raise RuntimeError('no machine is under construction in this '
                           'process (Device() runs inside build)')
    return m


class _Props:
    """
    The machine's QOM properties: any is read anytime; only the
    WRITABLE_PROPS are written, before the hook, through props= (D27).
    """

    def __init__(self, machine: 'Machine'):
        self._machine = machine

    def __getitem__(self, name: str) -> Any:
        m = self._machine
        return _get_prop(m._ext, m.handle, name)

    def __setitem__(self, name: str, value: Any) -> None:
        m = self._machine
        _check_writable(name, value)
        if m._phase != 'preconfig':
            raise RuntimeError('machine properties are written before the '
                               'construction hook only: pass '
                               'Machine.local(..., props={...})')
        _set_prop(m._ext, m.handle, name, value)

    def __contains__(self, name: str) -> bool:
        try:
            self._machine._ext.object_property_get_type(
                self._machine.handle, name)
        except KeyError:
            return False
        return True


class Machine:
    """
    One pyqemu-board machine in this process (`Machine.local`).  See the
    module docstring; `Machine.spawn` returns a `SpawnedMachine`.
    """

    def __init__(self, _token: object = None):
        if _token is not _LOCAL_TOKEN:
            raise TypeError('use Machine.local() or Machine.spawn()')
        self._ext_module: Any = None
        self._construction: Any = None
        self._handle: Any = None
        self._wrappers: List['weakref.ref[_Wrapper]'] = []
        self._phase = 'new'
        self._ncpus = 0
        # D67: the configured CPU count (smp.cpus = smp.max_cpus)
        self._smp_cpus = _SMP_DEFAULT_CPUS
        self._ran = False
        self._thread = threading.get_ident()
        self._rtc: Optional[RTCPolicy] = None
        self._vclock: Any = None
        # U217: (name, Device, peripheral, handle, ((LinkPort, region),
        # ...)) of each add_peripheral() with link ports, for _ChildLink
        self._linked: List[Any] = []
        # D65: the Device wrappers whose link properties were set through
        # this module, for the ones outside the QOM tree, which
        # Device.destroy() checks besides the tree (pruned on use)
        self._link_sources: List['weakref.ref[Device]'] = []
        # D70: the shared memory windows handed to this instance (a
        # spawned child: Machine.spawn shared_memory=), by name
        self._shared: Dict[str, SharedWindow] = {}
        # D77 O12: the CAN buses and hosts this machine made, by their
        # /objects id (add_can_bus, add_can_host); per instance
        self._can: Dict[str, _Wrapper] = {}
        # D80: the chardevs this machine made (add_chardev), by their
        # /chardevs id; per instance
        self._chardevs: Dict[str, 'Chardev'] = {}
        # D81: the block nodes this machine opened (add_drive), by node
        # name; per instance
        self._drives: Dict[str, 'Drive'] = {}
        # D92 Q7: the netdevs this machine made (add_netdev), by id; per
        # instance
        self._netdevs: Dict[str, 'Netdev'] = {}
        # D86: the images open_image opened and not closed, by node name,
        # and the counter that names them; per instance
        self._images: Dict[str, 'Image'] = {}
        self._image_seq = 0
        # D91 GD6: the cpu-clusters add_cluster() made, by cluster id
        self._clusters: Dict[int, 'Cluster'] = {}
        # D91: the gdb endpoint (None: none), whether its stub runs, and
        # the 0700 directory made for a unix=True endpoint (removed at
        # close)
        self._gdb: Optional[GdbEndpoint] = None
        self._gdb_started = False
        self._gdb_dir: Optional[str] = None

    @property
    def _ext(self) -> Any:
        """
        The low-level extension, through which every wrapper of this
        module reaches QEMU; RuntimeError, before any C call, inside a
        Python peripheral callback on this thread (U29: a callback must
        not call QEMU or the wrappers; python-peripheral-api.md section
        5).  Pure Python attributes stay usable there.
        """
        self._check_callback()
        return self._ext_module

    def _check_callback(self) -> None:
        """
        RuntimeError inside a Python peripheral callback on this thread
        (U29).  `_ext` checks it on every use, as a backstop; a method
        that changes Python state before it reaches `_ext` (run, close,
        _teardown, `_Wrapper.close`) calls it first, so a refused call
        changes nothing.
        """
        ext = self._ext_module
        if ext is not None and ext._in_peripheral_callback():
            raise RuntimeError('a Python peripheral callback (realize, '
                               'reset, read, write, unrealize, link_event, '
                               'a link done, gpio_input) must not call '
                               'QEMU or the '
                               'pyqemu.board wrappers')

    @_ext.setter
    def _ext(self, ext: Any) -> None:
        self._ext_module = ext

    # Construction (P0-P5)

    @classmethod
    def local(cls, target: str, build: Callable[['Machine'], None],
              **opts: Any) -> 'Machine':
        """
        Build the machine in this process and return it, ready, with the
        VM stopped.  build(m) runs once, inside the construction hook,
        with this Machine.  Options, checked before QEMU is called:

        - datadir: the firmware directory (-L); default <build>/pc-bios
        - ram_size: bytes of main RAM (-m), a multiple of 8 KiB; `ram`
        - props: machine QOM properties from WRITABLE_PROPS (D27),
          set before the hook
        - rtc: a `pyqemu.rtc.RTCPolicy` (-rtc); default
          ``RTCPolicy()``, the emulated-timeline RTC from the host UTC
          time of this call (U48, D5); `rtc` reports it
        - icount: the ``-icount`` argument as a non-empty str (U47),
          passed through unchecked; none by default.  Lockstep needs
          ``shift=N,sleep=off`` (`pyqemu.sync.check_icount`), which
          `spawn` checks
        - cpus: the CPU count N in [1, 512], emitted as
          ``-smp cpus=N,maxcpus=N`` (D67); `Machine._smp_cpus` is the
          effective count (1 by default).  The hook must realize exactly
          that many CPUs; CPU hotplug is deferred, so there is no
          max_cpus option
        - tcg_thread: ``'single'`` or ``'multi'``, emitted as
          ``-accel tcg,thread=`` (D67); None leaves QEMU's auto default
          (MTTCG on for Arm when icount is off, RR with icount).  An
          explicit ``'multi'`` with icount is refused
        - gdb: a gdb endpoint (D91; module docstring): ``True``,
          ``'tcp:HOST:PORT'``, ``'unix:PATH'``, ``'chardev:NAME'`` or a
          `GdbEndpoint`; ``False``/``None`` for none.  Without it, the
          launcher default (`gdb_default`).  Checked before QEMU
          (``stdio``, raw ``-gdb`` strings, ``tcp::PORT`` and a
          non-loopback host without ``allow_remote`` are ValueError);
          the stub starts once the construction finished, and a stub
          QEMU cannot start (a port in use) is a QEMUError after the
          machine was closed.  `gdb` reports it
        - shared_memory: `pyqemu.shared.SharedMemory` objects or
          `SharedWindow` windows of them (D70), `shared_memory` inside build;
          their fds stay the caller's (the RAM regions map duplicates).
          ``spawn`` hands them to the child over ``pass_fds``

        If build raises, or a component fails to be instantiated inside
        it (D26, even if build catches the error), the extension's
        ConstructionError (a QEMUError) is raised from the cause after
        the partial machine is closed; it never runs.  Any
        failure after qemu_init() closes the machine (qemu_cleanup()):
        the process cannot host another one.
        """
        opts = dict(opts)
        shared = _shared_windows(opts.pop('shared_memory', None))
        return cls._local(target, build, opts, (),
                          {w.name: w for w in shared})

    @classmethod
    def _local(cls, target: str, build: Callable[['Machine'], None],
               opts: Dict[str, Any], extra_args: Sequence[str],
               shared: Optional[Dict[str, SharedWindow]] = None,
               start_gdb: bool = True) -> 'Machine':
        # P1, before the extension is imported
        module = _module_name(target)
        if not callable(build):
            raise TypeError('build must be callable')
        _check_opts(opts, _LOCAL_OPTS)
        checked = _validate_local(module, opts)
        m = cls(_LOCAL_TOKEN)
        m._shared = dict(shared or {})
        m._rtc = checked['rtc']
        m._smp_cpus = (checked['cpus'] if checked['cpus'] is not None
                       else _SMP_DEFAULT_CPUS)
        gdb = checked['gdb']
        try:
            if gdb is not None:
                # a unix=True endpoint gets its 0700 directory here; any
                # failure until the construction owns the teardown
                # removes it again
                # pylint: disable-next=protected-access
                gdb, m._gdb_dir = gdb._resolve()
                m._gdb = gdb
            # P0: the lazy extension import
            m._ext = importlib.import_module(module)
            m._construction = m._ext._Construction(
                m._hook, checked['datadir'],
                args=checked['args'] + list(extra_args),
                preconfig=lambda c: m._preconfig(c, checked['props']))
        except BaseException:
            m._remove_gdb_dir()
            raise
        m._build = build
        try:
            # P2-P5
            m._phase = 'initializing'
            m._construction.construct()
        except BaseException:
            m._phase = 'failed'
            m._teardown()
            raise
        m._phase = 'ready'
        if start_gdb and gdb is not None:
            try:
                m._start_gdb()
            except BaseException:
                m._phase = 'failed'
                m._teardown()
                raise
        return m

    def _remove_gdb_dir(self) -> None:
        """Remove the 0700 directory of a unix=True endpoint, once."""
        gdb_dir, self._gdb_dir = self._gdb_dir, None
        if gdb_dir is not None:
            shutil.rmtree(gdb_dir, ignore_errors=True)

    def _start_gdb(self) -> None:
        """
        D91: start the gdb stub on the machine's endpoint, once, on the
        constructed machine before it runs (where QEMU's -gdb starts it,
        after the board's init).  Runs after the construction, so every
        failure leaves a constructed machine that the caller closes:
        ValueError for a machine without a CPU, a ``chardev=`` that the
        build did not make as a socket or one that breaks the GD5 rules
        (checked in Python before the stub is asked to start);
        QEMUError when the stub or its chardev cannot be created (a TCP
        port in use, a chardev that already has a frontend).  A spawned
        child reports either as a ``setup`` failure, a LaunchError.
        """
        self._check_thread('gdb start')
        self._check_ready('gdb start')
        gdb = self._gdb
        if gdb is None or self._gdb_started:
            return
        if self._ran:
            raise RuntimeError('gdb: the stub starts before run()')
        ext = self._ext
        first_cpu = ext.qemu_get_cpu(0)
        if first_cpu is None:
            raise ValueError('gdb: the machine has no CPU, so it cannot have '
                             'a gdb endpoint (QEMU refuses one); pass '
                             'gdb=False, also to override the launcher\'s '
                             '--gdb default')
        # only a presence check: release the new reference at once
        if not first_cpu.released:
            ext.object_unref(first_cpu)
        if gdb.chardev is not None:
            chr_ = self._chardevs.get(gdb.chardev)
            if chr_ is None or chr_.kind != 'socket':
                raise ValueError(f'gdb: chardev:{gdb.chardev} is not a '
                                 f'socket chardev made by add_chardev() '
                                 f'in build')
            if not gdb.allow_remote:
                _check_gdb_chardev(chr_)
        self._ext._gdb_start(gdb.device)
        self._gdb_started = True

    @property
    def gdb(self) -> Optional['ChardevInfo']:
        """
        Where the machine's gdb stub listens (D91 GD4): the `ChardevInfo`
        of its chardev (``gdb``, or the ``chardev=`` one) with the bound
        TCP port or the Unix path and whether a debugger is connected,
        or None without a gdb endpoint.  A snapshot.
        """
        if self._gdb is None or not self._gdb_started:
            return None
        filename = self._ext._chardev_label_filename(self._gdb.label)
        if filename is None:
            return None
        return ChardevInfo(self._gdb.label, filename)

    @property
    def gdb_endpoint(self) -> Optional[GdbEndpoint]:
        """The resolved gdb endpoint this machine was built with, or
        None (a ``unix=True`` one carries its generated path)."""
        return self._gdb

    def _preconfig(self, construction: Any, props: Dict[str, Any]) -> None:
        # P3, after qemu_init(), before the hook: -preconfig phase
        self._handle = construction.machine
        self._phase = 'preconfig'
        for name, value in props.items():
            self.props[name] = value
        self._phase = 'initializing'

    def _hook(self, construction: Any) -> None:
        # P4, inside the hook: build(m).  Device() finds the machine here;
        # set only now, past the one-machine guard of construct(), so a
        # refused nested Machine.local() cannot replace it.
        global _live  # pylint: disable=global-statement
        _live = weakref.ref(self)
        self._phase = 'hook'
        try:
            self._build(self)
            # D91 GD6: the clusters build did not realize itself, each
            # before its CPUs
            self._realize_clusters()
        finally:
            self._phase = 'initializing'

    def _check_hook(self, what: str) -> None:
        if self._phase != 'hook':
            raise RuntimeError(f'{what} runs inside the construction hook '
                               f'(build) only')

    def _check_ready(self, what: str) -> None:
        if self._phase != 'ready':
            raise RuntimeError(f'{what} needs a ready machine; the machine '
                               f'is {self._phase}')

    def _note_link_source(self, dev: 'Device') -> None:
        """Record dev, whose link properties were set (D65)."""
        if not any(r() is dev for r in self._link_sources):
            self._link_sources.append(weakref.ref(dev))

    def _live_link_sources(self) -> List['Device']:
        """The recorded link sources still open; prunes the others."""
        live = [r() for r in self._link_sources]
        live = [d for d in live if d is not None and not d.closed]
        self._link_sources = [weakref.ref(d) for d in live]
        return live

    def _register(self, wrapper: _Wrapper) -> None:
        self._wrappers = [w for w in self._wrappers if w() is not None]
        self._wrappers.append(weakref.ref(wrapper))

    # Inside the hook

    def add_cpu(self, typename: str, cluster: Optional['Cluster'] = None,
                **props: Any) -> CPU:
        """
        Create, configure and realize a CPU of the QOM type typename,
        parented as /machine/cpu[n] and registered with the system
        reset.

        With cluster (a `Cluster` of this machine, `add_cluster`; D91
        GD6) the CPU is parented as ``<cluster>/cpu[k]`` instead and its
        realize is deferred: the cluster must realize first, with all
        its CPUs as children, or TCG keeps the CPU out of the cluster
        (``cluster_index`` is read when the vCPU starts).  The CPU is
        realized by `Cluster.realize`, or when build returns; until then
        it has no index, registers or GPIO lines, and its realize errors
        surface there.  A clustered CPU counts towards the smp limit
        when it is added.

        KeyError for an unknown type, UnknownPropertyError (a
        KeyError) for an unknown property, TypeError for a type that is
        not a CPU, and RuntimeError once the machine's configured smp
        max_cpus CPUs are realized (``cpus=N``, i.e. ``-smp
        cpus=N,maxcpus=N``; D67).  The count is of realized CPUs; a
        failed realize does not consume the slot, and on Arm it is
        before the vCPU thread registers a TCG context, so a retry
        cannot trip the TCG assertion.  The hook must realize exactly
        smp.cpus CPUs; pyqemu_board_init fails the hook otherwise.

        A failed realize is a construction failure (D26): RealizeError
        is raised here, and the construction is poisoned whatever build
        does next, so Machine.local raises ConstructionError and the
        machine never runs.  The CPU is unparented, so machine-ready
        does not find an unrealized device, but not freed: realize has
        put it on QEMU's global CPU list, which holds no reference, so
        its reference is leaked for the life of the process.

        A link property takes a `Region`, `View` or `Device` (D65), set
        before realize with object_property_set_link(), so a strong link
        (a CPU's ``memory``, an Arm CPU's ``secure-memory``) holds its
        target: ``m.add_cpu(t, memory=ns, **{'secure-memory': s})``.  A
        region must live as long as the machine (ValueError for a
        device's region).  A CPU whose realize fails has its links
        cleared before it is leaked.
        """
        self._check_thread('add_cpu()')
        self._check_hook('add_cpu()')
        if cluster is not None:
            if not isinstance(cluster, Cluster):
                raise TypeError(f'cluster must be a Cluster, not '
                                f'{type(cluster).__name__}')
            if cluster._machine is not self or cluster.closed:
                raise ValueError('cluster is not an open cluster of this '
                                 'machine')
            if cluster.realized:
                raise ValueError(f'cluster {cluster.id} is realized; add '
                                 f'its CPUs before Cluster.realize()')
        ext = self._ext
        cls = ext.object_class_by_name(typename)
        if cls is None:
            raise KeyError(f'no QOM type {typename!r}')
        if ext.object_class_dynamic_cast(cls, 'cpu') is None:
            raise TypeError(f'{typename!r} is not a CPU type')
        max_cpus = ext._board_smp_max_cpus(self.handle)
        if self._ncpus + self._pending_cpus() >= max_cpus:
            raise RuntimeError(f'add_cpu(): the pyqemu-board machine is '
                               f'configured for at most {max_cpus} CPUs '
                               f'(-smp maxcpus)')
        handle = ext.object_new(typename)
        links: List[str] = []
        try:
            for name, value in props.items():
                if _set_prop(ext, handle, name, value):
                    links.append(name)
            if cluster is not None:
                # GD6: a child of the unrealized cluster; realized after it
                self._construction._add_child(
                    f'cpu[{len(cluster._cpus)}]', handle,
                    parent=cluster.handle)
                cpu = CPU(self, handle)
                cluster._cpus.append((cpu, links))
                return cpu
            self._construction._add_child(f'cpu[{self._ncpus}]', handle)
            self._realize_cpu(handle, links)
        except BaseException:
            if not handle.released:
                ext.object_unref(handle)
            raise
        return CPU(self, handle)

    def _pending_cpus(self) -> int:
        """The CPUs added to clusters that are not realized yet."""
        return sum(len(c._cpus) for c in self._clusters.values()
                   if not c._realized)

    def _realize_cpu(self, handle: Any, links: List[str]) -> None:
        """
        Realize the parented CPU handle and register it with the system
        reset; a failure poisons the construction (D26) and leaks the
        CPU (see add_cpu).  The caller keeps its reference.
        """
        ext = self._ext
        try:
            ext.qdev_realize(handle)
        except BaseException as exc:
            # D26: poison first, so that nothing below can skip it
            self._construction._poison(exc)
            ext.object_unparent(handle)
            # D65: the leaked CPU, outside the QOM tree, must not
            # keep a link into an object that goes later.  Not
            # tested: a failed CPU realize poisons the construction
            # (D26), so Machine.local raises and closes the machine
            # before any later Device.destroy could be refused or
            # allowed by this link; only the clearing itself runs.
            for name in links:
                try:
                    ext.object_property_set_link(handle, name, None)
                except Exception:  # pylint: disable=broad-except
                    pass
            ext._object_leak(handle)
            raise
        ext.qemu_register_resettable(handle)
        self._ncpus += 1

    def _adopt_cpu(self, dev: 'Device', child: str = 'cpu') -> CPU:
        """
        The CPU that the realized device dev created itself as its QOM
        child ``child`` (U506: ``armv7m`` makes its M-profile CPU, with
        the NVIC it needs, at its own realize), adopted as if `add_cpu`
        had made it: counted towards the configured smp CPUs (D67) and
        registered with the system reset (armv7m leaves that to the
        board, as armv7m_load_kernel() does for C boards).  Returns a
        new `CPU` wrapper with its own reference.  Inside the
        construction hook only.  ValueError if dev is not realized or
        has no such CPU child; RuntimeError if the machine already has
        its configured number of CPUs.  Private: the armv7m lowering's
        (pyqemu.construct), until a public surface is decided.
        """
        self._check_thread('Machine._adopt_cpu()')
        self._check_hook('Machine._adopt_cpu()')
        if not isinstance(dev, Device) or dev._machine is not self:
            raise TypeError('dev must be a Device of this machine')
        if not dev.realized:
            raise ValueError(f'{dev.type}: not realized, so it has no CPU '
                             f'yet')
        ext = self._ext
        want = f'{dev.path}/{child}'
        index = 0
        while True:
            handle = ext.qemu_get_cpu(index)
            if handle is None:
                raise ValueError(f'{dev.type} at {dev.path} has no CPU '
                                 f'child {child!r}')
            if ext.object_get_canonical_path(handle) == want:
                break
            ext.object_unref(handle)
            index += 1
        max_cpus = ext._board_smp_max_cpus(self.handle)
        if self._ncpus + self._pending_cpus() >= max_cpus:
            ext.object_unref(handle)
            raise RuntimeError(f'{want}: the pyqemu-board machine is '
                               f'configured for at most {max_cpus} CPUs '
                               f'(-smp maxcpus)')
        try:
            ext.qemu_register_resettable(handle)
        except BaseException:
            ext.object_unref(handle)
            raise
        self._ncpus += 1
        return CPU(self, handle)

    def add_cluster(self, cluster_id: Optional[int] = None) -> 'Cluster':
        """
        Create an unrealized QEMU ``cpu-cluster`` (D91 GD6) as
        ``/machine/cluster[<id>]`` and return its `Cluster`; inside the
        construction hook only.  cluster_id is in [0, MAX_CLUSTERS) =
        [0, 255) (TCG keeps it in 8 bits) and unique in the machine; by
        default the lowest free one.  Add its CPUs with
        ``add_cpu(typename, cluster=c)``, then `Cluster.realize` (or let
        build return).  A cluster groups identical CPUs with the same
        view of memory: TCG keys its translated code on the cluster, so
        CPUs of different types or memory views belong to different
        clusters, and each cluster is a separate inferior (GDB process,
        pid = cluster id + 1) on the machine's gdb endpoint; CPUs in no
        cluster form one more.  KeyError if the target has no
        ``cpu-cluster`` type; ValueError/TypeError for a bad id, all
        before QEMU is called.
        """
        self._check_thread('add_cluster()')
        self._check_hook('add_cluster()')
        if cluster_id is None:
            cluster_id = next((i for i in range(MAX_CLUSTERS)
                               if i not in self._clusters), None)
            if cluster_id is None:
                raise ValueError(f'add_cluster(): all {MAX_CLUSTERS} '
                                 f'cluster ids are in use')
        elif isinstance(cluster_id, bool) or not isinstance(cluster_id, int):
            raise TypeError('cluster_id must be an int')
        if not 0 <= cluster_id < MAX_CLUSTERS:
            raise ValueError(f'cluster_id {cluster_id} is not in '
                             f'[0, {MAX_CLUSTERS})')
        if cluster_id in self._clusters:
            raise ValueError(f'cluster id {cluster_id} is already used')
        ext = self._ext
        if ext.object_class_by_name(_CLUSTER_TYPE) is None:
            raise KeyError(f'this target has no {_CLUSTER_TYPE!r} type')
        handle = ext.object_new(_CLUSTER_TYPE)
        try:
            ext.object_property_set_uint(handle, 'cluster-id', cluster_id)
            self._construction._add_child(f'cluster[{cluster_id}]', handle)
        except BaseException:
            ext.object_unref(handle)
            raise
        cluster = Cluster(self, handle, cluster_id)
        self._clusters[cluster_id] = cluster
        return cluster

    @property
    def clusters(self) -> List['Cluster']:
        """The clusters `add_cluster` made, by id."""
        return [self._clusters[i] for i in sorted(self._clusters)]

    def _realize_clusters(self) -> None:
        """When build returns: realize every cluster it left unrealized."""
        for cluster_id in sorted(self._clusters):
            cluster = self._clusters[cluster_id]
            if not cluster._realized:
                cluster.realize()

    def add_ram(self, name: str, base: int, size: int,
                priority: Optional[int] = None,
                container: Optional[Region] = None) -> Region:
        """
        Allocate size bytes of RAM, owned by the machine, and map it at
        base in the system memory, or at offset base in the container
        `Region` container.  base is a multiple of 4 KiB (pyqemu's
        _REGION_ALIGN, not the target page size); with container, base
        is the offset in it (the container's own address is not
        checked).  size is any positive int: QEMU rounds the RAM block
        up to max(host page, TARGET_PAGE_SIZE) while the region, and so
        the guest-visible range, keeps size.  priority and container as
        for `add_container`: without priority, ValueError for an overlap
        with a mapped region of the same container; with priority, the
        region may overlap.  The container lives as long as the machine
        (a device's region is refused).
        ValueError for a bad name, a misaligned or wrapping range or one
        that does not fit in container; QEMUError if the allocation
        fails (a RAM block of that name exists).  The region lives as
        long as the machine (`Region.unmap` takes it out of the memory
        map; it is never removed).
        """
        self._check_thread('add_ram()')
        self._check_hook('add_ram()')
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid RAM name {name!r}')
        _check_range(base, size)
        if base % _REGION_ALIGN:
            raise ValueError(f'RAM {name}: base must be a multiple of '
                             f'{_REGION_ALIGN:#x}')
        return self._add_region('ram', name, base, size, priority,
                                container)

    def add_rom(self, name: str, base: int, size: int,
                priority: Optional[int] = None,
                container: Optional[Region] = None) -> Region:
        """
        Allocate size bytes of ROM, owned by the machine, and map it at
        base in the system memory, or at offset base in the container
        `Region` container.  ROM is RAM the guest cannot write
        (memory_region_init_rom()); it starts zeroed, keeps its contents
        over a reset and migrates like RAM; QEMU's loaders write it
        (address_space_write_rom(), `Memory.write_rom`).  priority and
        container as for `add_container` (a device's region is refused
        as container); base is a multiple of 4 KiB and size any
        positive int, as for `add_ram`.  The region lives as long as the
        machine (`Region.unmap` takes it out of the memory map; it is
        never removed).
        """
        self._check_thread('add_rom()')
        self._check_hook('add_rom()')
        _check_range(base, size)
        if base % _REGION_ALIGN:
            raise ValueError(f'ROM {name}: base must be a multiple of '
                             f'{_REGION_ALIGN:#x}')
        return self._add_region('rom', name, base, size, priority,
                                container)

    def add_container(self, name: str, base: int, size: int,
                      priority: Optional[int] = None,
                      container: Optional[Region] = None) -> Region:
        """
        Create an empty container region of size bytes, owned by the
        machine, and map it at base in the system memory, or at offset
        base in the container `Region` container.  It holds the regions
        mapped into it: `add_ram`, `add_rom`, `add_alias` or
        `add_container` with container=, `MMIO.map` and
        `add_register_block` with container=, at offsets relative to it;
        an access that hits none of them is unassigned.  Without
        priority, ValueError for an overlap with a mapped region of the
        same container (QEMU accepts one silently);
        with priority, the region may overlap.  ValueError for a bad
        name, a wrapping range, a range that does not fit in container
        or a container that is an alias or does not live as long as the
        machine: container is the system memory, `Machine.ram`, a
        region of this machine (`add_ram`, `add_rom`, `add_container`)
        or a `View` (`add_view`, D65);
        a device's region is refused, since its device's finalize would
        drop the new region from it silently (U268).  The region lives
        as long as the machine (U256), or until `Region.remove` once it
        is empty (U270).
        """
        self._check_thread('add_container()')
        self._check_hook('add_container()')
        return self._add_region('container', name, base, size, priority,
                                container)

    def add_alias(self, name: str, base: int, target: Region,
                  offset: int = 0, size: Optional[int] = None,
                  priority: Optional[int] = None,
                  container: Optional[Region] = None) -> Region:
        """
        Map a window on [offset, offset + size) of the `Region` target
        (size defaults to the rest of target) at base in the system
        memory, or at offset base in the container `Region` container
        (memory_region_init_alias()); the alias is owned by the machine
        and a ROM stays read-only through it.  priority and container
        as for `add_container`.  The target is a region of this machine
        (`add_ram`, `add_rom`, `add_container`, `add_alias`), `Machine.ram`
        or a device's region (a ``dev.mmio[n]`` region as
        ``Region(m, path)``, U268); an ownerless region (the system
        memory) is refused (QEMUError), as is a target that contains
        container (QEMU would recurse rendering it).  An alias of a
        region the machine does not own holds a reference on the
        target's owner until the alias is removed (`Region.remove`) or
        the machine is finalized, and `Device.destroy` of an aliased
        device is refused while the alias exists.  TypeError for an
        offset that is not an int, or a size that is not an int or
        None; ValueError for a window outside target.  The region
        lives as long as the machine, or until `Region.remove` (U270).
        """
        self._check_thread('add_alias()')
        self._check_hook('add_alias()')
        if not isinstance(target, Region):
            raise TypeError('target must be a Region')
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError('offset must be an int')
        if size is not None and (isinstance(size, bool) or
                                 not isinstance(size, int)):
            raise TypeError('size must be an int')
        tsize = target.size
        if offset < 0 or offset >= tsize:
            raise ValueError(f'alias {name}: offset {offset:#x} is outside '
                             f'the target {target.path} (size {tsize:#x})')
        if size is None:
            size = tsize - offset
        _check_range(base, size)
        if offset + size > tsize:
            raise ValueError(f'alias {name}: window {offset:#x}+{size:#x} '
                             f'is outside the target {target.path} '
                             f'(size {tsize:#x})')
        region = self._add_region('alias', name, base, size, priority,
                                  container, target.path, offset)
        region._flush_size = size  # pylint: disable=protected-access
        return region

    @property
    def shared_memory(self) -> Dict[str, SharedWindow]:
        """
        The shared memory windows handed to this instance by
        ``Machine.spawn(shared_memory=)`` (D70), by name (a copy); empty
        for a local machine.  Their ``fd`` is valid inside build only:
        the child closes its inherited copies once the construction
        ended.
        """
        return dict(self._shared)

    def add_shared_ram(self, name: str, base: Optional[int], size: int,
                       fd: Any = None, path: Optional[str] = None,
                       offset: int = 0, priority: Optional[int] = None,
                       container: Optional[Region] = None) -> Region:
        """
        Map size bytes of shared RAM (D60, D70): [offset, offset + size)
        of the file behind fd, with RAM_SHARED, so that every process
        mapping the same file sees the same bytes.  fd is a
        `SharedWindow` (``Machine.shared_memory[name]`` in a spawned
        child, or ``SharedMemory.window()``), whose window is the
        permitted range (offset is relative to it, and a range outside
        it is a ValueError), a `SharedMemory` (its whole file), or an
        int file descriptor that this machine does not take over (the
        region maps a duplicate; the C side refuses a range outside the
        file with a QEMUError).  path= (a shared file) raises
        NotImplementedError until the shared-file wave (D70); memfd
        only today.

        base, priority and container as for `add_ram`; base None creates
        the region unmapped (container and priority None): a backing
        that `add_alias` windows show, as the IR's ``shared_memory``
        lowering does.  size and offset are multiples of the host page
        size (`pyqemu.shared.PAGE_SIZE`) and of 4 KiB.

        The region is not migrated, and from now on migrate and
        savevm/snapshot-save of this machine fail with an explicit
        error.  Another process's writes never invalidate this
        process's translated code: executing from shared RAM needs
        `flush_code` (or ``PeripheralHandle.flush_code``) at a release
        point.  The region lives as long as the machine.
        """
        self._check_thread('add_shared_ram()')
        self._check_hook('add_shared_ram()')
        if path is not None:
            raise NotImplementedError(
                'add_shared_ram(path=): a shared file is the later '
                'Windows/shared-file wave (D60, D70); pass fd= (memfd)')
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid shared RAM name {name!r}')
        if isinstance(size, bool) or not isinstance(size, int):
            raise TypeError('size must be an int')
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError('offset must be an int')
        align = max(PAGE_SIZE, _REGION_ALIGN)
        if size <= 0 or offset < 0 or size % align or offset % align:
            raise ValueError(f'shared RAM {name}: size {size:#x} and offset '
                             f'{offset:#x} must be positive multiples of '
                             f'{align:#x}')
        if isinstance(fd, SharedMemory):
            fd = fd.window()
        if isinstance(fd, SharedWindow):
            if offset + size > fd.size:
                raise ValueError(f'shared RAM {name}: {offset:#x}+{size:#x} '
                                 f'is outside the window of {fd.size:#x} '
                                 f'bytes permitted for shared memory '
                                 f'{fd.name}')
            fd_offset = fd.offset + offset
            fdno = fd.fd
        elif fd is None:
            raise TypeError('add_shared_ram() needs fd= (or path=)')
        elif isinstance(fd, bool) or not isinstance(fd, int):
            raise TypeError(f'fd must be a SharedWindow, a SharedMemory or '
                            f'an int, not {type(fd).__name__}')
        elif fd < 0:
            raise ValueError(f'invalid file descriptor {fd}')
        else:
            fd_offset, fdno = offset, fd
        if base is None:
            if priority is not None or container is not None:
                raise ValueError(f'shared RAM {name}: an unmapped region '
                                 f'(base None) has no priority or container')
            region = self._add_region('shared_ram', name, 0, size, None,
                                      None, fd=fdno, fd_offset=fd_offset,
                                      map=False)
        else:
            _check_range(base, size)
            if base % _REGION_ALIGN:
                raise ValueError(f'shared RAM {name}: base must be a '
                                 f'multiple of {_REGION_ALIGN:#x}')
            region = self._add_region('shared_ram', name, base, size,
                                      priority, container, fd=fdno,
                                      fd_offset=fd_offset)
        region._flush_size = size  # pylint: disable=protected-access
        return region

    def flush_code(self, region: Region, offset: int = 0,
                   size: Optional[int] = None) -> None:
        """
        The explicit code flush of shared RAM (D70): invalidate the
        translated code of [offset, offset + size) of region (size
        defaults to the rest), a region of `add_shared_ram` or an
        `add_alias` window of one.  Call it at a release point (a link
        barrier, a release-from-hold) before a vCPU executes code
        another process wrote: nothing invalidates it automatically.
        On the thread that built the machine, inside build or once it
        is ready; inside a Python peripheral callback use
        ``PeripheralHandle.flush_code``, committed when the callback
        returns.  QEMUError for another region or a range outside it.
        """
        self._check_thread('flush_code()')
        if self._phase not in ('hook', 'ready'):
            raise RuntimeError(f'flush_code() needs a machine in build or '
                               f'ready; the machine is {self._phase}')
        if not isinstance(region, Region):
            raise TypeError('region must be a Region')
        offset, size = _flush_range(region, offset, size)
        self._ext._board_flush_code(self.handle, region.path, offset, size)

    def _add_boot_image(self, addr: int, data: bytes) -> None:
        """
        Direct boot (D69 amendment 2B): write data at addr of the system
        memory now and again at every system reset, as QEMU's ROM blobs
        are (RAM and ROM alike; bytes that land on MMIO are skipped), so
        a reset restores a kernel, initrd or DTB that the guest
        overwrote.  The machine keeps a copy.  Inside the construction
        hook only; QEMUError for a failed write.  Private: the
        direct-boot lowering's (pyqemu.construct).
        """
        self._check_thread('_add_boot_image()')
        self._check_hook('_add_boot_image()')
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError('data must be bytes-like')
        data = bytes(data)
        _check_range(addr, max(len(data), 1))
        if not data:
            raise ValueError('a boot image is not empty')
        self._ext._board_add_boot_image(self.handle, addr, data)

    def _linux_boot_init(self, secure_boot: bool) -> int:
        """
        Direct boot (qemu:U440): tell every device of the machine that
        implements the target's direct-Linux-boot interface (Arm: the
        ``arm-linux-boot-if`` of the GICs) that a Linux kernel is
        entered directly, Secure if secure_boot, as hw/arm/boot.c's
        do_arm_linux_init() does for ``-kernel``; their reset is then
        the state boot firmware would leave (a GIC with the security
        extensions and a non-secure boot: every interrupt NonSecure,
        group 1).  The devices built so far only, so after them; inside
        the construction hook only, before the first system reset.
        Returns how many devices were told (0 on a target without such
        an interface).  Private: the direct-boot lowering's
        (pyqemu.construct).
        """
        self._check_thread('_linux_boot_init()')
        self._check_hook('_linux_boot_init()')
        if not isinstance(secure_boot, bool):
            raise TypeError('secure_boot must be a bool')
        return self._ext._board_linux_init(self.handle, secure_boot)

    def load(self, view: Region, path: Any, *, format: str,
             address: Optional[int] = None, offset: int = 0,
             size: Optional[int] = None,
             load_address_offset: int = 0) -> LoadedImage:
        # pylint: disable=redefined-builtin,too-many-arguments
        """
        Load the firmware file path into view (`Machine.memory` or a
        `View` of this machine) as QEMU's ROM blobs (D68):
        ``pyqemu_board_load()``, over ``rom_add_blob_fixed_as()`` or
        ``load_elf_as()`` on the view's AddressSpace.  The bytes reach
        memory at machine-ready (the first system reset), not now, and
        are written again at every system reset, RAM and ROM alike, so a
        reset undoes a guest's writes over the image.

        format='raw' loads ``size`` bytes of the file (the rest of the
        file if None) from the byte ``offset`` (default 0) at
        ``address``.  format='elf' loads the ELF's PT_LOAD segments, each
        at its physical address (p_paddr) plus ``load_address_offset``
        (negative to move down), for an image whose ELF addresses are
        not the physical load addresses (e.g. TF-A); its machine and
        byte order are not checked against the target (both byte orders
        are read).

        The loaded bytes must land on RAM or ROM mapped into the view
        when the call is made (a write with unspecified attributes, as
        QEMU's ROM reset writes; an ELF's zero fill is not checked), and
        must not overlap an image loaded into the same view before.  The
        overlap checks (this one and QEMU's at machine creation) compare
        addresses of one address space: two views showing the same RAM
        can each load over it unchecked.  Inside the construction hook
        only (QEMU takes no ROM blobs once the machine is created).
        Returns a `LoadedImage`.

        Reset caveat: QEMU marks a blob write-once when its address is
        ROM in the *system memory* (not in its view); a blob in a view's
        RAM where the system memory has ROM is not rewritten by a reset.

        The arguments are checked first (TypeError, ValueError), then
        the file is opened (OSError, e.g. FileNotFoundError) and the
        raw range checked against its size (ValueError), all before QEMU
        is called; QEMUError for what QEMU refuses: an invalid ELF, a
        range outside RAM/ROM or overlapping an earlier load.  A failing
        ELF load adds nothing.
        """
        self._check_thread('load()')
        self._check_hook('load()')
        if not isinstance(view, (Memory, View)):
            raise TypeError('view must be the machine\'s Memory or a View')
        if view._machine is not self:
            raise ValueError('view belongs to another machine')
        vpath = view.path
        if isinstance(path, bytes):
            raise TypeError('path must be a str or os.PathLike')
        path = os.fspath(path)
        if not isinstance(path, str):
            raise TypeError('path must be a str or os.PathLike')
        if not path or '\0' in path:
            raise ValueError(f'invalid file path {path!r}')
        if format not in ('raw', 'elf'):
            raise ValueError(f'format must be "raw" or "elf", not '
                             f'{format!r}')
        for what, value in (('offset', offset),
                            ('load_address_offset', load_address_offset)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f'{what} must be an int')
        for what, value in (('address', address), ('size', size)):
            if value is not None and (isinstance(value, bool) or
                                      not isinstance(value, int)):
                raise TypeError(f'{what} must be an int or None')
        # the arguments first, then the file
        if format == 'raw':
            if address is None:
                raise ValueError('a raw image needs an address')
            if load_address_offset:
                raise ValueError('a raw image takes no load_address_offset')
            if offset < 0:
                raise ValueError(f'offset {offset:#x} is negative')
            if size is not None and size <= 0:
                raise ValueError(f'size {size:#x} is empty or negative')
            _check_range(address, 1 if size is None else size)
        else:
            if address is not None or offset or size is not None:
                raise ValueError('an ELF image takes no address, offset or '
                                 'size; use load_address_offset')
            if not _INT64_MIN <= load_address_offset <= _INT64_MAX:
                raise ValueError(f'load_address_offset '
                                 f'{load_address_offset:#x} is out of the '
                                 f'64-bit signed range')
        with open(path, 'rb') as fh:
            length = os.fstat(fh.fileno()).st_size
        if format == 'raw':
            if offset > length:
                raise ValueError(f'offset {offset:#x} is outside the file '
                                 f'{path} ({length:#x} bytes)')
            if size is None:
                size = length - offset
                if not size:
                    raise ValueError(f'nothing to load from {path} at '
                                     f'offset {offset:#x}')
            elif offset + size > length:
                raise ValueError(f'size {size:#x} at offset {offset:#x} '
                                 f'runs past the end of {path} '
                                 f'({length:#x} bytes)')
            _check_range(address, size)
            low, last, nbytes, _ = self._ext._board_load(
                self.handle, vpath, path, 'raw', address, offset, size, 0)
            entry = None
        else:
            low, last, nbytes, entry = self._ext._board_load(
                self.handle, vpath, path, 'elf', 0, 0, 0,
                load_address_offset)
        return LoadedImage(format, path, vpath, low, last + 1, nbytes, entry)

    def load_data(self, view: Region, data: Any, *, address: int,
                  name: str) -> LoadedImage:
        """
        Load the bytes ``data`` (bytes-like, not empty) at ``address`` of
        ``view`` (`Machine.memory` or a `View` of this machine) as one
        QEMU ROM blob named ``name`` (qemu:U472, D89): `load` of a raw
        image from memory instead of a file, with the same rules (written
        at machine-ready and again at every system reset, RAM and ROM
        alike; RAM/ROM and overlap checks; the reset caveat; inside the
        construction hook only).  ``name`` (a non-empty str without NUL)
        names the blob in QEMU's ROM list and the overlap errors; it is
        the `LoadedImage` ``path``.  The bytes are copied.  Returns a
        `LoadedImage` (``format`` 'raw', ``entry`` None).  TypeError,
        ValueError for a bad argument; QEMUError for what QEMU refuses.
        """
        self._check_thread('load_data()')
        self._check_hook('load_data()')
        if not isinstance(view, (Memory, View)):
            raise TypeError('view must be the machine\'s Memory or a View')
        if view._machine is not self:
            raise ValueError('view belongs to another machine')
        vpath = view.path
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError('data must be bytes-like')
        data = bytes(data)
        if not data:
            raise ValueError('data is empty')
        if not isinstance(name, str):
            raise TypeError('name must be a str')
        if not name or '\0' in name:
            raise ValueError(f'invalid blob name {name!r}')
        if isinstance(address, bool) or not isinstance(address, int):
            raise TypeError('address must be an int')
        _check_range(address, len(data))
        low, last, nbytes, _ = self._ext._board_load_data(
            self.handle, vpath, name, data, address)
        return LoadedImage('raw', name, vpath, low, last + 1, nbytes, None)

    def add_view(self, name: str, base: Optional[str] = 'system') -> View:
        """
        Add an address-space view named name (D65): a root container of
        the whole 64-bit space owned by the machine, mapped nowhere, and
        its own AddressSpace.  base='system' shows the system memory in
        it at priority -1, under the regions mapped into the view, as
        virt's secure container does; base=None leaves it empty, so an
        address no region of the view maps is unassigned.  The view is
        accepted wherever ``container=`` is (offsets relative to it; its
        base does not count as an overlap), as an alias target, and as
        the value of a link property, e.g. a CPU's ``memory`` or an Arm
        CPU's ``secure-memory``.  Nothing here is architecture-specific.
        ValueError for a bad name or base; QEMUError for a view name the
        machine has already.  The view lives as long as the machine.
        """
        self._check_thread('add_view()')
        self._check_hook('add_view()')
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid view name {name!r}')
        if base not in ('system', None):
            raise ValueError(f'view {name}: base must be "system" or None, '
                             f'not {base!r}')
        path = self._ext._board_add_view(self.handle, name, base is not None)
        return View(self, path)

    def _add_region(self, kind: str, name: str, base: int, size: int,
                    priority: Any, container: Any,
                    alias_of: Optional[str] = None,
                    offset: int = 0, fd: int = -1, fd_offset: int = 0,
                    map: bool = True) -> Region:
        # pylint: disable=redefined-builtin
        """
        The common checks and the C call of add_ram/_rom/_container/_alias;
        the container must live as long as the machine (a device's
        region is refused here and by the C backstop).
        """
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid {kind} name {name!r}')
        if map:
            self._check_peripheral_map(_Span(name, size), base, priority,
                                       container)
        cpath = None
        if container is not None and not isinstance(container, Memory):
            cpath = container.path
            if cpath == self._ext.system_memory_path():
                cpath = None
        path = self._ext._board_add_region(self.handle, kind, name, size,
                                           cpath, base, priority, alias_of,
                                           offset, fd, fd_offset, map)
        return Region(self, path)

    def clock(self, name: str, hz: int) -> Clock:
        """
        A source clock of hz Hz, owned by the machine as /machine/<name>
        (clock_new()); devices' input clocks connect to it.  ValueError
        for a bad or taken name or an out-of-range hz.
        """
        self._check_thread('clock()')
        self._check_hook('clock()')
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid clock name {name!r}')
        if isinstance(hz, bool) or not isinstance(hz, int):
            raise TypeError('hz must be an int')
        if not 0 <= hz <= _CLOCK_HZ_MAX:
            raise ValueError(f'hz {hz} is out of range')
        clk = Clock(self, self._ext.clock_new(self.handle, name),
                    source=True)
        clk.hz = hz
        return clk

    def _can_name(self, name: Any) -> str:
        """``name`` if it is a free, well-formed CAN object id, else raise."""
        if not isinstance(name, str):
            raise TypeError('name must be a str')
        if not _OBJECT_ID.match(name):
            raise ValueError(f'invalid CAN object name {name!r} (a letter, '
                             f'then letters, digits, "-", "." or "_")')
        if name in self._can:
            raise ValueError(f'the machine has a CAN object {name!r} '
                             f'already')
        return name

    def _add_object(self, handle: Any, name: str) -> None:
        """
        Parent and complete the user-creatable object handle as
        /objects/<name> (D77 O12); on a failure the handle is released
        and a QEMUError poisons the construction (D26: a component that
        failed to be instantiated).
        """
        ext = self._ext
        try:
            ext._user_creatable_add(handle, name)
        except BaseException as exc:
            if isinstance(exc, ext.QEMUError):
                self._construction._poison(exc)
            ext.object_unref(handle)
            raise

    def add_can_bus(self, name: str) -> CanBus:
        """
        A QEMU CAN bus of this machine (D77 O12): the user-creatable
        ``can-bus`` object ``/objects/<name>``, inside the hook only.
        CAN controllers join it through their ``canbus`` link property
        (``Device('stm32mp1-fdcan', canbus=bus, ...)``) and
        `add_can_host` bridges it to a host interface.  A frame a
        controller sends goes to every other member, never back to the
        sender; a controller on no bus (or alone on one) completes its
        transmissions with a virtual acknowledge (O4).  The bus lives
        until `close` (``qemu_cleanup()``); there is no removal.
        TypeError/ValueError for a bad or taken name; RuntimeError for a
        build without ``can-bus`` (CONFIG_CAN_BUS), checked before QEMU
        is called.
        """
        self._check_thread('add_can_bus()')
        self._check_hook('add_can_bus()')
        name = self._can_name(name)
        ext = self._ext
        if ext.object_class_by_name(_CAN_BUS_TYPE) is None:
            raise RuntimeError(f'this build has no {_CAN_BUS_TYPE} '
                               f'(CONFIG_CAN_BUS)')
        handle = ext.object_new(_CAN_BUS_TYPE)
        self._add_object(handle, name)
        bus = CanBus(self, handle, name)
        self._can[name] = bus
        return bus

    def add_can_host(self, bus: CanBus, kind: str = 'socketcan', *,
                     ifname: str = 'vcan0', ensure_fd: bool = False,
                     error_frames: bool = False,
                     name: Optional[str] = None) -> CanHost:
        """
        Bridge bus to a host CAN interface (D77 O2 stage A, O12), inside
        the hook only.  ``kind`` is ``'socketcan'`` (Linux SocketCAN,
        QEMU's ``can-host-socketcan``; the only kind): the interface
        ``ifname`` (default ``vcan0``) is opened at once.  ``ensure_fd``
        fails unless the interface takes CAN FD frames (otherwise FD is
        used when the interface's MTU allows it); ``error_frames``
        passes host error frames to the bus (default: dropped).  CAN XL
        is never enabled.  ``name`` is the ``/objects`` id, by default
        ``<bus>-host<N>``.  One bridge per host interface and machine, as
        `pyqemu.construct` requires of the IR: a second bridge of the
        same interface, on the same bus or another one, would loop
        frames back or merge the buses through the host.

        Checked before QEMU is called: TypeError/ValueError for bad
        arguments, a bus of another machine or a closed one, an unknown
        kind or an interface the machine bridges already (any bus);
        RuntimeError on a host
        that is not Linux or a build without ``can-host-socketcan``;
        ValueError when the host has no interface ifname.  A failure to
        open the interface in QEMU (``ensure_fd`` refused, no
        permission) is the extension's QEMUError and fails the
        construction (D26).  The host interface stays open until
        `Machine.close` (``qemu_cleanup()`` unparents ``/objects`` and
        disconnects it); `CanHost.close` only drops the wrapper's
        reference.
        """
        self._check_thread('add_can_host()')
        self._check_hook('add_can_host()')
        if not isinstance(bus, CanBus):
            raise TypeError('bus must be a CanBus (Machine.add_can_bus)')
        if bus._machine is not self:
            raise ValueError('bus belongs to another machine')
        if bus.closed:
            raise ValueError('bus is closed')
        if kind != 'socketcan':
            raise ValueError(f'unknown CAN host kind {kind!r} (only '
                             f'"socketcan")')
        for what, v in (('ensure_fd', ensure_fd),
                        ('error_frames', error_frames)):
            if not isinstance(v, bool):
                raise TypeError(f'{what} must be a bool')
        _check_can_ifname(ifname)
        other = next((w for w in self._can.values()
                      if isinstance(w, CanHost) and w.ifname == ifname),
                     None)
        if other is not None:
            raise ValueError(f'host interface {ifname!r} is bridged by '
                             f'{other.name!r} (bus {other.bus.name!r}) '
                             f'already (one bridge per host interface)')
        if name is None:
            n = sum(isinstance(w, CanHost) and w.bus is bus
                    for w in self._can.values())
            name = f'{bus.name}-host{n}'
        name = self._can_name(name)
        ext = self._ext
        if not sys.platform.startswith('linux'):
            raise RuntimeError('a socketcan CAN host needs a Linux host')
        if ext.object_class_by_name(_SOCKETCAN_TYPE) is None:
            raise RuntimeError(f'this build has no {_SOCKETCAN_TYPE} '
                               f'(CONFIG_LINUX and CAN bus support)')
        try:
            socket.if_nametoindex(ifname)
        except OSError as e:
            raise ValueError(f'the host has no network interface '
                             f'{ifname!r} ({e.strerror or e})') from None
        handle = ext.object_new(_SOCKETCAN_TYPE)
        try:
            ext.object_property_set_str(handle, 'if', ifname)
            ext.object_property_set_bool(handle, 'ensure-fd', ensure_fd)
            ext.object_property_set_bool(handle, 'error-frames',
                                         error_frames)
            ext._object_property_set_link_path(handle, 'canbus', bus.path)
        except BaseException:
            ext.object_unref(handle)
            raise
        self._add_object(handle, name)
        host = CanHost(self, handle, name, bus, kind, ifname)
        self._can[name] = host
        return host

    def add_chardev(self, name: str, kind: str, *,
                    path: Optional[str] = None,
                    host: Optional[str] = None,
                    port: Optional[int] = None,
                    append: bool = False,
                    logfile: Optional[str] = None,
                    logappend: bool = False) -> 'Chardev':
        """
        A QEMU character device of this machine (D80, console option A),
        inside the hook only: ``/chardevs/<name>``, created through QMP
        ``chardev-add``'s own path, for a UART's ``chardev`` property
        (``Device(..., chardev=chr)``).  ``kind``:

        - ``'file'``: guest output written to ``path`` (required),
          truncated unless ``append``; nothing is read from it;
        - ``'pty'``: a new pty, its device in `Chardev.info` (``pty``);
          ``path``, if given, is a symlink QEMU makes to it (and
          removes at close);
        - ``'socket'``: a server that does not wait for its client: a
          Unix socket at ``path``, or TCP at ``host`` (default
          ``'127.0.0.1'``) and ``port`` (0: any free port; `Chardev.tcp`
          is the one bound).  Exactly one of ``path`` and ``port``.
          Output while no client is attached is dropped (QEMU's
          socket chardev).  The socket has no authentication or TLS:
          whoever connects owns the guest console.  Keep TCP on the
          loopback default; a ``host`` that is not a loopback address
          exposes the console to that network.  A Unix socket is
          guarded only by the file system permissions of ``path``.

        ``logfile`` (any kind) also copies the guest output to that
        file, truncated unless ``logappend``.  ``name`` is a QEMU id (a
        letter, then letters, digits, ``-``, ``.``, ``_``), unique in the
        process (a spawned child's own QMP chardev is ``pyqemu-qmp``).

        Checked before QEMU is called: TypeError for an argument of the
        wrong type; ValueError for a malformed name, a name this
        machine's `add_chardev` already used (or ``pyqemu-qmp``), an
        unknown kind, an empty or NUL-containing ``path``, ``host`` or
        ``logfile`` and arguments the kind does not take.  QEMU's
        failure is the extension's QEMUError and fails the construction
        (D26): a name QEMU already has for a chardev made otherwise
        (``-chardev``, QMP ``chardev-add``), a path that cannot be opened
        or bound, a port in use.  There is no removal: ``/chardevs``
        keeps it until `close` (``qemu_cleanup()``); `Chardev.close`
        only drops the wrapper's reference.
        """
        self._check_thread('add_chardev()')
        self._check_hook('add_chardev()')
        if not isinstance(name, str):
            raise TypeError('name must be a str')
        if not _OBJECT_ID.match(name):
            raise ValueError(f'invalid chardev name {name!r} (a letter, '
                             f'then letters, digits, "-", "." or "_")')
        if name in self._chardevs or name == _QMP_CHARDEV:
            raise ValueError(f'the machine has a chardev {name!r} already')
        if name == _GDB_CHARDEV and self._gdb is not None and \
                self._gdb.chardev is None:
            # D91: the gdb stub creates its chardev "gdb" after the hook
            raise ValueError(f'the chardev name {name!r} is the gdb '
                             f'endpoint\'s (gdb=)')
        if kind not in _CHARDEV_KINDS:
            raise ValueError(f'unknown chardev kind {kind!r} (one of '
                             f'{", ".join(_CHARDEV_KINDS)})')
        gdb = self._gdb
        if gdb is not None and gdb.chardev == name and not gdb.allow_remote:
            # D91 GD5, before anything listens: the gdb endpoint's chardev
            # binds loopback or sits in a 0700 directory
            # (_check_gdb_chardev() checks the result again)
            hint = (' for the gdb endpoint (unauthenticated, equivalent '
                    'to the monitor); use GdbEndpoint(chardev=..., '
                    'allow_remote=True) to expose it')
            if kind != 'socket':
                raise ValueError(f'chardev {name!r} must be a socket{hint}')
            if path is not None and isinstance(path, str):
                try:
                    _check_private_dir(os.path.dirname(
                        os.path.abspath(path)))
                except ValueError as exc:
                    raise ValueError(f'{exc}{hint}') from exc
            elif host is not None and isinstance(host, str) and \
                    not _is_loopback(host):
                raise ValueError(f'chardev {name!r}: {host!r} is not a '
                                 f'loopback address{hint}')
        for what, v in (('path', path), ('host', host),
                        ('logfile', logfile)):
            if v is None:
                continue
            if not isinstance(v, str):
                raise TypeError(f'{what} must be a str')
            if not v or '\0' in v:
                raise ValueError(f'{what} must be a non-empty str without '
                                 f'NUL')
        if port is not None and (isinstance(port, bool) or
                                 not isinstance(port, int)):
            raise TypeError('port must be an int')
        for what, v in (('append', append), ('logappend', logappend)):
            if not isinstance(v, bool):
                raise TypeError(f'{what} must be a bool')
        if append and kind != 'file':
            raise ValueError('append is for a file chardev')
        data: Dict[str, Any] = {}
        if kind == 'file':
            if path is None:
                raise ValueError('a file chardev needs path')
            if host is not None or port is not None:
                raise ValueError('a file chardev takes no host or port')
            data = {'out': path, 'append': append}
        elif kind == 'pty':
            if host is not None or port is not None:
                raise ValueError('a pty chardev takes no host or port')
            if path is not None:
                data['path'] = path
        else:
            if (path is None) == (port is None):
                raise ValueError('a socket chardev needs exactly one of '
                                 'path (Unix) and port (TCP)')
            if path is not None:
                if host is not None:
                    raise ValueError('a Unix socket chardev takes no host')
                addr = {'type': 'unix', 'data': {'path': path}}
            else:
                assert port is not None
                if not 0 <= port <= 0xffff:
                    raise ValueError(f'port {port} is out of range')
                addr = {'type': 'inet',
                        'data': {'host': host or '127.0.0.1',
                                 'port': str(port)}}
            data = {'addr': addr, 'server': True, 'wait': False}
        if logfile is not None:
            data['logfile'] = logfile
            data['logappend'] = logappend
        elif logappend:
            raise ValueError('logappend needs logfile')
        backend = json.dumps({'type': kind, 'data': data})
        ext = self._ext
        try:
            handle = ext._chardev_add(name, backend)
        except ext.QEMUError as exc:
            self._construction._poison(exc)
            raise
        chr_ = Chardev(self, handle, name, kind,
                       path if kind != 'socket' or port is None else None)
        self._chardevs[name] = chr_
        return chr_

    @property
    def chardevs(self) -> Dict[str, 'Chardev']:
        """The chardevs `add_chardev` made, by name (a copy)."""
        return dict(self._chardevs)

    def add_drive(self, name: str, path: Any, *, format: str = 'qcow2',
                  read_only: bool = False, snapshot: bool = False,
                  tmpdir: Any = None) -> 'Drive':
        # pylint: disable=redefined-builtin
        """
        Open the image file ``path`` as the block node ``name`` of this
        machine (D81 boot media), inside the hook only, through QMP
        ``blockdev-add``'s own path (``{"driver": format, "node-name":
        name, "file": {"driver": "file", "filename": path}}``): a
        `Drive`, for a device's ``drive`` property (``Device('sd-card',
        drive=d)``) and for `Drive.read`/`Drive.write`.  ``format`` is
        ``'qcow2'`` (the generated boot media, `pyqemu.media`) or
        ``'raw'``; a qcow2 image's backing file, if any, is opened with
        it.  ``read_only`` opens it read-only (a device that needs to
        write, like ``sd-card``, then refuses it).

        Writes persist in the image by default (D81).  ``snapshot=True``
        is a fresh run: the in-house image API (`create_image`,
        ``bdrv_img_create()``) creates a qcow2 overlay of ``path`` in
        ``tmpdir`` (default: Python's
        `tempfile.gettempdir`), the node is the overlay over the image,
        and the overlay file is unlinked as soon as QEMU has it open, so
        the guest's writes are gone when the machine closes and the
        image file is never written (QEMU opens it read-only).

        ``name`` is a QEMU node name (a letter, then letters, digits,
        ``-``, ``.``, ``_``; at most 31 characters), unique in the
        process.  Checked before QEMU is called: TypeError for an
        argument of the wrong type; ValueError for a malformed name, a
        name this machine's `add_drive` already used, an unknown format,
        an empty or NUL-containing path, ``snapshot`` with
        ``read_only``, or ``tmpdir`` without ``snapshot``.  QEMU's
        failure is the extension's QEMUError and fails the construction
        (D26): a file that is missing or not of ``format``, a name QEMU
        already has, an image another process holds locked.  There is no
        removal: the monitor keeps the node until `close`
        (``qemu_cleanup()``).
        """
        self._check_thread('add_drive()')
        self._check_hook('add_drive()')
        if not isinstance(name, str):
            raise TypeError('name must be a str')
        if not _OBJECT_ID.match(name) or len(name) > _NODE_NAME_MAX:
            raise ValueError(f'invalid block node name {name!r} (a letter, '
                             f'then letters, digits, "-", "." or "_"; at '
                             f'most {_NODE_NAME_MAX} characters)')
        if name in self._drives:
            raise ValueError(f'the machine has a drive {name!r} already')
        if name.startswith(_IMAGE_PREFIX):
            raise ValueError(f'block node names starting {_IMAGE_PREFIX!r} '
                             f'are open_image\'s')
        if not isinstance(path, (str, os.PathLike)):
            raise TypeError('path must be a str or path-like')
        path = os.fspath(path)
        if not isinstance(path, str):
            raise TypeError('path must be a str or path-like')
        if not path or '\0' in path:
            raise ValueError('path must be a non-empty str without NUL')
        if not isinstance(format, str):
            raise TypeError('format must be a str')
        if format not in _DRIVE_FORMATS:
            raise ValueError(f'unknown image format {format!r} (one of '
                             f'{", ".join(_DRIVE_FORMATS)})')
        for what, v in (('read_only', read_only), ('snapshot', snapshot)):
            if not isinstance(v, bool):
                raise TypeError(f'{what} must be a bool')
        if snapshot and read_only:
            raise ValueError('a snapshot drive takes the writes; it is not '
                             'read_only')
        if tmpdir is not None:
            if not snapshot:
                raise ValueError('tmpdir is for a snapshot drive')
            if not isinstance(tmpdir, (str, os.PathLike)):
                raise TypeError('tmpdir must be a str or path-like')
        path = os.path.abspath(path)
        ext = self._ext
        overlay = None
        if snapshot:
            fd, overlay = tempfile.mkstemp(
                prefix=f'pyqemu-{name}-', suffix='.qcow2',
                dir=None if tmpdir is None else os.fspath(tmpdir))
            os.close(fd)
            opts = {'driver': 'qcow2', 'node-name': name,
                    'file': {'driver': 'file', 'filename': overlay}}
        else:
            opts = {'driver': format, 'node-name': name,
                    'read-only': read_only,
                    'file': {'driver': 'file', 'filename': path}}
        try:
            if overlay is not None:
                ext._image_create(overlay, 'qcow2', None, path, format)
            ext._blockdev_add(json.dumps(opts))
        except ext.QEMUError as exc:
            self._construction._poison(exc)
            raise
        finally:
            if overlay is not None:
                # QEMU holds it open; nothing else ever sees it
                try:
                    os.unlink(overlay)
                except FileNotFoundError:
                    pass
        drive = Drive(self, name, path, format, read_only, overlay)
        self._drives[name] = drive
        return drive

    @property
    def drives(self) -> Dict[str, 'Drive']:
        """The drives `add_drive` opened, by name (a copy)."""
        return dict(self._drives)

    def add_netdev(self, name: str, kind: str, **opts: Any) -> 'Netdev':
        """
        A network backend of this machine (D92 Q7, N3), inside the hook
        only, through QMP ``netdev_add``'s own path: a `Netdev` for a
        NIC's ``netdev`` property (``Device('stm32mp1-eth', netdev=nd)``).
        ``kind`` is one of `pyqemu.ir.NETDEV_KINDS`: ``tap``,
        ``bridge``, ``stream``, ``dgram``, ``socket``, ``hubport``,
        ``x-pyqemu-link`` (E3; a ``--enable-pyqemu-link`` build) or
        ``user`` (slirp), which needs ``slirp=True``, an explicit request
        (D47, D93).  ``opts`` are the kind's QAPI ``Netdev`` members as
        QMP ``netdev_add`` takes them (`pyqemu.ir.NETDEV_OPTIONS`; a
        member with a ``-`` is passed as ``**{'poll-us': 10}``; ``fd``
        is a str; ``addr``/``local``/``remote`` are mappings): e.g.
        ``add_netdev('n0', 'socket', fd='5')``, ``add_netdev('n0',
        'stream', addr={'type': 'unix', 'path': '/tmp/s'})``,
        ``add_netdev('n0', 'tap', ifname='tap-dk2', script='no',
        downscript='no')``.  ``slirp`` is not passed to QEMU.

        ``x-pyqemu-link`` (E3, D51-D56) puts the netdev on a
        ``pyqemu.link`` coordinator through a chardev made first in the
        same hook: ``chr = m.add_chardev('ethlink', 'socket',
        path=<a 0700 directory>/eth.sock)`` (a server that does not
        wait), then ``add_netdev('n0', 'x-pyqemu-link',
        chardev=chr.name, auth='none', **{'peer-id': 'dk2'})``; the
        coordinator's process connects to the path once the machine
        runs and attaches the connection
        (``coord.attach(pyqemu.link.SocketTransport(sock,
        private=True))``, after checking the socket's owner) and the
        netdev's session starts on that connection.  With
        ``auth='none'`` the coordinator accepts only a transport marked
        private; ``private=True`` is the caller's assertion, so check
        first that only this user can reach the socket (the 0700
        directory) and that its server is this user (``SO_PEERCRED``).
        The netdev's link is down until the session is up, but a NIC
        peered with it later still starts with its link up (as with
        ``stream``); the netdev drops what it is given while its
        session is not up (``tests/pyqemu/test_link_netdev_child.py``).

        A descriptor named in the options (``fd``, ``fds``,
        ``vhostfd``, ``vhostfds``, an ``fd`` socket address) is the
        caller's until QEMU is called: after a refusal raised before
        QEMU (the TypeError/ValueError below) it is untouched and the
        caller still owns (and closes) it.  Once QEMU is called it is
        QEMU's, as with ``-netdev``: on success the netdev closes it at
        ``qemu_cleanup()``; after a QEMU failure (QEMUError) whether
        QEMU already closed it depends on the backend (``socket`` leaves
        it open, ``tap`` closes it on some paths), so the caller must not
        use or close the number again (it may name a reused descriptor);
        it lives at worst until this machine's process exits.

        A ``tap`` without ``script``/``downscript`` runs QEMU's default
        ``<sysconfdir>/qemu-ifup``/``qemu-ifdown`` scripts (upstream
        behaviour); pass ``script='no', downscript='no'`` for a
        pre-created tap.  A ``bridge`` (and a ``tap`` with ``br``) runs
        the setuid ``qemu-bridge-helper`` (``helper`` overrides it).
        Host exposure is the backend's own (``docs/system/security.rst``):
        a ``tap``/``bridge`` reaches the host network the interface is on,
        ``user`` the host's sockets.  ``vmnet-host``/``vmnet-shared``/
        ``vmnet-bridged`` (macOS) are not offered here: D92 Q7 lists the
        kinds above; the macOS host backends are the U328 uplink's
        (``pyqemu.link.uplink``, D93).

        ``name`` is a QEMU id (a letter, then letters, digits, ``-``,
        ``.``, ``_``), unique in the process.  Checked before QEMU is
        called (`pyqemu.ir.netdev_problem`): TypeError for a ``slirp``
        that is not a bool; ValueError for a malformed name, a name this
        machine's `add_netdev` already used, an unknown kind, ``user``
        without ``slirp=True`` (or ``slirp`` with another kind), an
        option the kind does not have, a missing required one or a value
        that is not a QAPI value.  QEMU's failure is the extension's
        QEMUError and fails the construction (D26): a name QEMU already
        has, a type this build lacks, an option value QAPI refuses, a
        backend that cannot open (no such tap, a bad descriptor).  There
        is no removal: the net layer keeps it until `close`
        (``qemu_cleanup()``); `Netdev.close` only drops the wrapper.
        """
        self._check_thread('add_netdev()')
        self._check_hook('add_netdev()')
        slirp = opts.pop('slirp', False)
        if not isinstance(slirp, bool):
            raise TypeError('slirp must be a bool')
        problem = netdev_problem(name, kind, opts, slirp)
        if problem is not None:
            if not isinstance(name, str) or not isinstance(kind, str):
                raise TypeError(problem)
            raise ValueError(problem)
        if name in self._netdevs:
            raise ValueError(f'the machine has a netdev {name!r} already')
        args = netdev_json(name, kind, opts)
        ext = self._ext
        try:
            ext._netdev_add(json.dumps(args))
        except ext.QEMUError as exc:
            self._construction._poison(exc)
            raise
        del args['id'], args['type']
        nd = Netdev(self, name, kind, args)
        self._netdevs[name] = nd
        return nd

    @property
    def netdevs(self) -> Dict[str, 'Netdev']:
        """The netdevs `add_netdev` made, by id (a copy)."""
        return dict(self._netdevs)

    def _image_args(self, what: str, path: Any, fmt: Any) -> str:
        self._check_thread(what)
        if self._phase not in ('hook', 'ready'):
            raise RuntimeError(f'{what} needs the construction hook or a '
                               f'ready machine; the machine is {self._phase}')
        if not isinstance(path, (str, os.PathLike)):
            raise TypeError('path must be a str or path-like')
        path = os.fspath(path)
        if not isinstance(path, str):
            raise TypeError('path must be a str or path-like')
        if not path or '\0' in path:
            raise ValueError('path must be a non-empty str without NUL')
        if not isinstance(fmt, str):
            raise TypeError('format must be a str')
        if fmt not in _DRIVE_FORMATS:
            raise ValueError(f'unknown image format {fmt!r} (one of '
                             f'{", ".join(_DRIVE_FORMATS)})')
        return os.path.abspath(path)

    def create_image(self, path: Any, *, format: str = 'qcow2',
                     size: Optional[int] = None, backing: Any = None,
                     backing_format: str = 'qcow2',
                     cluster_size: Optional[int] = None) -> str:
        # pylint: disable=redefined-builtin
        """
        Create the image file ``path`` (replacing a file there) with
        QEMU's own image creation (``bdrv_img_create()``, the in-house
        image API of D86; no external tool): ``format`` ``'qcow2'`` or
        ``'raw'`` of ``size`` bytes.  A new qcow2 has no allocated
        cluster: what is never written reads as zeroes and takes no
        space.  ``backing`` (a qcow2 only) makes it an overlay of that
        image in ``backing_format``, its size the backing's when ``size``
        is None (``size`` is required otherwise).  ``cluster_size`` sets
        a qcow2's cluster size (QEMU's ``cluster_size`` creation option,
        a power of 2 from 512 to 2 MiB); None keeps QEMU's default
        (64 KiB).  Inside the hook or while the machine is not running;
        returns the absolute path.

        TypeError/ValueError for a bad argument; the extension's
        QEMUError for a size or cluster size the format refuses, a
        backing image that cannot be opened or a file that cannot be
        written (the construction is not poisoned: no node, device or
        other QEMU state is left behind).
        """
        path = self._image_args('create_image()', path, format)
        if size is not None and (isinstance(size, bool) or
                                 not isinstance(size, int)):
            raise TypeError('size must be an int or None')
        if size is not None and not 0 <= size < _UINT64_MAX:
            raise ValueError(f'size {size!r} is out of range')
        if backing is None:
            if size is None:
                raise ValueError('an image without backing needs a size')
        else:
            if format != 'qcow2':
                raise ValueError('only a qcow2 image takes a backing file')
            backing = self._image_args('create_image()', backing,
                                       backing_format)
        if cluster_size is not None:
            if isinstance(cluster_size, bool) or \
                    not isinstance(cluster_size, int):
                raise TypeError('cluster_size must be an int or None')
            if format != 'qcow2':
                raise ValueError('cluster_size is for a qcow2 image')
            if cluster_size <= 0:
                raise ValueError(f'cluster_size {cluster_size!r} is not '
                                 f'positive')
        self._ext._image_create(path, format, size, backing,
                                None if backing is None else backing_format,
                                cluster_size or 0)
        return path

    def open_image(self, path: Any, *, format: str = 'qcow2',
                   read_only: bool = False) -> 'Image':
        # pylint: disable=redefined-builtin
        """
        Open the image file ``path`` through QEMU's block layer (QMP
        ``blockdev-add``'s path, D86) as an `Image` of this machine:
        ``format`` ``'qcow2'`` or ``'raw'`` (a qcow2's backing file is
        opened with it), ``read_only`` to refuse writes.  Inside the hook
        or while the machine is not running; `Image.close` releases it.
        The node name is ``pyqemu-image.<n>``, counted per machine (a
        prefix `add_drive` refuses).  TypeError/ValueError for a bad
        argument; QEMUError for a file that is missing, not of
        ``format`` or locked by a writer, which inside the hook fails
        the construction like `add_drive` (D26: a block node QEMU could
        not open is a component failure).
        """
        path = self._image_args('open_image()', path, format)
        if not isinstance(read_only, bool):
            raise TypeError('read_only must be a bool')
        self._image_seq += 1
        name = _IMAGE_NODE.format(self._image_seq)
        ext = self._ext
        try:
            ext._blockdev_add(json.dumps(
                {'driver': format, 'node-name': name,
                 'read-only': read_only,
                 'file': {'driver': 'file', 'filename': path}}))
        except ext.QEMUError as exc:
            if self._phase == 'hook':
                self._construction._poison(exc)
            raise
        image = Image(self, name, path, format, read_only)
        self._images[name] = image
        return image

    def _derived_clock(self, name: str, source: Clock, period_mul: int,
                       period_div: int) -> Clock:
        """
        A clock owned by the machine as /machine/<name>, driven by source
        (pyqemu.construct, U24; a derived ``ClockNode``), whose children
        (the device inputs connected to it, and derived clocks) run with
        its period * period_mul / period_div: QEMU's clock_set_mul_div()
        applies to the children, as for stm32f405-soc's ``refclk``
        (hw/arm/stm32f405_soc.c), so the clock itself reports its
        source's child frequency.  ValueError for a bad name, a zero
        divider or a multiplier or divider beyond 32 bits.  Private
        until a public derived-clock surface is decided.
        """
        self._check_thread('_derived_clock()')
        self._check_hook('_derived_clock()')
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid clock name {name!r}')
        if not isinstance(source, Clock):
            raise TypeError('source must be a Clock')
        for what, v in (('period_mul', period_mul),
                        ('period_div', period_div)):
            if isinstance(v, bool) or not isinstance(v, int):
                raise TypeError(f'{what} must be an int')
            if not 0 <= v <= 0xffff_ffff:
                raise ValueError(f'{what} {v} is out of range')
        if period_div == 0:
            raise ValueError('period_div must not be 0')
        clk = Clock(self, self._ext.clock_new(self.handle, name))
        self._ext.clock_set_mul_div(clk.handle, period_mul, period_div)
        self._ext.clock_set_source(clk.handle, source.handle)
        return clk

    @property
    def _target(self) -> str:
        """The target name of this machine's extension (``arm``)."""
        return self._ext.__name__.rsplit('_qemu_', 1)[-1]

    def attach(self, dev: Device, bus: Optional[Bus] = None,
               name: Optional[str] = None) -> None:
        """
        Parent dev as /machine/<name> (QEMU's /machine/unattached when
        name is None) and realize it, plugged into bus (default: the
        system bus for a sysbus device, none for a bus-less device).
        ValueError if dev is realized or parented, or for a bad or taken
        name; TypeError for a bus of the wrong type.

        A failed realize is a construction failure (D26): RealizeError
        is raised here and the construction is poisoned, so
        Machine.local raises ConstructionError.  Before it is raised,
        dev is unparented and unplugged (an unrealized device in the QOM
        tree aborts at machine-ready); the wrapper keeps its reference.
        The bus's reference on dev is dropped by QEMU itself, through
        call_rcu(), once the RCU thread can take the BQL (U127).
        """
        self._check_thread('attach()')
        self._check_hook('attach()')
        if not isinstance(dev, Device):
            raise TypeError('dev must be a Device')
        if dev._machine is not self:
            raise ValueError('dev belongs to another machine')
        dev._check_owned('attach()')
        if dev._realize_failed:
            raise ValueError(f'{dev.type}: its realize failed; it is not '
                             f'attached again')
        if bus is not None and not isinstance(bus, Bus):
            raise TypeError('bus must be a Bus or None')
        if name is not None and (not isinstance(name, str) or
                                 not _NAME.match(name)):
            raise ValueError(f'invalid device name {name!r}')
        ext = self._ext
        handle = dev.handle
        if dev.realized:
            raise ValueError(f'{dev.type} is realized already')
        if dev.path is not None:
            raise ValueError(f'{dev.type} has a parent already: {dev.path}')
        bus_handle = None
        sysbus = None
        if bus is not None:
            bus_handle = bus.handle
        elif ext.object_class_dynamic_cast(ext.object_get_class(handle),
                                           'sys-bus-device') is not None:
            sysbus = ext.sysbus_get_default()
            bus_handle = sysbus
        try:
            if name is not None:
                if name in self.props:
                    raise ValueError(f'the machine has a property {name!r} '
                                     f'already')
                self._construction._add_child(name, handle)
            try:
                ext.qdev_realize(handle, bus_handle)
            except BaseException as exc:
                if isinstance(exc, ext.QEMUError):
                    # D26: poison first, so that nothing below can skip it
                    self._construction._poison(exc)
                    dev._realize_failed = True
                # unparent (which unplugs from the bus) whatever failed
                ext.object_unparent(handle)
                if name is not None:
                    self._construction._forget_child(handle)
                raise
        finally:
            if sysbus is not None:
                ext.object_unref(sysbus)

    def add_peripheral(self, peripheral: Peripheral,
                       name: Optional[str] = None,
                       base: Optional[int] = None,
                       priority: Optional[int] = None,
                       container: Optional[Region] = None,
                       clocks: Optional[Dict[str, 'Clock']] = None
                       ) -> Device:
        """
        Host the Python peripheral (an instance of a `Peripheral`
        subclass) in a new pyqemu-peripheral sysbus device: bind it,
        attach the device as /machine/<name> (see `attach`), and return
        the `Device`, whose ``mmio[n]`` are the peripheral's REGIONS in
        order, whose ``irq_out[n]`` are its IRQ_OUTPUTS (U217), whose
        ``gpio_in(n)`` are its GPIO_INPUTS (U300) and whose
        ``peripheral`` is the instance; the instance's ``handle`` is a
        new `PeripheralHandle` until the device releases the binding
        (its unrealize in `Device.destroy`, `close`, a failed
        add_peripheral), when it is None again.  One instance has at
        most one live binding: ValueError while its handle is set.
        A peripheral with LINK_PORTS needs name=: its ports are
        ``<name>.<port>`` on the link of a spawned child.  base= maps
        region 0 at base (with priority=, in container=) as
        ``dev.mmio[0].map(base, priority, container)``; otherwise map
        the regions through ``dev.mmio``.  The device's
        ``clock_in(name)``/``clock_out(name)`` are the peripheral's
        CLOCK_INPUTS/CLOCK_OUTPUTS (U393); clocks= maps input names to
        the `Clock` each is connected to before the realize (a machine
        clock, or another device's ``clock_out``, e.g. another
        peripheral's); an input left out stays stopped (0 Hz).

        Checked before QEMU is called: TypeError for a non-Peripheral or
        bad REGIONS, IRQ_OUTPUTS, GPIO_INPUTS or LINK_PORTS, ValueError
        for a class without its own reset(), more than MAX_REGIONS (32)
        regions, duplicate region names, more than MAX_IRQ_OUTPUTS
        outputs or MAX_GPIO_INPUTS inputs, bad
        link ports (`LinkPort`, a region REGIONS does not have, more than
        MAX_LINK_PORTS, duplicate names), link ports without name=, a
        bad name, or base= without a region; the mapping's own checks
        (range, overlap, a container that is an alias or a device's
        region) and the name's (taken already) run before the device is
        created.  If a later step fails anyway, the device is removed
        again and the peripheral released before the error is raised: no
        device is left, the name can be reused.
        The device's realize calls the peripheral's ``realize()``; if
        that raises, the device's realize fails, which is a construction
        failure (D26, see `attach`): RealizeError here (its message
        names the peripheral's exception), the device removed and the
        peripheral released, its ``unrealize()`` not called, and
        Machine.local raises ConstructionError; the machine never runs.

        The device's binding holds the peripheral until the device is
        unrealized (`Device.destroy`, which calls its ``unrealize()``)
        or the machine closes: `close` calls ``unrealize()`` of every
        peripheral still realized and releases them before
        qemu_cleanup(), which does not unrealize devices (U229).  A
        cleanup failure after an add_peripheral() error is written to
        stderr and noted on that error, which is raised unchanged.
        """
        self._check_thread('add_peripheral()')
        self._check_hook('add_peripheral()')
        regions = _regions(peripheral)
        if isinstance(peripheral.handle, PeripheralHandle):
            raise ValueError(f'this {type(peripheral).__name__} instance is '
                             f'bound to a device already (one live binding '
                             f'per instance; destroy that device first)')
        nirqs = _irq_outputs(peripheral)
        ngpio = _gpio_inputs(peripheral)
        clk_in, clk_out = _clocks(peripheral, regions)
        clocks = dict(clocks or {})
        for cname, src in clocks.items():
            if cname not in clk_in:
                raise ValueError(f'{type(peripheral).__name__} has no clock '
                                 f'input {cname!r}')
            if not isinstance(src, Clock):
                raise TypeError(f'clocks[{cname!r}] must be a Clock')
        ports = _link_ports(peripheral, regions)
        if name is not None and (not isinstance(name, str) or
                                 not _NAME.match(name)):
            raise ValueError(f'invalid device name {name!r}')
        if ports and name is None:
            raise ValueError(f'{type(peripheral).__name__} has link ports: '
                             f'add_peripheral() needs name=, which names '
                             f'them on the link')
        if name is not None and name in self.props:
            raise ValueError(f'the machine has a property {name!r} already')
        if base is None:
            if priority is not None or container is not None:
                raise ValueError('priority= and container= go with base=')
        else:
            if not regions:
                raise ValueError(f'{type(peripheral).__name__} has no '
                                 f'region to map at base=')
            self._check_peripheral_map(regions[0], base, priority,
                                       container)
        # D71: a region proxied by a sync port is a sync_proxy region
        proxied = _sync_regions(ports)
        specs = [(r.name, r.size, r.endian.value, r.valid.min, r.valid.max,
                  r.valid.unaligned, r.impl.min, r.impl.max,
                  r.impl.unaligned, i in proxied)
                 for i, r in enumerate(regions)]
        handle = PeripheralHandle(name, nirqs, tuple(p for p, _ in ports),
                                  gpio_inputs=ngpio, clock_inputs=clk_in,
                                  clock_outputs=clk_out)

        def released() -> None:
            # the device dropped the binding: the instance is free again
            handle._service = None  # pylint: disable=protected-access
            if peripheral.handle is handle:
                peripheral.handle = None

        dev = Device('pyqemu-peripheral')
        try:
            # pylint: disable=protected-access
            dev._binding = self._ext._peripheral_bind(
                dev.handle, peripheral, specs, PeripheralAccessError, Attrs,
                reset_type=ResetType, irqs=nirqs, irq_levels=handle._levels,
                unstamped=handle._unstamped, stamp=handle._stamp,
                on_release=released, gpio_inputs=ngpio,
                gpio_levels=handle._inputs, flushes=handle._flushes,
                vclock=handle._vclock, timer=handle._timer,
                clock_inputs=clk_in, clock_outputs=clk_out,
                clock_in_hz=handle._clock_in, clock_out_hz=handle._clock_out,
                reset_request=handle._reset_req)
        except BaseException:
            dev.close()
            raise
        dev._peripheral = peripheral
        peripheral.handle = handle
        try:
            for cname, src in clocks.items():
                dev.clock_in(cname).connect(src)
            self.attach(dev, name=name)
            if base is not None:
                dev.mmio[0].map(base, priority, container)
        except BaseException as exc:
            self._discard_peripheral(dev, exc)
            raise
        if ports:
            # a destroyed peripheral's ports are gone
            self._linked = [e for e in self._linked if not e[1].closed]
            self._linked.append((name, dev, peripheral, handle, ports))
        return dev

    def _discard_peripheral(self, dev: Device, exc: BaseException) -> None:
        """
        Remove the device of an add_peripheral() that failed after the
        bind with exc, which the caller raises unchanged: a realized
        device is destroyed (its unrealize calls the peripheral's
        unrealize() and releases the binding), one that is not realized
        (attach unparented it; its realize may have failed) is unbound
        and its wrapper closed (if the unbind failed, the device's
        finalize releases the binding).  A cleanup failure is not
        raised: it is written to stderr and added to exc as a note
        (U237).
        """
        failures: List[str] = []
        peripheral = dev._peripheral

        def attempt(what: str, fn: Callable[[], None]) -> None:
            try:
                fn()
            except BaseException as cleanup:  # pylint: disable=broad-except
                failures.append(f'{what}: {type(cleanup).__name__}: '
                                f'{cleanup}')

        if not dev.closed:
            realized = False
            try:
                realized = dev.realized
            except BaseException as cleanup:  # pylint: disable=broad-except
                failures.append(f'realized: {type(cleanup).__name__}: '
                                f'{cleanup}')
            if realized:
                attempt('destroy', dev.destroy)
            else:
                attempt('unbind',
                        lambda: self._ext._peripheral_unbind(dev.handle))
                attempt('close', dev.close)
        # normally cleared by the release already; also when the unbind
        # failed (the finalize releases later).  The handle is this
        # attempt's: a second live binding is refused before any device.
        if peripheral is not None and \
                isinstance(peripheral.handle, PeripheralHandle):
            peripheral.handle = None
        dev._peripheral = None
        dev._binding = None
        for failure in failures:
            note = (f'pyqemu: add_peripheral() cleanup after '
                    f'{type(exc).__name__} failed: {failure}')
            try:
                sys.stderr.write(note + '\n')
                if hasattr(exc, 'add_note'):
                    exc.add_note(note)
            except BaseException:  # pylint: disable=broad-except
                pass

    def add_register_block(self, block: Any, name: Optional[str] = None,
                           base: Optional[int] = None,
                           priority: Optional[int] = None,
                           container: Optional[Region] = None,
                           size: Optional[int] = None,
                           origin: Optional[int] = None) -> Device:
        """
        Host the register block of an ``svd_stub`` device (U257) in a new
        pyqemu-regblock sysbus device: block is an ``svd_stub``
        `pyqemu.ir.DeviceNode` (preferred: its impl is checked and its
        hooks are validated), a `pyqemu.svd.SvdPeripheral`, a bare
        `RegisterBlock` (the caller guarantees svd_stub; no hooks), or a
        ready `pyqemu.regblock.RegBlockDescriptor`; size= and origin= go to
        `pyqemu.regblock.descriptor` (the region size rule).  The
        device is configured with the descriptor, attached as
        /machine/<name> (see `attach`) and returned; ``mmio[0]`` is its
        one region, which base= maps (with priority=, in container=) as
        `add_peripheral` does.

        Guest accesses run QEMU's Register API in C, with per-device
        backing storage reset to each register's ``reset`` (masked to
        its width) by realize and every device reset; no Python runs on
        an access, except on a register with runtime register/field
        hooks (U266, OC6-B): their callables are imported here, into a
        `pyqemu.regblock.RegisterHooks` (``dev.register_hooks``) bound
        to the device, which runs them from the Register API callbacks
        of the hooked registers only, with the BQL and the GIL held and
        no exception crossing C (a hook failure fails the access with
        its MemTxResult; `pyqemu.regblock`).  Every device reset gives
        the hooks a fresh ``state``.  The state of a hook whose callable
        declares it with `pyqemu.regblock.migrate_state` migrates with
        the registers (U280, D41 C; a capture or restore failure fails
        the migration); an undeclared hook's state is fresh on the
        destination, as after a reset.
        A block without hooks takes the plain C path.  An access that
        lies inside no register reads 0 or is ignored, logged as a guest
        error and counted (D3).  The
        register state migrates with the machine (OC7-A, U261) behind a
        descriptor check: a destination block that receives the state
        of a source block with another descriptor (layout, masks, reset
        values, size, endianness, names, hook-state declarations, or
        another realize order of the blocks) refuses it.  The check is
        per incoming section: a destination block that the stream has
        no state for (more blocks than the source) is not detected and
        keeps its reset values.

        Checked before QEMU is called: the descriptor's own errors
        (`SchemaError`, `RegisterSchemaError`, `RegisterConflictError`,
        and the hook errors), a hook callable that does not import
        (`UnsupportedHookError`), a bad name, and
        the mapping's checks (range, overlap, a container that is an
        alias or a device's region).  If a later step fails, the device
        is removed again before the error is raised; a failed realize is
        a construction failure (D26).
        """
        self._check_thread('add_register_block()')
        self._check_hook('add_register_block()')
        if isinstance(block, RegBlockDescriptor):
            if size is not None or origin is not None:
                raise ValueError('size= and origin= do not go with a '
                                 'descriptor')
            desc = block
        else:
            desc = _regblock_descriptor(block, size=size, origin=origin)
        if name is not None and (not isinstance(name, str) or
                                 not _NAME.match(name)):
            raise ValueError(f'invalid device name {name!r}')
        if name is not None and name in self.props:
            raise ValueError(f'the machine has a property {name!r} already')
        if base is None:
            if priority is not None or container is not None:
                raise ValueError('priority= and container= go with base=')
        else:
            self._check_peripheral_map(_Span(desc.name, desc.size), base,
                                       priority, container)
        hooks = _RegisterHooks(desc) if desc.hooks else None
        dev = Device('pyqemu-regblock')
        try:
            self._ext._regblock_configure(
                dev.handle, desc.name, desc.size, desc.endianness,
                desc.c_specs(), desc.device,
                hooks.state_schema if hooks is not None else None)
            if hooks is not None:
                dev._binding = self._ext._regblock_bind_hooks(dev.handle,
                                                              hooks)
                dev._reg_hooks = hooks
        except BaseException:
            dev.close()
            raise
        try:
            self.attach(dev, name=name)
            if base is not None:
                dev.mmio[0].map(base, priority, container)
        except BaseException as exc:
            self._discard_device(dev, exc, 'add_register_block()')
            raise
        return dev

    def _discard_device(self, dev: Device, exc: BaseException,
                        what: str) -> None:
        """
        Remove the device of a failed add_register_block(), as
        `_discard_peripheral` does without a binding: destroy it if it
        is realized, close the wrapper otherwise; a cleanup failure is
        written to stderr and noted on exc, which the caller raises.
        """
        try:
            if not dev.closed:
                if dev.realized:
                    dev.destroy()
                else:
                    dev.close()
        except BaseException as cleanup:  # pylint: disable=broad-except
            note = (f'pyqemu: {what} cleanup after {type(exc).__name__} '
                    f'failed: {type(cleanup).__name__}: {cleanup}')
            try:
                sys.stderr.write(note + '\n')
                if hasattr(exc, 'add_note'):
                    exc.add_note(note)
            except BaseException:  # pylint: disable=broad-except
                pass

    def _check_peripheral_map(self, region: MMIORegion, base: Any,
                              priority: Any, container: Any) -> None:
        """
        The shared mapping checks, before QEMU is changed: of
        `_add_region` (add_ram, add_rom, add_container, add_alias), and
        of MMIO.map(), add_peripheral and add_register_block with base=,
        before the device.  Range, priority, a container that is an
        alias or a device's region (not of machine lifetime), fit and,
        without priority, overlap in the container.
        """
        _check_range(base, region.size)
        if priority is not None and (isinstance(priority, bool) or
                                     not isinstance(priority, int)):
            raise TypeError('priority must be an int or None')
        if priority is not None and not -(1 << 31) <= priority < (1 << 31):
            raise ValueError(f'priority {priority} is out of range')
        if container is not None and not isinstance(container, Region):
            raise TypeError('container must be a Region or None')
        cpath = None
        if container is not None and not isinstance(container, Memory):
            cpath = container.path
            if cpath == self._ext.system_memory_path():
                cpath = None
        if cpath is not None:
            cinfo = self._ext.memory_region_info(cpath)
            if cinfo['alias']:
                raise ValueError(f'the container {cpath} is an alias, whose '
                                 f'subregions are not rendered')
            if not cinfo['machine_lifetime']:
                raise ValueError(f'the container {cpath} is a device\'s '
                                 f'region, which does not live as long as '
                                 f'the machine')
            csize = cinfo['size']
            if base + region.size > csize:
                raise ValueError(f'region {region.name} at {base:#x}'
                                 f'+{region.size:#x} does not fit in the '
                                 f'container {cpath} (size {csize:#x})')
        if priority is None:
            if cpath is None:
                other = self._ext.memory_region_overlap(base, region.size)
            else:
                other = self._ext.memory_region_overlap_in(cpath, base,
                                                           region.size)
            if other is not None:
                raise ValueError(f'region {region.name} at {base:#x}'
                                 f'+{region.size:#x} overlaps the region '
                                 f'{other or "(unnamed)"}; pass a priority '
                                 f'to overlap it')

    # Inspection

    @property
    def phase(self) -> str:
        """new, preconfig, initializing, hook, ready, failed or closed."""
        return self._phase

    @property
    def handle(self) -> Any:
        """The ObjectHandle of the machine object."""
        if self._handle is None or self._handle.released:
            raise ValueError('the machine is closed')
        return self._handle

    @property
    def path(self) -> str:
        return self._ext.object_get_canonical_path(self.handle)

    @property
    def props(self) -> _Props:
        return _Props(self)

    @property
    def cpus(self) -> List[CPU]:
        """The CPUs by cpu_index; each a new wrapper with its reference."""
        self.handle  # pylint: disable=pointless-statement
        cpus = []
        while True:
            handle = self._ext.qemu_get_cpu(len(cpus))
            if handle is None:
                return cpus
            cpus.append(CPU(self, handle))

    @property
    def memory(self) -> Memory:
        """The system memory container and address space."""
        self.handle  # pylint: disable=pointless-statement
        return Memory(self, self._ext.system_memory_path())

    @property
    def sysbus(self) -> Bus:
        """The main system bus (sysbus_get_default())."""
        self.handle  # pylint: disable=pointless-statement
        return Bus(self, self._ext.sysbus_get_default())

    @property
    def rtc(self) -> RTCPolicy:
        """
        The RTC policy this machine was launched with (U48): its mode,
        epoch, offset and ``-rtc`` argument.  A `reset` keeps the RTC on
        that timeline; only a new machine starts it at ``start`` again.
        """
        assert self._rtc is not None
        return self._rtc

    @property
    def ram(self) -> Optional[Region]:
        """The main RAM of ram_size= (not mapped by default), or None."""
        path = self._ext._board_ram(self.handle)
        return None if path is None else Region(self, path)

    # P6/P7

    def reset(self) -> None:
        """
        Reset the machine: qemu_system_reset() when the VM is stopped, a
        reset request to the main loop when it runs.
        """
        self._check_thread('reset()')
        self._check_ready('reset()')
        if self._ext.runstate_is_running():
            self._ext.qemu_system_reset_request()
        else:
            self._ext.qemu_system_reset()

    def run(self) -> int:
        """
        Start the VM and run the main loop until a shutdown request (the
        guest's, a signal's, a debugger's ``kill``); return its exit
        status with the VM stopped (run state "shutdown").  With a gdb
        endpoint of ``wait=True`` (D91 GD3) the VM is not started: the
        debugger's continue starts it.  The gdb stub is served only
        while this runs; a debugger thread must not use this module's
        wrappers meanwhile (the main loop holds the BQL).  Once per
        machine (Q7: interactive control is a spawned machine's QMP).  A
        machine that waits for an incoming migration (``-incoming
        defer``, given only through the private ``_local`` extra
        arguments; U261 tests) is not started: the migration resumes it
        or leaves it paused, and a VM that is not running at the end
        keeps its run state.
        """
        self._check_callback()
        self._check_ready('run()')
        self._check_thread('run()')
        if self._ran:
            raise RuntimeError('run() runs once per machine')
        self._ran = True
        # D91 GD3: a gdb endpoint with wait=True leaves the VM stopped;
        # the debugger's continue (or a spawned child's QMP cont)
        # starts it
        wait = self._gdb is not None and self._gdb_started and \
            self._gdb.wait
        return self._ext._run_main_loop(not wait)

    # P8

    def close(self) -> None:
        """
        Release every wrapper of this machine (newest first) and the
        machine's reference, then qemu_cleanup() once.  Idempotent; the
        process cannot host another machine afterwards, and a low-level
        handle still held raises RuntimeError on use (its reference is
        leaked, never dropped).
        """
        self._check_callback()
        if self._phase == 'closed':
            return
        self._check_thread('close()')
        if self._phase in ('initializing', 'preconfig', 'hook'):
            raise RuntimeError('close() inside the construction')
        self._teardown()

    def _check_thread(self, what: str) -> None:
        self._check_callback()
        if threading.get_ident() != self._thread:
            raise RuntimeError(f'{what} runs on the thread that built the '
                               f'machine (it holds the BQL)')

    def _attach_vclock(self) -> Any:
        """
        Attach the virtual-clock hook (U216) for lockstep, before `run`
        (Q9: no instruction runs before the first GRANT); the
        extension's ``_VClock``.  RuntimeError for a second attach, after
        run(), or when QEMU refuses it (the icount mode).
        """
        self._check_thread('lockstep attach')
        self._check_ready('lockstep attach')
        if self._vclock is not None:
            raise RuntimeError('lockstep: the machine already has a '
                               'virtual-clock hook')
        if self._ran:
            raise RuntimeError('lockstep: the virtual-clock hook attaches '
                               'before run()')
        try:
            self._vclock = self._ext._vclock_attach(self.handle)
        except Exception as exc:
            raise RuntimeError(f'lockstep: cannot attach the virtual-clock '
                               f'hook: {exc}') from exc
        return self._vclock

    def _release_vclock(self) -> None:
        """Detach and release the hook (BQL; its users have stopped)."""
        vclock, self._vclock = self._vclock, None
        if vclock is None or vclock.released:
            return
        vclock.detach()
        try:
            vclock.release()
        except RuntimeError as exc:
            # a post_grant() still in flight: leak the reference rather
            # than free the object under it
            print(f'pyqemu: virtual-clock hook not released: {exc}',
                  file=sys.stderr)

    def _teardown(self) -> None:
        global _live  # pylint: disable=global-statement
        self._check_callback()
        if _live is not None and _live() is self:
            _live = None
        if self._vclock is not None and self._phase != 'closed':
            self._release_vclock()
        for ref in reversed(self._wrappers):
            wrapper = ref()
            if wrapper is not None:
                wrapper.close()
        self._wrappers = []
        self._linked = []
        self._link_sources = []
        self._can = {}
        self._chardevs = {}
        self._clusters = {}
        for nd in self._netdevs.values():
            nd.close()
        self._netdevs = {}
        for drive in self._drives.values():
            drive.close()
        self._drives = {}
        # qemu_cleanup() below closes their nodes
        for image in self._images.values():
            image._machine = None
        self._images = {}
        handle, self._handle = self._handle, None
        if handle is not None and not handle.released:
            self._ext.object_unref(handle)
        self._phase = 'closed'
        try:
            if self._construction is not None:
                self._construction.close()
        finally:
            self._remove_gdb_dir()

    def __enter__(self) -> 'Machine':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return f'<Machine {self._phase}>'

    # Spawned machines

    @classmethod
    def spawn(cls, target: str, build: str,
              **opts: Any) -> 'SpawnedMachine':
        """
        Build the machine in a Python child process and return it,
        running, controlled over QMP.  build is "module:function",
        imported in the child and called as function(m, **build_args).
        Options: those of `local`, all JSON values except rtc, plus

        - build_args: a JSON object of keyword arguments for build
        - pythonpath: directories prepended to the child's PYTHONPATH
        - launch_timeout: seconds to wait for the construction (30)
        - shutdown_timeout: seconds to wait for the exit on close (30)
        - link: a ``pyqemu.link.Coordinator`` (of this process) to which
          the child connects as ``peer_id`` over a socketpair, after
          its construction and before the VM starts
        - peer_id: the child's peer id on the link (with link=)
        - gdb: as for `local` (D91), resolved here (``unix=True`` and
          the ``unix`` launcher default get a fresh path in a new 0700
          directory, removed when the child is reaped); `gdb` reports
          the endpoint, also in the child's ready report.  A stub the
          child cannot start (a port in use, a ``chardev:`` that is not
          the build's socket) is a ``pyqemu.LaunchError``.  With
          ``wait=True`` the child stays stopped until gdb continues it
          or QMP ``cont``; in lockstep its hook is attached all the
          same, so the barrier waits for it.  A child launched with
          ``gdb=False`` can start its stub later with
          `SpawnedMachine.start_gdb()`
        - sync: a `pyqemu.sync.SyncPolicy`; default the coordinator's.
          ``clock_synchronized`` (lockstep) needs link= with a time
          master of the same policy and a declared peer_id; the child
          runs under ``-icount shift=N,sleep=off`` (icount= overrides
          N, see `pyqemu.sync.check_icount`; the default N comes from
          the peer's total rate, its declared core clock times the
          machine's effective CPU count, ``cpus=`` or 1 (D75
          approximation; the effective count supersedes a declared
          ``cores=``), else the reference frequency), attaches the
          virtual-clock hook before the VM starts, and stops its
          machine when its link goes DOWN.
          Lockstep runs under icount, which disables MTTCG: the child is
          forced to RR (``tcg_thread='single'``) and an explicit
          ``tcg_thread='multi'`` is refused.  Its ``rtc`` is the default
          rtc=; another rtc= is refused.
          ``performance`` (U46) puts up no barrier: the child keeps its
          own pacing, the default host-paced virtual clock or the
          icount= it was given (checked by
          `pyqemu.sync.icount_pacing`: a fixed ``shift=N`` with sleep on
          or off, or adaptive ``shift=auto``); with link= the coordinator
          must have the same policy and reports the child's pacing
          source and its measured pace (``Coordinator.time_status``);
          the child stamps link frames with its virtual time, sends
          advisory CLOCK heartbeats, and a link DOWN only detaches it.
          Everything is checked before the child is launched.

        rtc is a `pyqemu.rtc.RTCPolicy` resolved here, in the
        coordinator: the default ``RTCPolicy()`` captures the host UTC
        time of this call, so peers that must share an emulated epoch
        get one policy object (U48).  The child launches QEMU with the
        policy's explicit ``-rtc`` argument and reports it back; a
        mismatch is a ``pyqemu.LaunchError``.

        A failed construction (build raised, or a component failed
        inside it, D26) raises `ConstructionError` once the child has
        exited; a child that fails before build is called (the extension
        or the build module cannot be imported, no datadir, an option
        QEMU refuses) raises ``pyqemu.LaunchError``.  A child that
        exits on its own after its ready report, before the QMP
        connection is up or while a QMP command sees the link break as
        it exits, is reaped and raises ``pyqemu.MachineExited`` (a QMP
        connect failure while the child remains alive through the grace
        stays a ``LaunchError``; a QMP command failure while it stays
        alive is a ``pyqemu.MachineError``).
        """
        return SpawnedMachine(target, build, opts)


_LOCAL_TOKEN = object()


def _shared_windows(value: Any) -> List[SharedWindow]:
    """
    D70: the shared_memory= option of Machine.spawn, checked before the
    launch: a sequence of `SharedMemory` (the whole file) or
    `SharedWindow` (the permitted window), open, with distinct names.
    """
    if value is None:
        return []
    if isinstance(value, (SharedMemory, SharedWindow, str, bytes)):
        raise TypeError('shared_memory must be a sequence of SharedMemory '
                        'or SharedWindow')
    out: List[SharedWindow] = []
    for item in value:
        if isinstance(item, SharedMemory):
            item = item.window()
        if not isinstance(item, SharedWindow):
            raise TypeError(f'shared_memory: {type(item).__name__} is not '
                            f'a SharedMemory or SharedWindow')
        item.fd  # pylint: disable=pointless-statement  (ValueError: closed)
        if any(w.name == item.name for w in out):
            raise ValueError(f'shared_memory: {item.name!r} is given twice')
        out.append(item)
    return out


class ConstructionError(MachineError):
    """
    A spawned machine's construction failed once build was called (the
    coordinator's side of the extension's ConstructionError; a different
    class, see the module docstring).  ``error_type`` is the type name of
    the child's exception (the extension's ConstructionError), ``cause``
    the type name of its cause (what build raised, or the RealizeError
    of D26), ``exitcode`` the child's exit status and ``output`` its
    stdout and stderr.
    """

    def __init__(self, message: str, error_type: str, cause: Optional[str],
                 exitcode: Optional[int], output: Optional[str]):
        super().__init__(message)
        self.error_type = error_type
        self.cause = cause
        self.exitcode = exitcode
        self.output = output


class SpawnedMachine:
    """
    A pyqemu-board machine in a child process (`Machine.spawn`): the
    child runs P0-P7 and serves QMP on a socketpair until it is told to
    quit.  Use as a context manager or call `close`.  Like
    `pyqemu.MachineProcess`, it is started on the main thread of a
    process that has not imported an extension, and the child exits
    with its parent where QEMU supports it.  Its QMP client is the one
    of `pyqemu.MachineProcess` (async, on a private loop thread joined
    when the child is reaped); its QMP events are `events`, the
    `pyqemu.QMPEvents` of `pyqemu.MachineProcess.events` with a
    ``_SPAWN_MAX_EVENTS`` buffer.  Its event listeners run on that loop
    thread, where `qmp`, `close` and `kill` raise MachineError.

    `start_gdb(endpoint=None)` starts a gdb stub on a running child
    that was launched without ``gdb=``, over QMP's HMP ``gdbserver``
    command, and returns the resolved `GdbEndpoint`; `gdb` and
    `gdb_endpoint` report it afterwards.  Launching with ``gdb=False``
    is the intended way under a launcher ``--gdb`` default (the child
    does not apply the default again).  One stub per process: a child
    launched with ``gdb=`` or a second `start_gdb()` raises
    MachineError.
    """

    # pylint: disable=too-many-instance-attributes

    # The QMP loop thread once connected, kept after it stops: qmp,
    # close, kill and _reap refuse to run on it (a QMP event listener)
    _qmp_thread: Optional[threading.Thread] = None
    # D91: the resolved gdb endpoint, its 0700 directory (removed when
    # the child is reaped) and the ready report's snapshot; class
    # defaults so that a partly constructed instance reaps cleanly
    _gdb: Optional[GdbEndpoint] = None
    _gdb_dir: Optional[str] = None
    _gdb_info: Optional[ChardevInfo] = None

    def __init__(self, target: str, build: str, opts: Dict[str, Any]):
        module = _module_name(target)
        if not isinstance(build, str) or not _BUILD_REF.match(build):
            raise ValueError(f'build must be "module:function", not '
                             f'{build!r}')
        _check_opts(opts, _SPAWN_OPTS)
        local = {k: opts[k] for k in _LOCAL_OPTS if k in opts}
        link = self._check_sync(opts, local)
        # The default datadir is found next to the extension, which only
        # the child imports (through its PYTHONPATH and pythonpath=)
        checked = _validate_local(module, local, resolve_datadir=False)
        self._rtc: RTCPolicy = checked['rtc']
        self._icount: Optional[str] = checked['icount']
        local.pop('rtc', None)
        # D91: the endpoint is resolved here (a unix=True one gets its
        # 0700 directory now, removed when the child is reaped) and
        # passed explicitly, so the child does not apply the launcher
        # default again
        local.pop('gdb', None)
        self._gdb = checked['gdb']
        build_args = opts.get('build_args') or {}
        if not isinstance(build_args, dict):
            raise TypeError('build_args must be a dict')
        pythonpath = [os.path.abspath(p) for p in opts.get('pythonpath', ())]
        shared = _shared_windows(opts.get('shared_memory'))
        self._launch_timeout = float(opts.get('launch_timeout', 30.0))
        self._shutdown_timeout = float(opts.get('shutdown_timeout', 30.0))
        loaded = loaded_extensions()
        if loaded:
            raise ExtensionLoadedError(
                f'the coordinator has loaded {", ".join(loaded)}; spawn '
                f'machines from a process that never imports the extension')
        if EXIT_WITH_PARENT and \
                threading.current_thread() is not threading.main_thread():
            raise MachineError('Machine.spawn() runs on the main thread '
                               '(the child exits with the forking thread)')
        self._shift: Optional[int] = None
        if self._sync is not None and self._sync.lockstep:
            self._launch_lockstep(link, local)
        self._qmp: Optional[_QMPClient] = None
        self._qmp_loop: Optional[_LoopThread] = None
        self._events = QMPEvents(_SPAWN_MAX_EVENTS)
        self._proc: Optional[subprocess.Popen] = None  # type: ignore
        self._stderr: Any = None
        self._output: Optional[str] = None
        self._exitcode: Optional[int] = None
        self._session: Any = None
        # the child rebuilds the policy with this explicit epoch
        rtc_config = self._rtc._config()  # pylint: disable=protected-access
        config = {'target': target, 'build': build, 'build_args': build_args,
                  'opts': local, 'rtc': rtc_config, 'gdb': None,
                  # D70: the child inherits each fd under its number
                  'shared_memory': [w._config() for w in shared]}
        link_socks = None
        if link is not None:
            # pylint: disable=import-outside-toplevel
            from .link import schema as link_schema
            module_pb = link_schema.loaded() or link.pb
            gendir = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(module_pb.__file__))))
            link_socks = socket.socketpair()
            config['link'] = {
                'fd': link_socks[1].fileno(), 'peer_id': self._peer_id,
                'lockstep': self._sync is not None and self._sync.lockstep,
                'gendir': gendir, 'heartbeat_ms': link.heartbeat_ms,
                'heartbeat_misses': link.heartbeat_misses,
                'timeout': self._launch_timeout}
        try:
            if self._gdb is not None:
                # a unix=True endpoint gets its 0700 directory only now,
                # after the checks; removed on any failure below and when
                # the child is reaped
                # pylint: disable-next=protected-access
                self._gdb, self._gdb_dir = self._gdb._resolve()
                # pylint: disable-next=protected-access
                config['gdb'] = self._gdb._config()
            # JSON check now, not in the child
            config_json = json.dumps(config)
            if link_socks is not None:
                # pylint: disable=import-outside-toplevel
                from .link import SocketTransport
                self._session = link.attach(
                    SocketTransport(link_socks[0], private=True))
                if self._pacing is not None and link._time is not None:
                    # performance mode: the observer reports this pacing
                    # source and RTC for this session only (the child
                    # has not started, so no HELLO has arrived yet)
                    # pylint: disable-next=protected-access
                    link._time.register_pacing(self._session, self._pacing)
        except BaseException:
            if link_socks is not None:
                link_socks[0].close()
                link_socks[1].close()
            self._remove_gdb_dir()
            raise
        try:
            self._start(config_json, pythonpath,
                        None if link_socks is None else link_socks[1],
                        tuple(w.fd for w in shared))
        except BaseException:
            # a launch that failed before the child could be reaped
            # (Popen itself) leaves the directory otherwise
            self._remove_gdb_dir()
            raise

    def _check_sync(self, opts: Dict[str, Any],
                    local: Dict[str, Any]) -> Any:
        """
        U47, D67: check sync=, link= and peer_id= before anything is
        launched, apply the policy's defaults to ``local`` (rtc=, and in
        lockstep ``tcg_thread='single'``: icount disables MTTCG, so RR
        is forced and an explicit ``'multi'`` is refused), and check the
        launch with the time master.  ``_launch_lockstep`` later sets
        icount= and registers the launch.  Returns the coordinator, or
        None.
        """
        sync = opts.get('sync')
        link = opts.get('link')
        peer_id = opts.get('peer_id')
        if sync is not None and not isinstance(sync, SyncPolicy):
            raise TypeError(f'sync must be a pyqemu.sync.SyncPolicy, not '
                            f'{type(sync).__name__}')
        if link is not None:
            # pylint: disable=import-outside-toplevel
            from .link import Coordinator
            if not isinstance(link, Coordinator):
                raise TypeError(f'link must be a pyqemu.link.Coordinator, '
                                f'not {type(link).__name__}')
            if not isinstance(peer_id, str) or not peer_id:
                raise ValueError('link= needs peer_id=, the child\'s peer id')
            if sync is None:
                sync = link.sync
            elif link.sync is not None and sync != link.sync:
                raise ValueError('sync= differs from the policy of the '
                                 'link coordinator')
        elif peer_id is not None:
            raise ValueError('peer_id= needs link=')
        self._sync: Optional[SyncPolicy] = sync
        self._peer_id: Optional[str] = peer_id
        self._pacing: Optional[Dict[str, Any]] = None
        if sync is None:
            return link
        rtc = local.get('rtc')
        if rtc is None:
            local['rtc'] = sync.rtc
        elif rtc != sync.rtc:
            raise ValueError('rtc= differs from the rtc of the sync policy')
        if not sync.lockstep:
            # U46: the instance keeps its own pacing; icount= must be a
            # usable one (pyqemu.sync.icount_pacing), and a link
            # coordinator must observe this same policy
            self._pacing = icount_pacing(local.get('icount'))
            if link is not None and link.sync is None:
                raise ValueError('performance: the link coordinator has no '
                                 'sync policy (Coordinator(sync=)); its '
                                 'pace would not be observed')
            return link
        if link is None:
            raise ValueError('lockstep (clock_synchronized) needs link=, the '
                             'pyqemu.link.Coordinator that grants time')
        # D67: lockstep runs under icount, which disables MTTCG; the
        # child is forced to RR (single) and an explicit multi is refused.
        thread = local.get('tcg_thread')
        if thread == 'multi':
            raise ValueError("lockstep: icount disables MTTCG; "
                             "tcg_thread='multi' is refused (RR is forced)")
        if thread is None:
            local['tcg_thread'] = 'single'
        master = link._time  # pylint: disable=protected-access
        if master is None or not master.lockstep:
            raise ValueError('lockstep: the link coordinator has no '
                             'clock_synchronized policy (Coordinator(sync=))')
        master.check_launch(peer_id)
        icount = local.get('icount')
        if icount is not None:
            check_icount(icount)
        return link

    def _launch_lockstep(self, link: Any, local: Dict[str, Any]) -> None:
        """
        U47, once every other option was checked: freeze the time
        master's composition (`Coordinator.declare` is refused from now
        on), derive the default ``-icount shift=N,sleep=off`` and record
        the peer's shift with the master.  Only here, so a spawn refused
        for an unrelated option freezes nothing.

        D75: the machine's effective CPU count (``cpus=``, default 1)
        is passed to the master as the peer's ``cores`` and supersedes
        any count declared on the coordinator, so a multi-CPU peer takes
        its default shift from the total rate ``cpu_hz * cores`` (an
        approximation); an explicit ``icount=`` wins as before.
        """
        master = link._time  # pylint: disable=protected-access
        cores = local.get('cpus') or _SMP_DEFAULT_CPUS
        icount = local.get('icount')
        if icount is None:
            shift = master.default_shift(self._peer_id, cores)
            local['icount'] = f'shift={shift},sleep=off'
        else:
            shift = check_icount(icount)
        master.launch(self._peer_id, shift, cores=cores)
        self._icount = local['icount']
        self._shift = shift

    def _start(self, config_json: str, pythonpath: List[str],
               link_sock: Optional[socket.socket] = None,
               shared_fds: tuple = ()) -> None:
        parent_sock, child_sock = socket.socketpair()
        report_r, report_w = os.pipe()
        # pylint: disable=consider-using-with
        self._stderr = tempfile.TemporaryFile(mode='w+b')
        env = dict(os.environ)
        # the child imports this same pyqemu package
        pkgroot = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = pythonpath + [pkgroot]
        if env.get('PYTHONPATH'):
            paths.append(env['PYTHONPATH'])
        env['PYTHONPATH'] = os.pathsep.join(paths)
        fds = (child_sock.fileno(), report_w)
        if link_sock is not None:
            fds += (link_sock.fileno(),)
        # D70: the coordinator's memfds stay its own (SharedMemory owns
        # them); the child gets copies under the same numbers
        fds += shared_fds
        try:
            self._proc = subprocess.Popen(
                [sys.executable, '-c',
                 'import sys, pyqemu.board as b; '
                 'sys.exit(b._child_main(sys.argv[1:]))',
                 config_json, str(child_sock.fileno()), str(report_w)],
                env=env, stdin=subprocess.DEVNULL,
                stdout=self._stderr, stderr=self._stderr,
                pass_fds=fds)
        except BaseException:
            parent_sock.close()
            self._stderr.close()
            os.close(report_r)
            self._close_session('launch failed')
            raise
        finally:
            child_sock.close()
            os.close(report_w)
            if link_sock is not None:
                link_sock.close()
        try:
            report = self._read_report(report_r)
        except LaunchError as exc:
            parent_sock.close()
            self.kill()
            raise LaunchError(f'{exc}; child killed', self._exitcode,
                              'pyqemu.board child', self._output) from exc
        except BaseException:
            parent_sock.close()
            self.kill()
            raise
        finally:
            os.close(report_r)
        if report is None or report.get('status') != 'ready':
            parent_sock.close()
            self._reap(self._shutdown_timeout)
            if report is None:
                raise LaunchError(f'the machine child exited with '
                                  f'{self._exitcode} before it was ready',
                                  self._exitcode, 'pyqemu.board child',
                                  self._output)
            if report['phase'] == 'setup':
                raise LaunchError(f'the machine child failed before its '
                                  f'construction: {report["type"]}: '
                                  f'{report["message"]}', self._exitcode,
                                  'pyqemu.board child', self._output)
            msg = (f'the machine construction failed: {report["type"]}: '
                   f'{report["message"]}')
            raise ConstructionError(msg, report['type'], report.get('cause'),
                                    self._exitcode, self._output)
        if report.get('rtc') != self._rtc.argument:
            parent_sock.close()
            self.kill()
            raise LaunchError(f'the machine child applied -rtc '
                              f'{report.get("rtc")!r}, not '
                              f'{self._rtc.argument!r}; child killed',
                              self._exitcode, 'pyqemu.board child',
                              self._output)
        # D91: the gdb stub's chardev as the child saw it once started
        gdb_report = report.get('gdb')
        if (self._gdb is None) != (gdb_report is None) or (
                gdb_report is not None and (
                    not isinstance(gdb_report, dict) or
                    gdb_report.get('label') != self._gdb.label or
                    not isinstance(gdb_report.get('filename'), str))):
            parent_sock.close()
            self.kill()
            raise LaunchError(f'the machine child reported the gdb endpoint '
                              f'{gdb_report!r} for {self._gdb!r}; child '
                              f'killed', self._exitcode,
                              'pyqemu.board child', self._output)
        if gdb_report is not None:
            self._gdb_info = ChardevInfo(gdb_report['label'],
                                         gdb_report['filename'])
        # lockstep: the shift the attached hook read from QEMU (the
        # attach itself refused anything but fixed-shift icount with
        # sleep=off); the -icount text is only the child's argv
        if report.get('icount_shift') != self._shift:
            parent_sock.close()
            self.kill()
            raise LaunchError(f'the machine child runs icount shift '
                              f'{report.get("icount_shift")!r}, not '
                              f'{self._shift!r}; child killed',
                              self._exitcode, 'pyqemu.board child',
                              self._output)
        self._connect(parent_sock)

    def _close_session(self, reason: str) -> None:
        session, self._session = self._session, None
        if session is not None:
            session.close(reason)

    def _read_report(self, fd: int) -> Optional[Dict[str, Any]]:
        """
        The child's one-line JSON report, or None if it exited without
        one.  LaunchError on a timeout or a malformed report; the caller
        closes the QMP socket and kills and reaps the child.  A report is
        {"status": "ready"} or {"status": "error", "phase": "setup" or
        "build", "type", "message", "cause"}; see _child_main.
        """
        deadline = time.monotonic() + self._launch_timeout
        data = b''
        while not data.endswith(b'\n'):
            left = deadline - time.monotonic()
            if left <= 0:
                raise LaunchError(f'no construction report within '
                                  f'{self._launch_timeout} s',
                                  None, 'pyqemu.board child', None)
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                return None
            data += chunk
        try:
            report = json.loads(data.decode())
        except ValueError as exc:
            raise LaunchError(f'malformed construction report {data!r}',
                              None, 'pyqemu.board child', None) from exc
        if not isinstance(report, dict) or 'status' not in report or (
                report['status'] != 'ready' and (
                    not {'type', 'message', 'phase'} <= set(report) or
                    report['phase'] not in _CHILD_PHASES)):
            raise LaunchError(f'malformed construction report {data!r}',
                              None, 'pyqemu.board child', None)
        return report

    def _connect(self, sock: socket.socket) -> None:
        """
        Connect the async QMP client (on a private loop thread, like
        MachineProcess) within launch_timeout.  A child that exits on
        its own meanwhile is MachineExited; a timeout, or a failure while
        the child stays alive through the exit grace, kills it and is a
        LaunchError.  Nothing is left behind on failure.
        """
        proc = self._proc
        assert proc is not None
        loop: Optional[_LoopThread] = None
        client: Optional[_QMPClient] = None
        try:
            loop = _LoopThread(f'spawn-{proc.pid}')
            self._qmp_thread = loop.thread
            client = loop.call(self._new_client(f'spawn-{proc.pid}'))
            loop.call(_qmp_connect(client, sock, self._launch_timeout))
        except BaseException as exc:
            if not isinstance(exc, _Timeout) and isinstance(exc, Exception):
                # The child reported ready already, so a connect failure
                # while it exits on its own (a guest that shut the
                # machine down) is a typed exit, not a launch failure.
                # The grace covers a child still in qemu_cleanup().
                try:
                    proc.wait(timeout=_EXIT_GRACE)
                except subprocess.TimeoutExpired:
                    pass
            exited = proc.poll() is not None
            try:
                self.kill()  # reaps; kills only a child still alive
            finally:
                if loop is not None:
                    _close_qmp_link(client, loop)
                sock.close()  # no-op if the client took it over
            if not isinstance(exc, Exception):
                raise
            if exited and not isinstance(exc, _Timeout):
                raise MachineExited(
                    f'the machine child exited with {self._exitcode} '
                    f'before the QMP connect', self._exitcode,
                    self._output) from exc
            if isinstance(exc, _Timeout):
                reason = f'no QMP greeting within {self._launch_timeout} s'
            else:
                reason = f'{type(exc).__name__}: {exc}'
            raise LaunchError(f'QMP connect failed: {reason}', self._exitcode,
                              'pyqemu.board child', self._output) from exc
        self._qmp, self._qmp_loop = client, loop
        self._events._start()  # pylint: disable=protected-access

    async def _new_client(self, name: str) -> _QMPClient:
        # Built on the machine's loop, like MachineProcess._new_client;
        # events go to the bounded QMPEvents buffer and its listeners
        # pylint: disable-next=protected-access
        return _QMPClient(name, self._events._deliver)

    def _close_qmp(self) -> None:
        """Close the QMP client and its loop thread, and end the event
        waits.  Idempotent."""
        client, loop = self._qmp, self._qmp_loop
        self._qmp = self._qmp_loop = None
        try:
            if loop is not None:
                _close_qmp_link(client, loop)
        finally:
            # waiters are released whatever the teardown did
            self._events._stop()  # pylint: disable=protected-access

    def _refuse_listener(self, what: str) -> None:
        _refuse_on_loop_thread(self._qmp_thread, 'spawned machine', what)

    # Control

    @property
    def events(self) -> QMPEvents:
        """
        The child's QMP events (U317, `pyqemu.QMPEvents`): listeners,
        async iteration, `QMPEvents.wait`/`QMPEvents.drain` and the drop
        count of a bounded buffer.  Waits end once the child is reaped
        (`close`, `kill`, or a command that found it exited).
        """
        return self._events

    @property
    def pid(self) -> Optional[int]:
        return None if self._proc is None else self._proc.pid

    @property
    def exitcode(self) -> Optional[int]:
        return self._exitcode

    @property
    def rtc(self) -> RTCPolicy:
        """
        The RTC policy the child was launched with (U48); the child
        reported its ``-rtc`` argument as `RTCPolicy.argument`.  A
        machine reset keeps the RTC on that timeline; a new spawn with
        the same policy starts it at ``start`` again.
        """
        return self._rtc

    def rtc_time(self, path: str = '/machine',
                 prop: str = 'rtc-time') -> datetime.datetime:
        """
        The guest RTC's current time as an aware UTC datetime, read with
        QMP qom-get from an existing ``struct tm`` property: the
        machine's ``rtc-time`` alias or an RTC device's ``date``, where
        the board has one (an mc146818 or spapr RTC; a PL031 has none,
        read its RTCDR instead).  CommandError if there is no such
        property.
        """
        return struct_tm_to_datetime(self.qmp('qom-get', path=path,
                                              property=prop))

    @property
    def output(self) -> Optional[str]:
        """The child's stdout and stderr, once it is reaped."""
        return self._output

    @property
    def sync(self) -> Optional[SyncPolicy]:
        """The synchronization policy of the child (U47), or None."""
        return self._sync

    @property
    def icount(self) -> Optional[str]:
        """The ``-icount`` argument the child was launched with, or
        None.  In lockstep the child's ready report confirms the shift
        its virtual-clock hook read from QEMU, and the hook's attach
        refused anything but a fixed shift with sleep=off."""
        return self._icount

    @property
    def peer_id(self) -> Optional[str]:
        """The child's peer id on the link, or None without link=."""
        return self._peer_id

    def qmp(self, command: str, **arguments: Any) -> Any:
        """
        Run one QMP command and return its return value; CommandError
        for an error response, MachineExited (after reaping) if the
        child exited, and MachineError if the link failed or timed out
        (launch_timeout) while the child stays alive.  MachineError from
        one of its QMP event listeners (`events`).
        """
        self._refuse_listener('qmp')
        client, loop = self._qmp, self._qmp_loop
        if client is None or loop is None:
            raise MachineError('the machine is not running')
        try:
            return loop.call(_qmp_execute(client, command, arguments or None,
                                          self._launch_timeout))
        except ExecuteError as exc:
            raise CommandError(command, dict(exc.received['error'])) from exc
        except Exception as exc:
            if self._proc is not None:
                # The link breaking while the child runs qemu_cleanup()
                # is a typed exit, not a QMP failure: wait the exit
                # grace before deciding, like _connect.
                if self._proc.poll() is None:
                    try:
                        self._proc.wait(timeout=_EXIT_GRACE)
                    except subprocess.TimeoutExpired:
                        pass
                if self._proc.poll() is not None:
                    self.close()
                    raise MachineExited(f'the machine child exited with '
                                        f'{self._exitcode}',
                                        self._exitcode,
                                        self._output) from exc
            if isinstance(exc, _Timeout):
                raise MachineError(f'no QMP response to {command} within '
                                   f'{self._launch_timeout} s') from exc
            raise MachineError(f'QMP {command} failed: {type(exc).__name__}: '
                               f'{exc}') from exc

    def chardevs(self) -> Dict[str, ChardevInfo]:
        """
        The child's chardevs (D80; its build's `Machine.add_chardev`) by
        name, as `ChardevInfo`, from QMP ``query-chardev``; the child's
        own QMP chardev and the chardevs QEMU made with generated ids
        (``#...``, such as the gdb stub's internal monitor) are left
        out.  A gdb endpoint's ``gdb`` chardev is listed (D91 GD4).
        Errors as `qmp`.
        """
        return {c['label']: ChardevInfo(c['label'], c['filename'])
                for c in self.qmp('query-chardev')
                if c['label'] != _QMP_CHARDEV and
                not c['label'].startswith('#')}

    @property
    def gdb(self) -> Optional[ChardevInfo]:
        """
        Where the child's gdb stub listens (D91 GD4), as `ChardevInfo`
        (the bound TCP port, the Unix path, whether a debugger is
        connected), or None without a gdb endpoint: from QMP
        ``query-chardev`` while the child runs, else the snapshot of its
        ready report.
        """
        if self._gdb is None:
            return None
        if self._qmp is not None and self._proc is not None and \
                self._proc.poll() is None:
            try:
                return self.chardevs().get(self._gdb.label, self._gdb_info)
            except MachineError:
                pass
        return self._gdb_info

    @property
    def gdb_endpoint(self) -> Optional[GdbEndpoint]:
        """The resolved gdb endpoint the child was launched with or
        started with `start_gdb()`, or None.  A ``unix=True`` one and a
        TCP one carry the generated path / bound port; a ``chardev:``
        one carries only the chardev name (`gdb` has its address)."""
        return self._gdb

    def _stderr_text(self, limit: int = 4096) -> str:
        """The child's stdout/stderr written so far (for an error)."""
        if self._stderr is None:
            return self._output or ''
        try:
            size = os.fstat(self._stderr.fileno()).st_size
            start = max(0, size - limit)
            data = os.pread(self._stderr.fileno(), size - start, start)
        except (OSError, ValueError):
            return ''
        return data.decode(errors='replace')

    def start_gdb(self, endpoint: Any = None) -> GdbEndpoint:
        """
        Start the gdb stub on this running child (D91 follow-up,
        user-approved 2027-01-01; O16: HMP ``gdbserver`` over QMP
        ``human-monitor-command``) and return the `GdbEndpoint`.
        ``endpoint`` has the ``gdb=`` grammar: ``True``,
        ``'tcp:HOST:PORT'``, ``'unix:PATH'``, ``'chardev:NAME'`` or a
        `GdbEndpoint`; None is TCP ``127.0.0.1`` port 0 (never the
        launcher default, which was applied at launch).  For TCP the
        returned endpoint carries the bound port and for Unix the
        generated path; a ``chardev:`` endpoint carries only the
        chardev name and `gdb` (`ChardevInfo`) has the resolved
        address.  Afterwards `gdb` and `gdb_endpoint` report it; a
        ``unix=True`` endpoint makes a fresh 0700 directory under
        ``PYQEMU_STATE_DIR`` (else the temporary directory) and removes
        it when the child is reaped.

        The stub's device string is the endpoint's (`GdbEndpoint.device`:
        ``tcp:HOST:PORT``, ``unix:PATH,server=on,wait=off`` or
        ``chardev:NAME``).  A child launched with ``gdb=False`` is the
        intended use, e.g. under the launcher's ``--gdb`` default.

        Refused before QEMU: TypeError for another type (False
        included: it means no endpoint at launch); ValueError for
        ``wait=True`` (the VM is already running; a debugger connect
        pauses it), the ``gdb=`` grammar refusals (``stdio``, raw
        ``-gdb`` strings, a non-loopback TCP host without
        ``allow_remote``, a Unix path outside the user's 0700 directory
        or an existing non-socket), and a ``chardev:`` endpoint that is
        missing, not a socket server in ``query-chardev``, has a
        frontend attached (``frontend-open`` or a device chardev
        property found by a QOM walk, even when its frontend is
        closed), or breaks the GD5 rules unless ``allow_remote=True``.
        The chardev checks are Python-side only: a direct HMP
        ``gdbserver chardev:NAME`` bypass can still abort QEMU on an
        attached frontend (follow-up qemu:U505).
        MachineError if the child is closed or not running, was launched
        with ``gdb=`` or already has a stub, or the HMP start fails
        (e.g. a machine without a CPU, a TCP port in use): the message
        carries the QEMU error text (the HMP reply when non-empty, else
        the child's stderr tail).
        """
        self._refuse_listener('start_gdb')
        if self._proc is None or self._qmp is None:
            raise MachineError('the machine is not running')
        if self._proc.poll() is not None:
            self.close()
            raise MachineError(f'the machine child exited with '
                               f'{self._exitcode}')
        if self._gdb is not None:
            raise MachineError('gdb: the machine already has a gdb '
                               'endpoint (one stub per process; launched '
                               'with gdb= or start_gdb() called already)')
        ep = _start_gdb_endpoint(endpoint)
        if ep.wait:
            raise ValueError('start_gdb: wait=True is refused: the '
                             'machine is already running, and a debugger '
                             'connect pauses it')
        ep._check_host()  # pylint: disable=protected-access
        if ep.chardev is not None:
            self._check_start_gdb_chardev(ep)
        ep, rundir = ep._resolve()
        if rundir is not None:
            self._gdb_dir = rundir
        started = False
        try:
            reply = self.qmp(
                'human-monitor-command',
                **{'command-line': f'gdbserver {_hmp_arg(ep.device)}'})
            if not (isinstance(reply, str) and
                    reply.startswith("Waiting for gdb connection on "
                                     "device '")):
                detail = reply.strip() if isinstance(reply, str) else ''
                if not detail:
                    detail = self._stderr_text().strip()
                raise MachineError(
                    f'gdb: the child could not start the stub on '
                    f'{ep.device}: '
                    f'{detail or "the HMP gdbserver command gave no reply"}')
            started = True
            # one stub per process: record it before the confirmation,
            # so a failure below cannot let a second start replace it
            self._gdb = ep
            info = self.chardevs().get(ep.label)
            if info is None:
                raise MachineError(
                    f'gdb: the stub started on {ep.device}, but '
                    f'query-chardev has no {ep.label!r} chardev')
            self._gdb_info = info
            if ep.tcp is not None:
                if info.tcp is None:
                    raise MachineError(
                        f'gdb: the stub chardev {ep.label!r} has no TCP '
                        f'address: {info.filename!r}')
                self._gdb = GdbEndpoint(tcp=info.tcp,
                                        allow_remote=ep.allow_remote)
            elif ep.unix is not None:
                if info.unix != ep.unix:
                    raise MachineError(
                        f'gdb: the stub reports Unix socket '
                        f'{info.unix!r}, not {ep.unix!r}')
            return self._gdb
        except BaseException:
            if not started:
                # HMP refused: the stub is not running, drop the dir
                self._remove_gdb_dir()
            # started: keep _gdb and _gdb_dir; _reap() removes the dir
            # if the child dies while confirming
            raise

    def _chardev_frontend(self, label: str) -> Optional[str]:
        """
        ``path.property`` of the first object in the QOM tree whose
        string property names the chardev ``label``, or None.  A device
        attaches a frontend through a qdev chardev property (type
        ``str``: ``chardev``, ``chardevN``, ``chrA``/``chrB``,
        ``chrdev``, ``serialN``, ``parallel``); this finds it even when
        the frontend is closed (``frontend-open`` is then false).
        """
        seen = set()
        stack = ['/']
        while stack:
            path = stack.pop()
            if path in seen:
                continue
            seen.add(path)
            try:
                entries = self.qmp('qom-list', path=path)
            except CommandError:
                continue
            for entry in entries:
                name = entry.get('name', '')
                etype = entry.get('type', '')
                if etype.startswith('child<'):
                    child = f'{path.rstrip("/")}/{name}'
                    if child not in seen:
                        stack.append(child)
                elif etype in ('str', 'string') and \
                        _is_chardev_prop_name(name):
                    try:
                        value = self.qmp('qom-get', path=path,
                                         property=name)
                    except CommandError:
                        continue
                    if value == label:
                        return f'{path}.{name}'
        return None

    def _check_start_gdb_chardev(self, ep: GdbEndpoint) -> None:
        """
        GD5 and frontend checks for a ``chardev:`` endpoint of
        `start_gdb()`: a socket server in ``query-chardev``, with no
        frontend attached (``frontend-open`` covers an open frontend;
        `_chardev_frontend` covers a device's chardev property even
        while its frontend is closed), listening on loopback or in this
        user's 0700 directory unless ``allow_remote``.  ValueError
        otherwise.
        """
        entries = {c['label']: c for c in self.qmp('query-chardev')
                   if c['label'] != _QMP_CHARDEV and
                   not c['label'].startswith('#')}
        entry = entries.get(ep.chardev)
        if entry is None:
            raise ValueError(f'gdb: no such chardev {ep.chardev!r}')
        info = ChardevInfo(entry['label'], entry['filename'])
        if info.tcp is None and info.unix is None:
            raise ValueError(f'gdb: chardev:{ep.chardev} is not a socket '
                             f'chardev (query-chardev: '
                             f'{entry["filename"]!r})')
        if entry.get('frontend-open'):
            raise ValueError(f'gdb: chardev:{ep.chardev} already has a '
                             f'frontend attached and open (in use)')
        frontend = self._chardev_frontend(ep.chardev)
        if frontend is not None:
            raise ValueError(f'gdb: chardev:{ep.chardev} already has a '
                             f'frontend attached (in use by {frontend})')
        if ep.allow_remote:
            return
        hint = ('; the endpoint is unauthenticated and equivalent to the '
                'monitor, use GdbEndpoint(chardev=..., allow_remote=True) '
                'to expose it')
        if info.unix is not None:
            try:
                _check_private_dir(os.path.dirname(
                    os.path.abspath(info.unix)))
            except ValueError as exc:
                raise ValueError(f'gdb: chardev:{ep.chardev}: {exc}{hint}') \
                    from exc
        elif not _is_loopback(info.tcp[0]):
            raise ValueError(f'gdb: chardev:{ep.chardev} listens on '
                             f'{info.tcp[0]!r}, not a loopback address'
                             f'{hint}')

    def _remove_gdb_dir(self) -> None:
        gdb_dir, self._gdb_dir = self._gdb_dir, None
        if gdb_dir is not None:
            shutil.rmtree(gdb_dir, ignore_errors=True)

    def close(self) -> Optional[int]:
        """
        Quit the machine over QMP and reap the child; its exit status.
        Idempotent.  A child that does not exit within shutdown_timeout
        is killed and MachineError is raised.  MachineError from one of
        its QMP event listeners (`events`): do that from another thread.
        """
        self._refuse_listener('close')
        if self._proc is None:
            self._close_qmp()
            return self._exitcode
        client, loop = self._qmp, self._qmp_loop
        if client is not None and loop is not None:
            try:
                if self._proc.poll() is None:
                    loop.call(_qmp_execute(client, 'quit', None,
                                           self._launch_timeout))
            except Exception:  # pylint: disable=broad-except
                pass  # the child is exiting; the wait below decides
        # _reap closes the QMP link once the child is gone
        if not self._reap(self._shutdown_timeout):
            raise MachineError('the machine child did not exit; killed')
        return self._exitcode

    def kill(self) -> Optional[int]:
        """Kill the child and reap it; MachineError from one of its QMP
        event listeners (`events`)."""
        self._refuse_listener('kill')
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.kill()
            self._reap(None)
        self._close_session('child killed')
        return self._exitcode

    def _reap(self, timeout: Optional[float]) -> bool:
        self._refuse_listener('reap')
        proc = self._proc
        if proc is None:
            return True
        clean = True
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            clean = False
        self._proc = None
        self._exitcode = proc.returncode
        self._remove_gdb_dir()
        self._close_qmp()
        if self._stderr is not None:
            self._stderr.seek(0)
            self._output = self._stderr.read().decode(errors='replace')
            self._stderr.close()
            self._stderr = None
        return clean

    def __enter__(self) -> 'SpawnedMachine':
        return self

    def __exit__(self, *exc: Any) -> None:
        if exc[0] is None:
            self.close()
            return
        try:
            self.close()
        except MachineError:
            pass  # do not mask the exception that is propagating

    def __repr__(self) -> str:
        return f'<SpawnedMachine pid={self.pid} exit={self._exitcode}>'


# The phases of a child's error report: "setup" before build is called
# (the build module, the options, the extension import, qemu_init() and
# the -preconfig properties), "build" once it was called (the hook, D26
# and the rest of the construction).
_CHILD_PHASES = ('setup', 'build')


class _PortService:
    """
    The G3 link port service of a pyqemu child (U217, D44;
    interconnect-protocol.md, U217 record): the link ports of the
    machine's Python peripherals (``LINK_PORTS``), as
    ``pyqemu.link.Port`` objects for the child's `PeerLink`, and the
    service thread that sends what the peripherals queue on their
    `PeripheralHandle`.

    - A received mmio request (a port that serves: ``in``/``inout``) and
      a received irq/gpio level event run on the link's reader thread,
      which holds neither lock: the extension's hand-off
      (``_peripheral_link_dispatch``/``_peripheral_link_event``) releases
      the GIL, takes the BQL, re-checks that the device is still
      realized and bound, and dispatches to the region (the
      peripheral's ``read``/``write``, with the port's ``attrs``
      template, D72, or unspecified attributes) or calls ``link_event``
      as a callback with the virtual time read under the BQL at which the
      event is applied (U301, D46: also the time the session's lateness
      counters use; an event is applied on receipt, early or late);
      the IRQ levels a callback set are committed before the BQL is
      released.  A retired device answers ``ERR_CLOSED``
      (``ClosedError``), a failed access ``ERR_BUS_ERROR``
      (``BusError``); an event for a retired device is dropped.
    - What a peripheral queues from a callback (level events, mmio
      requests) is sent by the service thread (``link-<id>-svc``), never
      from the callback: a callback holds the BQL and must not wait for
      I/O.  A level event carries the virtual time at which the
      extension stamped it (the end of the callback that recorded it, or
      the ``set_level`` call outside callbacks).  A request's completion
      (``done``) is handed back as a callback the same way.  In
      lockstep, `flush` orders the queue before each WAITING (U250): the
      time thread, once it saw a park, waits there until every operation
      queued before it was handed off, so a level event stamped inside
      a quantum is on the wire before that quantum's WAITING (a request
      frame is not; see `flush`).  At most
      ``PORT_QUEUE_MAX`` operations are queued; past that ``post``
      refuses and the handle counts the operation dropped (a guest that
      rings faster than the link drains loses operations, never
      memory).
    - A synchronous proxy region (D71, ``LinkPort(sync=True)``) is
      served by one sync thread per device (``link-<id>-sync-<n>``):
      `start` opens the device's sync slot and starts the thread, which
      takes each access the slot posts (``_peripheral_sync_take``, with
      neither the BQL nor the GIL), runs it on the link as a blocking
      request with the port's deadline, and completes it
      (``_peripheral_sync_complete``), which wakes the accessor waiting
      without the BQL.  A failure (``LinkError``: bus error, timeout,
      link down, closed) completes it with MEMTX_ERROR.
    - `stop` (the machine's thread, BQL held) refuses new work, detaches
      the handles and closes the sync slots (their accessors and sync
      threads wake; an access in flight fails); the caller then closes
      the link and joins the threads with the BQL released
      (``_without_bql``), because a link thread may be waiting for the
      BQL in a hand-off and an accessor woken by the close retakes it.
      All of it ends before `Machine.close`.

    Lock order (D71 included): the BQL, the GIL, then a leaf lock (this
    object's ``_lock``, a sync slot's mutex, the endpoint's lock).  No
    thread waits for the link while it holds the BQL: a sync accessor
    released it, a sync or service thread never takes it, and a reader
    thread takes it only to serve and never waits for the link there.
    """

    def __init__(self, machine: Machine, peer_id: str):
        # pylint: disable=import-outside-toplevel
        import queue
        from .link import Port
        self._ext = machine._ext  # the machine's thread: no callback
        # unbounded underneath: post() bounds it at PORT_QUEUE_MAX under
        # _lock, so the stop mark always fits
        self._queue: Any = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._pending = 0
        # U250: operations accepted by post() and handed off by the
        # thread (a level sent or failed, a request taken, a drop), and
        # the condition flush() waits on; both counters under _lock
        self._posted = 0
        self._handed = 0
        self._cond = threading.Condition(self._lock)
        self._closed = False
        self.peer: Any = None
        self.clock: Callable[[], int] = lambda: 0
        # every counter is written under _lock: the reader thread's
        # ('served', 'events', 'closed') and the queue's ('overflow',
        # 'sent', 'failed', 'dropped')
        self.stats: Dict[str, int] = {'served': 0, 'events': 0,
                                      'closed': 0, 'overflow': 0,
                                      'sent': 0, 'failed': 0, 'dropped': 0,
                                      'sync_served': 0, 'sync_failed': 0}
        # D71: (Device, region -> (port name, deadline_ms)) of each
        # device with synchronous proxy regions; start() gives each a
        # sync thread and an own reference on the device (a handle that
        # the thread uses, dropped by release() after the join)
        self._sync: List[Any] = []
        self._sync_threads: List[threading.Thread] = []
        self._sync_refs: List[Any] = []
        self._peer_id = peer_id
        # id(handle) -> (Device, peripheral, handle)
        self._owners: Dict[int, Any] = {}
        self.ports: List[Any] = []
        for name, dev, periph, handle, ports in machine._linked:
            if dev.closed or periph.handle is not handle:
                continue        # destroyed, or bound again since
            self._owners[id(handle)] = (dev, periph, handle)
            proxied = {region: (f'{name}.{port.name}', port.deadline_ms)
                       for port, region in ports if port.sync}
            if proxied:
                self._sync.append((dev, proxied))
            for port, region in ports:
                kw: Dict[str, Any] = {}
                if port.serves and port.kind == 'mmio':
                    # the port's Attrs template (D72; None: unspecified)
                    kw['read'] = self._reader(dev, region, port.attrs)
                    kw['write'] = self._writer(dev, region, port.attrs)
                elif port.serves:
                    kw['event'] = self._eventer(dev, periph, port.name)
                self.ports.append(Port(f'{name}.{port.name}', port.kind,
                                       port.direction, port.width, **kw))
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f'link-{peer_id}-svc')
        self._started = False

    # -- the reader thread -------------------------------------------------

    def _check_open(self) -> None:
        # pylint: disable=import-outside-toplevel
        from .link import ClosedError
        if self._closed:
            raise ClosedError('the machine is stopping')

    def _mmio(self, dev: Device, region: int, addr: int, size: int,
              is_write: bool, value: int, attrs: Optional[Attrs]) -> int:
        # pylint: disable=import-outside-toplevel
        from .link import BusError, ClosedError
        self._check_open()
        if dev.closed:
            raise ClosedError('the peripheral was destroyed')
        status, result, data = self._ext._peripheral_link_dispatch(
            dev.handle, region, addr, size, is_write, value, attrs)
        if status != 'ok':
            self._bump('closed')
            raise ClosedError('the peripheral was retired')
        self._bump('served')
        if result:
            raise BusError(f'MemTxResult {result:#x} at {addr:#x}/{size}')
        return data

    def _reader(self, dev: Device, region: int,
                attrs: Optional[Attrs]) -> Callable[..., int]:
        return lambda addr, size: self._mmio(dev, region, addr, size,
                                             False, 0, attrs)

    def _writer(self, dev: Device, region: int,
                attrs: Optional[Attrs]) -> Callable[..., None]:
        def write(addr: int, size: int, value: int) -> None:
            self._mmio(dev, region, addr, size, True, value, attrs)
        return write

    def _call(self, dev: Device, fn: Callable[..., None],
              args: tuple) -> bool:
        """Run fn(*args) as a callback of dev's peripheral; False if
        it could not (the service stopped, the device retired)."""
        binding = None if dev.closed else dev._binding
        if self._closed or binding is None:
            self._bump('closed')
            return False
        status = self._ext._peripheral_link_call(dev.handle, binding, fn,
                                                 args)
        if status == 'closed':
            self._bump('closed')
            return False
        return True

    def _eventer(self, dev: Device, periph: Peripheral,
                 port: str) -> Callable[..., Optional[int]]:
        def event(line: int, level: bool, vtime_ns: int) -> Optional[int]:
            # U301 (D46): the extension reads the virtual time at which
            # the event is applied under the BQL and passes it to
            # link_event; the PeerLink times the event's lateness
            # against it.  Only an event link_event handled ("ok") has
            # an application time: a retired device ("closed") or a
            # link_event that raised ("raised", e.g. a four-argument
            # override) returns None, and the event is timed at receipt
            self._bump('events')
            binding = None if dev.closed else dev._binding
            if self._closed or binding is None:
                self._bump('closed')
                return None
            status, applied = self._ext._peripheral_link_event(
                dev.handle, binding, periph.link_event,
                (port, line, bool(level), vtime_ns))
            if status == 'closed':
                self._bump('closed')
            return applied if status == 'ok' else None
        return event

    # -- the sync threads (D71) ---------------------------------------------

    def _sync_abandon(self, handle: Any, what: str,
                      exc: BaseException) -> None:
        """The sync thread cannot go on: close its slot, so that no
        accessor posts to a slot without a server (there is no C-side
        timeout), and report."""
        print(f'pyqemu: link sync proxy: {what} failed: '
              f'{type(exc).__name__}: {exc}; closing the slot',
              file=sys.stderr, flush=True)
        try:
            self._ext._peripheral_sync_close(handle)
        except Exception:  # pylint: disable=broad-except
            pass                # QEMU cleaned up: nothing waits any more

    def _sync_run(self, handle: Any, epoch: int,
                  regions: Dict[int, Any]) -> None:
        """
        One device's sync thread (server epoch ``epoch``): take each
        posted access, run it on the link with the GIL (a blocking
        request: the GIL is released while the endpoint waits for the
        answer) and complete it.  Ends when the slot is closed or
        reopened; if a take or a completion fails, it closes the slot
        first.  Never holds the BQL.
        """
        # pylint: disable=import-outside-toplevel
        from .link import ClosedError, LinkError
        ext = self._ext
        while True:
            try:
                req = ext._peripheral_sync_take(handle, epoch)
            except Exception as exc:  # pylint: disable=broad-except
                self._sync_abandon(handle, 'take', exc)
                return
            if req is None:
                return
            seq, region, addr, size, is_write, data = req
            qname, deadline = regions.get(region, (None, None))
            result, value = MEMTX_ERROR, 0
            try:
                if qname is None or self._closed or self.peer is None:
                    raise ClosedError('the machine is stopping')
                if is_write:
                    self.peer.mmio_write(qname, addr, size, data,
                                         deadline_ms=deadline)
                else:
                    value = self.peer.mmio_read(qname, addr, size,
                                                deadline_ms=deadline)
                result = MEMTX_OK
                self._bump('sync_served')
            except LinkError:
                self._bump('sync_failed')
            except Exception as exc:  # pylint: disable=broad-except
                self._bump('sync_failed')
                print(f'pyqemu: link sync proxy: {qname}: '
                      f'{type(exc).__name__}: {exc}', file=sys.stderr,
                      flush=True)
            try:
                ext._peripheral_sync_complete(handle, seq, result,
                                              int(value) & _UINT64_MASK)
            except Exception as exc:  # pylint: disable=broad-except
                # the accessor is woken by the close (MEMTX_ERROR)
                self._sync_abandon(handle, 'complete', exc)
                return

    def _sync_close(self) -> None:
        """Close every sync slot (idempotent; any thread): the
        accessors and the sync threads wake."""
        for ref in self._sync_refs:
            try:
                self._ext._peripheral_sync_close(ref)
            except RuntimeError:
                pass            # QEMU cleaned up: nothing waits any more

    # -- the service thread ------------------------------------------------

    def in_callback(self) -> bool:
        """Whether a peripheral callback runs on this thread (the
        extension's thread-local mark; no QEMU call)."""
        return bool(self._ext._in_peripheral_callback())

    def post(self, handle: PeripheralHandle, item: tuple) -> bool:
        """
        Queue item of handle (any thread; never blocks): False, and
        nothing queued, once the service stopped or with PORT_QUEUE_MAX
        operations queued already (the caller counts it dropped).  The
        item is queued under _lock, as stop() queues its stop mark, so
        every accepted item comes before the mark and the thread gives
        it exactly one terminal count.
        """
        with self._lock:
            if self._closed or self._pending >= PORT_QUEUE_MAX:
                self.stats['overflow' if not self._closed
                           else 'closed'] += 1
                return False
            self._pending += 1
            self._posted += 1
            # SimpleQueue.put() never blocks
            self._queue.put((handle, item))
        return True

    def _hand_off(self) -> None:
        with self._cond:
            self._handed += 1
            self._cond.notify_all()

    def flush(self) -> None:
        """
        Wait until every operation accepted so far was handed off (U250):
        a level event sent (or its send failed), a request taken (it is
        handed off before its frame is written: request frames and
        completions are not ordered by this), a drop counted, or an
        operation whose serving raised.  Returns once that is so, the
        service stopped, its thread ended, or the session is DOWN.
        Operations accepted before start() are waited for too (the
        thread is about to start; a failed start stops the service).
        The lockstep time thread calls it (``PeerLink(before_waiting=)``)
        after it saw a park and before it sends the park's WAITING;
        never call it from a callback or the reader thread.  It does not
        take the BQL.
        """
        with self._cond:
            target = self._posted
            while self._handed < target and not self._closed:
                if self._started and not self._thread.is_alive():
                    return
                if self.peer is not None and self.peer.is_down:
                    return
                self._cond.wait(0.1)

    def _bump(self, key: str) -> None:
        with self._lock:
            self.stats[key] += 1

    def _count(self, handle: PeripheralHandle, key: str) -> None:
        handle._count(key)  # pylint: disable=protected-access
        with self._lock:
            self.stats[key] = self.stats.get(key, 0) + 1

    def _run(self) -> None:
        while True:
            handle, item = self._queue.get()
            if handle is None:
                return
            with self._lock:
                self._pending -= 1
            handed = [False]

            def hand_off() -> None:
                if not handed[0]:
                    handed[0] = True
                    self._hand_off()
            try:
                self._serve(handle, item, hand_off)
            finally:
                # every taken operation is handed off exactly once, also
                # when serving it raised (flush() must not wait for it)
                hand_off()

    def _serve(self, handle: PeripheralHandle, item: tuple,
               hand_off: Callable[[], None]) -> None:
        """One queued operation, on the service thread; hand_off() is
        called before a request is sent (see flush), else by _run once
        this returns."""
        # pylint: disable=import-outside-toplevel
        from .link import LinkError
        owner = self._owners.get(id(handle))
        if self._closed or owner is None or owner[2] is not handle:
            self._count(handle, 'dropped')
            return
        dev = owner[0]
        op, qname = '?', f'{handle.name}.?'
        # exactly one terminal count per operation, written once
        counted = False
        try:
            op, port, *rest = item
            qname = f'{handle.name}.{port}'
            if op == 'level':
                line, level, vtime = rest
                self.peer.set_level(qname, line, level, vtime_ns=vtime)
                counted = True
                self._count(handle, 'sent')
                return
            addr, size, value, done = rest
            # a request is handed off before it is sent: its response
            # comes through the reader thread, which flush() must not
            # wait for; its frame may follow a WAITING
            hand_off()
            result: Any = None
            error: Any = None
            try:
                if op == 'read':
                    result = self.peer.mmio_read(qname, addr, size)
                else:
                    self.peer.mmio_write(qname, addr, size, value)
                counted = True
                self._count(handle, 'sent')
            except LinkError as exc:
                error = exc
                counted = True
                self._count(handle, 'failed')
            if done is not None:
                self._call(dev, done, (result, error))
        except Exception as exc:  # pylint: disable=broad-except
            if not counted:
                self._count(handle, 'failed')
            if not isinstance(exc, LinkError) or counted:
                print(f'pyqemu: link port service: {op} on {qname} '
                      f'failed: {type(exc).__name__}: {exc}',
                      file=sys.stderr, flush=True)

    def start(self, peer: Any) -> None:
        """
        After the handshake: attach the handles, then start the thread
        (what a callback queues in between waits for it).  If the thread
        cannot start, the handles are detached again and the error is
        raised.
        """
        self.peer = peer
        self.clock = peer.clock
        if not self._owners:
            return
        for _, _, handle in self._owners.values():
            handle._service = self  # pylint: disable=protected-access
        try:
            self._thread.start()
        except BaseException:
            self.stop()
            raise
        with self._lock:
            self._started = True
            if self._closed:
                # stop() ran before the thread was marked started
                self._queue.put((None, None))
        try:
            # D71: one sync thread per device with proxy regions; the
            # slot is opened first (BQL held), closed by stop().  The
            # service thread is marked started already, so a failure
            # here stops it with its stop mark and the caller can join.
            for n, (dev, regions) in enumerate(self._sync):
                if dev.closed:
                    continue
                ref = self._ext.object_ref(dev.handle)
                self._sync_refs.append(ref)
                epoch = self._ext._peripheral_sync_open(ref)
                t = threading.Thread(
                    target=self._sync_run, args=(ref, epoch, regions),
                    daemon=True, name=f'link-{self._peer_id}-sync-{n}')
                t.start()
                self._sync_threads.append(t)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """
        Refuse new work and detach the handles (idempotent): what is
        queued already is counted dropped by the thread, which ends at
        the stop mark queued after it.
        """
        with self._cond:
            was_closed, self._closed = self._closed, True
            # under _lock: after every item post() accepted
            if self._started and not was_closed:
                self._queue.put((None, None))
            self._cond.notify_all()
        for _, _, handle in self._owners.values():
            if handle._service is self:  # pylint: disable=W0212
                handle._service = None  # pylint: disable=W0212
        self._sync_close()

    def join(self, timeout: Optional[float] = None) -> None:
        if self._started:
            self._thread.join(timeout)
        for t in self._sync_threads:
            t.join(timeout)

    def release(self) -> None:
        """After join: drop the references to the devices and the
        peripherals (the ports' handlers keep theirs until the session
        object goes)."""
        if not self.alive:
            self._owners = {}
            self._sync = []
            self._sync_threads = []
            refs, self._sync_refs = self._sync_refs, []
            for ref in refs:
                try:
                    self._ext.object_unref(ref)
                except (RuntimeError, ValueError):
                    pass        # cleaned up already: leaked, never dropped

    @property
    def alive(self) -> bool:
        return self._thread.is_alive() or any(
            t.is_alive() for t in self._sync_threads)


class _ChildLink:
    """
    The link session of a pyqemu child (U47; virtual-clock-hook.md
    section 6): a ``pyqemu.link.PeerLink`` of kind ``qemu`` on
    ``transport``, in lockstep with the machine's virtual-clock hook,
    attached here, before the VM starts.  The machine's thread creates
    it after the construction, calls `start` before `Machine.run` and
    `finish` after it.

    Lockstep link DOWN (the coordinator failed or ended the run, or this
    side's hook failed) stops the machine: the DOWN hook sends this
    process SIGTERM, which QEMU turns into a shutdown request, unless
    the run already returned.  Without lockstep a DOWN only detaches
    (advisory).  Without lockstep the session's ``clock`` is the
    machine's virtual clock (U46): frames and the advisory CLOCK
    heartbeats carry it.  ``ports`` are extra link ports whose handlers
    run on the link thread and must not call QEMU; the link ports of the
    machine's Python peripherals (``LINK_PORTS``, U217) are added by the
    `_PortService`, which serves them under the BQL.
    """

    def __init__(self, machine: Machine, transport: Any, peer_id: str,
                 lockstep: bool, ports: Sequence[Any] = (),
                 heartbeat_ms: Optional[int] = None,
                 heartbeat_misses: Optional[int] = None):
        # pylint: disable=import-outside-toplevel,too-many-arguments
        from .link import PeerLink
        self.machine = machine
        self._lock = threading.Lock()
        self._armed = False
        self._finished = False
        self.stop_reason: Optional[str] = None
        self.vclock = machine._attach_vclock() if lockstep else None
        try:
            self.service = _PortService(machine, peer_id)
        except BaseException:
            transport.close()
            machine._release_vclock()
            self.vclock = None
            raise
        ports = list(ports) + self.service.ports
        extra: Dict[str, Any] = {}
        if self.vclock is not None:
            # U250: what the peripherals queued before a park is sent
            # before that park's WAITING
            extra['before_waiting'] = self.service.flush
        if self.vclock is None:
            # advisory (U46): frames and CLOCK heartbeats carry this
            # machine's virtual time, read on the link threads
            extra['clock'] = self._virtual_clock(machine)
        if heartbeat_ms is not None:
            extra['heartbeat_ms'] = heartbeat_ms
        if heartbeat_misses is not None:
            extra['heartbeat_misses'] = heartbeat_misses
        try:
            self.peer = PeerLink(transport, peer_id, ports, kind='qemu',
                                 vclock=self.vclock, on_down=self._on_down,
                                 **extra)
        except BaseException:
            transport.close()
            machine._release_vclock()
            self.vclock = None
            raise

    @staticmethod
    def _virtual_clock(machine: Machine) -> Callable[[], int]:
        """QEMU_CLOCK_VIRTUAL of ``machine``'s process, from any thread
        without the BQL (the extension's _virtual_clock_now); 0 once
        QEMU was cleaned up (finish() comes before that)."""
        # pylint: disable-next=protected-access
        now = machine._ext._virtual_clock_now

        def clock() -> int:
            try:
                return int(now())
            except RuntimeError:
                return 0
        return clock

    def start(self, timeout: float) -> None:
        """
        The handshake; raises as ``PeerLink.start``, and ``LinkDown``
        when the session went DOWN between the handshake and the arming
        of the stop (a BYE right after WELCOME, a CLAIM the hook could
        not answer): a lockstep child must never report ready on a lost
        link, as its run would park at the claim horizon for good.
        """
        # pylint: disable=import-outside-toplevel
        from .link import LinkDown
        try:
            self.peer.start(timeout)
        except BaseException:
            self.finish()
            raise
        with self._lock:
            # DOWN sets is_down before it runs the DOWN hooks, and the
            # hook takes this lock: either the DOWN is visible here, or
            # its hook runs after the arming and stops the machine
            lost = self.vclock is not None and self.peer.is_down
            self._armed = not self._finished and not lost
        if lost:
            reason = self.peer.down_reason
            self.stop_reason = reason
            self.finish()
            raise LinkDown(f'lockstep: link DOWN before the run: {reason}')
        try:
            self.service.start(self.peer)
        except BaseException:
            # nothing stays attached: handles, session, hook
            self.finish()
            raise

    def _on_down(self, reason: str) -> None:
        if self.vclock is None:
            return      # advisory: the run continues
        with self._lock:
            if not self._armed or self._finished:
                return
            self._armed = False
            self.stop_reason = reason
            print(f'pyqemu: lockstep link DOWN, stopping the machine: '
                  f'{reason}', file=sys.stderr, flush=True)
            # QEMU's handler requests the shutdown (os_setup_signal_
            # handling).  The run may have returned already (finish()
            # disarms only once it is called), but finish() comes before
            # Machine.close() and its qemu_cleanup(), and it takes this
            # lock first: the request reaches a live QEMU and is moot
            os.kill(os.getpid(), signal.SIGTERM)

    def finish(self) -> None:
        """
        After the run, on the machine's thread (BQL): detach the hook,
        which wakes and ends the time thread, stop the port service, end
        the session (BYE) and join its threads and the service's, then
        release the hook.  Idempotent.  The session ends and the threads
        are joined with the BQL released (U217): a reader or service
        thread may be waiting for it in a port hand-off, and re-checks
        the device under it.  Exception-safe: if a step raises (the
        BQL cannot be released, say), the session is still closed (with
        the BQL held: a thread blocked in a hand-off is then given up
        after the close's join timeout), the hook released, and the
        error raised after.
        """
        # pylint: disable=import-outside-toplevel
        from .link import LinkDown
        with self._lock:
            if self._finished:
                return
            self._finished = True

        def end() -> None:
            if not self.peer.is_down:
                try:
                    self.peer.bye('machine stopped')
                except LinkDown:
                    pass
            self.peer.close('machine stopped')
            self.service.join(5)
        try:
            if self.vclock is not None:
                self.vclock.detach()
            self.service.stop()
            # pylint: disable-next=protected-access
            self.machine._ext._without_bql(end)
        finally:
            try:
                self.service.stop()
                if not self.peer.is_down or self.service.alive:
                    self.peer.close('machine stopped')
                if self.service.alive:
                    print('pyqemu: link port service thread did not stop',
                          file=sys.stderr, flush=True)
                self.service.release()
            finally:
                if self.vclock is not None:
                    self.vclock = None
                    self.machine._release_vclock()


def _child_main(argv: List[str]) -> int:
    """
    The spawned child: import build, construct the machine with a QMP
    monitor on the inherited socket, connect the link if configured,
    report, run until quit, close.
    """
    # pylint: disable=too-many-locals
    config = json.loads(argv[0])
    qmp_fd, report_fd = int(argv[1]), int(argv[2])
    link_cfg = config.get('link')
    # D70: the windows over the inherited memfd copies, which this child
    # owns and closes once its construction ended (the RAM regions map
    # duplicates of their own)
    shared: Dict[str, SharedWindow] = {}
    called = []
    child_link: Optional[_ChildLink] = None

    def build(m: Machine) -> None:
        called.append(True)
        func(m, **build_args)

    def fail(exc: BaseException, phase: str) -> int:
        cause = exc.__cause__
        report.write(json.dumps({
            'status': 'error',
            'phase': phase,
            'type': type(exc).__name__,
            'message': str(exc),
            'cause': None if cause is None else type(cause).__name__,
        }) + '\n')
        return 1

    with os.fdopen(report_fd, 'w') as report:
        try:
            for entry in config.get('shared_memory', ()):
                # pylint: disable-next=protected-access
                window = SharedWindow._inherited(entry)
                shared[window.name] = window
            modname, funcname = config['build'].split(':')
            func = getattr(importlib.import_module(modname), funcname)
            build_args = config['build_args']
            args = ['-chardev', f'socket,id={_QMP_CHARDEV},fd={qmp_fd}',
                    '-mon', f'chardev={_QMP_CHARDEV},mode=control']
            if EXIT_WITH_PARENT:
                args += ['-run-with', 'exit-with-parent=on']
            # pylint: disable=protected-access
            opts = dict(config['opts'],
                        rtc=RTCPolicy._from_config(config['rtc']))
            # D91: the coordinator's resolved endpoint, or explicitly
            # none (not the launcher default again)
            gdb_cfg = config.get('gdb')
            opts['gdb'] = (False if gdb_cfg is None else
                           GdbEndpoint._from_config(gdb_cfg))
            machine = Machine._local(  # pylint: disable=protected-access
                config['target'], build, opts, args, shared,
                start_gdb=False)
        except BaseException as exc:  # pylint: disable=broad-except
            return fail(exc, 'build' if called else 'setup')
        finally:
            for window in shared.values():
                window._close_inherited()  # pylint: disable=W0212
            # an entry that failed to parse leaves its fd to the exit
        # D91: the gdb stub is launch configuration, like the link: a
        # failure (a TCP port in use) is "setup", a LaunchError
        try:
            machine._start_gdb()  # pylint: disable=protected-access
        except BaseException as exc:  # pylint: disable=broad-except
            machine.close()
            return fail(exc, 'setup')
        if link_cfg is not None:
            # the link is launch configuration: a failure is "setup"
            try:
                # pylint: disable=import-outside-toplevel
                from .link import SocketTransport, load_schema
                load_schema(link_cfg['gendir'])
                sock = socket.socket(fileno=link_cfg['fd'])
                child_link = _ChildLink(
                    machine, SocketTransport(sock, private=True),
                    link_cfg['peer_id'], link_cfg['lockstep'],
                    heartbeat_ms=link_cfg['heartbeat_ms'],
                    heartbeat_misses=link_cfg['heartbeat_misses'])
                child_link.start(link_cfg['timeout'])
            except BaseException as exc:  # pylint: disable=broad-except
                machine.close()
                return fail(exc, 'setup')
        shift = None
        if child_link is not None and child_link.vclock is not None:
            shift = child_link.vclock.snapshot()['shift']
        gdb_info = machine.gdb
        report.write(json.dumps({
            'status': 'ready', 'rtc': machine.rtc.argument,
            'icount_shift': shift,
            'gdb': None if gdb_info is None else {
                'label': gdb_info.name, 'filename': gdb_info.filename},
        }) + '\n')
    try:
        status = machine.run()
    finally:
        try:
            if child_link is not None:
                child_link.finish()
        finally:
            machine.close()
    return status
