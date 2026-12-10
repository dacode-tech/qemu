# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.board: machines built in Python (U17).

The public high level over the low-level extension ``qemu._qemu_<target>``
(D8, D11; .agents/knowledge/patterns/high-level-api.md): `Machine`, `CPU`
and `Memory`/`Region`.  A machine is a ``pyqemu-board`` (D20, M1) whose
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
``pyqemu.LaunchError``.

Machine properties are read freely; only the `WRITABLE_PROPS`
allowlist is written, through ``props=`` before the hook (D27).
"""

import importlib
import importlib.util
import json
import os
import re
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from typing import Any, Callable, Dict, List, Optional, Sequence

from .process import (
    EXIT_WITH_PARENT,
    CommandError,
    ExtensionLoadedError,
    LaunchError,
    MachineError,
    MachineExited,
    loaded_extensions,
)

__all__ = ('CPU', 'ConstructionError', 'Machine', 'Memory', 'Region',
           'SpawnedMachine')

_TARGET = re.compile(r'[a-z0-9_]+$')
_NAME = re.compile(r'[A-Za-z0-9_.-]+$')
_BUILD_REF = re.compile(r'[A-Za-z_][\w.]*:[A-Za-z_]\w*$')
_LOCAL_OPTS = ('datadir', 'ram_size', 'props')
_SPAWN_OPTS = _LOCAL_OPTS + ('build_args', 'pythonpath', 'launch_timeout',
                             'shutdown_timeout')
# object_property_add_str() says "string", the qdev string property "str"
_STR_TYPES = ('str', 'string')
_INT_TYPES = ('int', 'int8', 'int16', 'int32', 'int64')
_UINT_TYPES = ('uint8', 'uint16', 'uint32', 'uint64', 'size')
# RAM granularity: -m rounds up to 8 KiB (hw/core/machine.c); RAM
# regions are mapped at host-page granularity
_RAM_SIZE_ALIGN = 8192
_REGION_ALIGN = 4096
_UINT64 = (1 << 64) - 1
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
    return {'datadir': datadir, 'args': args, 'props': props}


def _set_prop(ext: Any, handle: Any, name: str, value: Any) -> None:
    """
    Set a QOM property by its type; UnknownPropertyError (a KeyError) if
    there is none.
    """
    ptype = ext.object_property_get_type(handle, name)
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


def _get_prop(ext: Any, handle: Any, name: str) -> Any:
    ptype = ext.object_property_get_type(handle, name)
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

    def __repr__(self) -> str:
        if self.closed:
            return '<CPU closed>'
        return f'<CPU {self.index} {self.type}>'


class Region(_Wrapper):
    """
    A MemoryRegion, named by its canonical QOM path.  The wrapper holds a
    reference on the region's owner (memory_region_ref()), which keeps
    the region alive; a region without owner (the system memory) is
    never freed and holds none.  RAM is never unmapped or freed.
    """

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
    def addr(self) -> Optional[int]:
        """The address in its container, None if it is not mapped."""
        info = self._info()
        return None if info['container'] is None else info['addr']

    def __repr__(self) -> str:
        if self.closed:
            return '<Region closed>'
        info = self._info()
        return (f'<Region {info["name"]} size={info["size"]:#x} '
                f'addr={info["addr"]:#x}>')


class Memory(Region):
    """
    The system memory (get_system_memory()) and its address space
    (address_space_memory), with unspecified transaction attributes.
    """

    def read(self, addr: int, size: int) -> bytes:
        """Read size bytes at addr; MemoryAccessError if it fails."""
        ext = self._machine._ext
        self.path  # pylint: disable=pointless-statement
        if isinstance(size, bool) or not isinstance(size, int):
            raise TypeError('size must be an int')
        if size < 0:
            raise ValueError('size must not be negative')
        _check_range(addr, max(size, 1))
        result, data = ext.address_space_read(addr, size)
        if result:
            raise ext.MemoryAccessError(f'memory read of {size} bytes at '
                                        f'{addr:#x} failed: MemTxResult '
                                        f'{result:#x}', addr, size, result)
        return data

    def write(self, addr: int, data: bytes) -> None:
        """Write data at addr; MemoryAccessError if it fails."""
        ext = self._machine._ext
        self.path  # pylint: disable=pointless-statement
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError('data must be bytes-like')
        data = bytes(data)
        _check_range(addr, max(len(data), 1))
        result = ext.address_space_write(addr, data)
        if result:
            raise ext.MemoryAccessError(f'memory write of {len(data)} bytes '
                                        f'at {addr:#x} failed: MemTxResult '
                                        f'{result:#x}', addr, len(data),
                                        result)


def _check_range(base: Any, size: Any) -> None:
    for what, value in (('address', base), ('size', size)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f'{what} must be an int')
    if base < 0 or size <= 0 or base + size - 1 > _UINT64:
        raise ValueError(f'range {base:#x}+{size:#x} is empty, negative '
                         f'or wraps')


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
        self._ext: Any = None
        self._construction: Any = None
        self._handle: Any = None
        self._wrappers: List['weakref.ref[_Wrapper]'] = []
        self._phase = 'new'
        self._ncpus = 0
        self._ran = False
        self._thread = threading.get_ident()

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

        If build raises, or a component fails to be instantiated inside
        it (D26, even if build catches the error), the extension's
        ConstructionError (a QEMUError) is raised from the cause after
        the partial machine is closed; it never runs.  Any
        failure after qemu_init() closes the machine (qemu_cleanup()):
        the process cannot host another one.
        """
        return cls._local(target, build, opts, ())

    @classmethod
    def _local(cls, target: str, build: Callable[['Machine'], None],
               opts: Dict[str, Any], extra_args: Sequence[str]) -> 'Machine':
        # P1, before the extension is imported
        module = _module_name(target)
        if not callable(build):
            raise TypeError('build must be callable')
        _check_opts(opts, _LOCAL_OPTS)
        checked = _validate_local(module, opts)
        # P0: the lazy extension import
        m = cls(_LOCAL_TOKEN)
        m._ext = importlib.import_module(module)
        m._construction = m._ext._Construction(
            m._hook, checked['datadir'],
            args=checked['args'] + list(extra_args),
            preconfig=lambda c: m._preconfig(c, checked['props']))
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
        return m

    def _preconfig(self, construction: Any, props: Dict[str, Any]) -> None:
        # P3, after qemu_init(), before the hook: -preconfig phase
        self._handle = construction.machine
        self._phase = 'preconfig'
        for name, value in props.items():
            self.props[name] = value
        self._phase = 'initializing'

    def _hook(self, construction: Any) -> None:
        # P4, inside the hook: build(m)
        self._phase = 'hook'
        try:
            self._build(self)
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

    def _register(self, wrapper: _Wrapper) -> None:
        self._wrappers = [w for w in self._wrappers if w() is not None]
        self._wrappers.append(weakref.ref(wrapper))

    # Inside the hook

    def add_cpu(self, typename: str, **props: Any) -> CPU:
        """
        Create, configure and realize a CPU of the QOM type typename,
        parented as /machine/cpu[n] and registered with the system
        reset.  KeyError for an unknown type, UnknownPropertyError (a
        KeyError) for an unknown property, TypeError for a type that is
        not a CPU.

        A failed realize is a construction failure (D26): RealizeError
        is raised here, and the construction is poisoned whatever build
        does next, so Machine.local raises ConstructionError and the
        machine never runs.  The CPU is unparented, so machine-ready
        does not find an unrealized device, but not freed: realize has
        put it on QEMU's global CPU list, which holds no reference, so
        its reference is leaked for the life of the process.
        """
        self._check_hook('add_cpu()')
        ext = self._ext
        cls = ext.object_class_by_name(typename)
        if cls is None:
            raise KeyError(f'no QOM type {typename!r}')
        if ext.object_class_dynamic_cast(cls, 'cpu') is None:
            raise TypeError(f'{typename!r} is not a CPU type')
        handle = ext.object_new(typename)
        try:
            for name, value in props.items():
                _set_prop(ext, handle, name, value)
            self._construction._add_child(f'cpu[{self._ncpus}]', handle)
            try:
                ext.qdev_realize(handle)
            except BaseException as exc:
                # D26: poison first, so that nothing below can skip it
                self._construction._poison(exc)
                ext.object_unparent(handle)
                ext._object_leak(handle)
                raise
            ext.qemu_register_resettable(handle)
        except BaseException:
            if not handle.released:
                ext.object_unref(handle)
            raise
        self._ncpus += 1
        return CPU(self, handle)

    def add_ram(self, name: str, base: int, size: int) -> Region:
        """
        Allocate size bytes of RAM, owned by the machine, and map it at
        base in the system memory.  ValueError for a bad name, a
        misaligned or wrapping range, or an overlap with a mapped
        region; QEMUError if the allocation fails.
        """
        self._check_hook('add_ram()')
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f'invalid RAM name {name!r}')
        _check_range(base, size)
        if base % _REGION_ALIGN or size % _REGION_ALIGN:
            raise ValueError(f'RAM {name}: base and size must be multiples '
                             f'of {_REGION_ALIGN:#x}')
        other = self._ext.memory_region_overlap(base, size)
        if other is not None:
            raise ValueError(f'RAM {name} at {base:#x}+{size:#x} overlaps '
                             f'the region {other or "(unnamed)"}')
        path = self._ext._board_add_ram(self.handle, name, base, size)
        return Region(self, path)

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
        guest's, a signal's); return its exit status with the VM stopped
        (run state "shutdown").  Once per machine (Q7: interactive
        control is a spawned machine's QMP).
        """
        self._check_ready('run()')
        self._check_thread('run()')
        if self._ran:
            raise RuntimeError('run() runs once per machine')
        self._ran = True
        return self._ext._run_main_loop()

    # P8

    def close(self) -> None:
        """
        Release every wrapper of this machine (newest first) and the
        machine's reference, then qemu_cleanup() once.  Idempotent; the
        process cannot host another machine afterwards, and a low-level
        handle still held raises RuntimeError on use (its reference is
        leaked, never dropped).
        """
        if self._phase == 'closed':
            return
        self._check_thread('close()')
        if self._phase in ('initializing', 'preconfig', 'hook'):
            raise RuntimeError('close() inside the construction')
        self._teardown()

    def _check_thread(self, what: str) -> None:
        if threading.get_ident() != self._thread:
            raise RuntimeError(f'{what} runs on the thread that built the '
                               f'machine (it holds the BQL)')

    def _teardown(self) -> None:
        for ref in reversed(self._wrappers):
            wrapper = ref()
            if wrapper is not None:
                wrapper.close()
        self._wrappers = []
        handle, self._handle = self._handle, None
        if handle is not None and not handle.released:
            self._ext.object_unref(handle)
        self._phase = 'closed'
        if self._construction is not None:
            self._construction.close()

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
        Options: those of `local`, all JSON values, plus

        - build_args: a JSON object of keyword arguments for build
        - pythonpath: directories prepended to the child's PYTHONPATH
        - launch_timeout: seconds to wait for the construction (30)
        - shutdown_timeout: seconds to wait for the exit on close (30)

        A failed construction (build raised, or a component failed
        inside it, D26) raises `ConstructionError` once the child has
        exited; a child that fails before build is called (the extension
        or the build module cannot be imported, no datadir, an option
        QEMU refuses) raises ``pyqemu.LaunchError``.
        """
        return SpawnedMachine(target, build, opts)


_LOCAL_TOKEN = object()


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
    with its parent where QEMU supports it.
    """

    # pylint: disable=too-many-instance-attributes

    def __init__(self, target: str, build: str, opts: Dict[str, Any]):
        module = _module_name(target)
        if not isinstance(build, str) or not _BUILD_REF.match(build):
            raise ValueError(f'build must be "module:function", not '
                             f'{build!r}')
        _check_opts(opts, _SPAWN_OPTS)
        local = {k: opts[k] for k in _LOCAL_OPTS if k in opts}
        # The default datadir is found next to the extension, which only
        # the child imports (through its PYTHONPATH and pythonpath=)
        _validate_local(module, local, resolve_datadir=False)
        build_args = opts.get('build_args') or {}
        if not isinstance(build_args, dict):
            raise TypeError('build_args must be a dict')
        pythonpath = [os.path.abspath(p) for p in opts.get('pythonpath', ())]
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
        self._qmp: Any = None
        self._proc: Optional[subprocess.Popen] = None  # type: ignore
        self._stderr: Any = None
        self._output: Optional[str] = None
        self._exitcode: Optional[int] = None
        config = {'target': target, 'build': build, 'build_args': build_args,
                  'opts': local}
        # JSON check now, not in the child
        config_json = json.dumps(config)
        self._start(config_json, pythonpath)

    def _start(self, config_json: str, pythonpath: List[str]) -> None:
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
        try:
            self._proc = subprocess.Popen(
                [sys.executable, '-c',
                 'import sys, pyqemu.board as b; '
                 'sys.exit(b._child_main(sys.argv[1:]))',
                 config_json, str(child_sock.fileno()), str(report_w)],
                env=env, stdin=subprocess.DEVNULL,
                stdout=self._stderr, stderr=self._stderr,
                pass_fds=(child_sock.fileno(), report_w))
        except BaseException:
            parent_sock.close()
            self._stderr.close()
            os.close(report_r)
            raise
        finally:
            child_sock.close()
            os.close(report_w)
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
        self._connect(parent_sock)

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
        # pylint: disable=import-outside-toplevel
        from qemu.qmp.legacy import QEMUMonitorProtocol
        qmp = QEMUMonitorProtocol(sock)
        proc = self._proc
        assert proc is not None
        # connect() has no timeout of its own
        watchdog = threading.Timer(self._launch_timeout, proc.kill)
        watchdog.daemon = True
        watchdog.start()
        try:
            qmp.connect()
            qmp.settimeout(self._launch_timeout)
        except BaseException as exc:
            _close_qmp(qmp)
            self.kill()
            raise LaunchError(f'QMP connect failed: {exc}', self._exitcode,
                              'pyqemu.board child', self._output) from exc
        finally:
            watchdog.cancel()
            watchdog.join()
        self._qmp = qmp

    # Control

    @property
    def pid(self) -> Optional[int]:
        return None if self._proc is None else self._proc.pid

    @property
    def endpoint(self) -> Any:
        """The control link: the QMP connection (D6 adds the link)."""
        if self._qmp is None:
            raise MachineError('the machine is not running')
        return self._qmp

    @property
    def exitcode(self) -> Optional[int]:
        return self._exitcode

    @property
    def output(self) -> Optional[str]:
        """The child's stdout and stderr, once it is reaped."""
        return self._output

    def qmp(self, command: str, **arguments: Any) -> Any:
        """Run one QMP command; its return value, or CommandError."""
        qmp = self.endpoint
        try:
            response = qmp.cmd_obj({'execute': command,
                                    'arguments': arguments})
        except Exception as exc:
            if self._proc is not None and self._proc.poll() is not None:
                self.close()
                raise MachineExited(f'the machine child exited with '
                                    f'{self._exitcode}', self._exitcode,
                                    self._output) from exc
            raise MachineError(f'QMP {command} failed: {exc}') from exc
        if 'error' in response:
            raise CommandError(command, response['error'])
        return response['return']

    def close(self) -> Optional[int]:
        """
        Quit the machine over QMP and reap the child; its exit status.
        Idempotent.  A child that does not exit within shutdown_timeout
        is killed and MachineError is raised.
        """
        if self._proc is None:
            return self._exitcode
        qmp, self._qmp = self._qmp, None
        if qmp is not None:
            try:
                if self._proc.poll() is None:
                    qmp.cmd_obj({'execute': 'quit'})
            except Exception:  # pylint: disable=broad-except
                pass  # the child is exiting; the wait below decides
            finally:
                _close_qmp(qmp)
        if not self._reap(self._shutdown_timeout):
            raise MachineError('the machine child did not exit; killed')
        return self._exitcode

    def kill(self) -> Optional[int]:
        """Kill the child and reap it."""
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.kill()
            self._reap(None)
        return self._exitcode

    def _reap(self, timeout: Optional[float]) -> bool:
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
        if self._qmp is not None:
            _close_qmp(self._qmp)
            self._qmp = None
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


def _close_qmp(qmp: Any) -> None:
    """Close a QMP connection whose peer may be gone already."""
    try:
        qmp.close()
    except Exception:  # pylint: disable=broad-except
        pass


# The phases of a child's error report: "setup" before build is called
# (the build module, the options, the extension import, qemu_init() and
# the -preconfig properties), "build" once it was called (the hook, D26
# and the rest of the construction).
_CHILD_PHASES = ('setup', 'build')


def _child_main(argv: List[str]) -> int:
    """
    The spawned child: import build, construct the machine with a QMP
    monitor on the inherited socket, report, run until quit, close.
    """
    config = json.loads(argv[0])
    qmp_fd, report_fd = int(argv[1]), int(argv[2])
    called = []

    def build(m: Machine) -> None:
        called.append(True)
        func(m, **build_args)

    with os.fdopen(report_fd, 'w') as report:
        try:
            modname, funcname = config['build'].split(':')
            func = getattr(importlib.import_module(modname), funcname)
            build_args = config['build_args']
            args = ['-chardev', f'socket,id=pyqemu-qmp,fd={qmp_fd}',
                    '-mon', 'chardev=pyqemu-qmp,mode=control']
            if EXIT_WITH_PARENT:
                args += ['-run-with', 'exit-with-parent=on']
            machine = Machine._local(  # pylint: disable=protected-access
                config['target'], build, config['opts'], args)
        except BaseException as exc:  # pylint: disable=broad-except
            cause = exc.__cause__
            report.write(json.dumps({
                'status': 'error',
                'phase': 'build' if called else 'setup',
                'type': type(exc).__name__,
                'message': str(exc),
                'cause': None if cause is None else type(cause).__name__,
            }) + '\n')
            return 1
        report.write(json.dumps({'status': 'ready'}) + '\n')
    try:
        status = machine.run()
    finally:
        machine.close()
    return status
