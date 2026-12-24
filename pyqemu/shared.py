# SPDX-License-Identifier: GPL-2.0-or-later
"""
Shared RAM between spawned machines (M1, D60, D70).

`SharedMemory` is a memfd (``os.memfd_create`` + ``os.ftruncate``) that
the coordinator owns; ``Machine.spawn(shared_memory=[...])`` hands it, or
a `SharedWindow` of it (``mem.window(offset, size)``: the range one
instance is permitted to map), to a child through the existing
``pass_fds`` mechanism.  The child's config JSON carries ``{name, fd,
offset, size}``; in the child ``Machine.shared_memory[name]`` is that
window, and ``Machine.add_shared_ram(name, base, size, fd=window)`` maps
it (the C ``RAM_FD`` region kind, ``RAM_SHARED``).

Ownership of the descriptors:

- The coordinator's `SharedMemory` owns its fd until `SharedMemory.close`
  (or the context manager, or garbage collection).  Closing it does not
  unmap anything: every child's QEMU maps its own duplicate.
- ``pass_fds`` gives the child a copy under the same number; the child
  owns that copy and closes it once its construction ended (success or
  failure).  The RAM region maps a further duplicate that its RAM block
  owns until the process exits.
- Nothing here is migrated: a machine with shared RAM refuses migrate
  and savevm/snapshot-save with an explicit error (D70).

The rules for the guests (D60, D70): no cross-process atomicity (TCG
lowers LDREX/STREX to plain accesses per process), guest coherence by
barriers at release points, and execution from shared RAM only after an
explicit code flush at a release point (``Machine.flush_code`` or
``PeripheralHandle.flush_code``): a write by another process never
invalidates this process's translated code.

The permitted window is a cooperative limit, not an isolation
boundary.  It is enforced in Python (``Machine.add_shared_ram`` refuses
a range outside it); the child still inherits a descriptor of the whole
memfd, and the C side checks only page alignment and the end of the
file.  Code running in the child (its build, a Python peripheral) can
map or write any part of the file.  Isolation between instances is the
process boundary plus trusted build code, as for every pyqemu child.

The memfd is sealed against resizing once it has its size
(``MFD_ALLOW_SEALING``, then ``F_SEAL_SHRINK | F_SEAL_GROW |
F_SEAL_SEAL``): a child cannot truncate it under the other mappings
(which would SIGBUS them) nor grow it.  Writes stay allowed (no
``F_SEAL_WRITE``: the file is the shared RAM).

memfd is Linux-only; a shared file (``path=``) is the later
Windows/shared-file wave and raises NotImplementedError today.
"""

import fcntl
import mmap
import os
import threading
from typing import Any, Dict, Optional

__all__ = ('SharedMemory', 'SharedWindow', 'PAGE_SIZE')

#: the host page size: shared RAM sizes and offsets are multiples of it
PAGE_SIZE = mmap.PAGESIZE
_UINT64 = (1 << 64) - 1


def _check_int(what: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{what} must be an int')


def _check_pages(what: str, value: int, positive: bool) -> None:
    _check_int(what, value)
    if value < 0 or (positive and value == 0) or value > _UINT64:
        raise ValueError(f'{what} {value:#x} is out of range')
    if value % PAGE_SIZE:
        raise ValueError(f'{what} {value:#x} is not a multiple of the host '
                         f'page size {PAGE_SIZE:#x}')


class SharedWindow:
    """
    The range [offset, offset + size) of a shared memory file that one
    instance may map (D60: access control at region granularity).  In
    the coordinator it is made by `SharedMemory.window` and refers to
    the memory's fd, which it does not own.  In a spawned child it is
    ``Machine.shared_memory[name]``, over the inherited copy of the fd,
    which the child closes after its construction: ``fd`` is valid
    inside ``build`` only.  The window is a cooperative limit enforced
    in Python, not an isolation boundary (see the module docstring).
    Make one with `SharedMemory.window`; the constructor is private.
    """

    def __init__(self, name: str, fd: int, offset: int, size: int,
                 memory: Optional['SharedMemory'] = None):
        if not isinstance(name, str) or not name or '/' in name:
            raise ValueError(f'invalid shared memory name {name!r}')
        _check_int('fd', fd)
        if memory is None and fd < 0:
            raise ValueError(f'invalid file descriptor {fd}')
        if memory is not None and not isinstance(memory, SharedMemory):
            raise TypeError('memory must be a SharedMemory')
        _check_pages('offset', offset, False)
        _check_pages('size', size, True)
        if memory is not None and offset + size > memory.size:
            raise ValueError(f'shared memory {name}: window '
                             f'{offset:#x}+{size:#x} is outside its '
                             f'{memory.size:#x} bytes')
        self.name = name
        self.offset = offset
        self.size = size
        self._fd = fd
        self._memory = memory

    @property
    def fd(self) -> int:
        """The file descriptor; ValueError once it was closed."""
        if self._memory is not None:
            return self._memory.fd
        if self._fd < 0:
            raise ValueError(f'shared memory {self.name}: the descriptor is '
                             f'closed (valid inside build only)')
        return self._fd

    def _config(self) -> Dict[str, Any]:
        """The child's config entry; the fd number is the inherited one."""
        return {'name': self.name, 'fd': self.fd, 'offset': self.offset,
                'size': self.size}

    @classmethod
    def _inherited(cls, entry: Dict[str, Any]) -> 'SharedWindow':
        """The child's window over the fd it inherited (it owns it)."""
        return cls(entry['name'], entry['fd'], entry['offset'],
                   entry['size'])

    def _close_inherited(self) -> None:
        """Child side: close the inherited copy, once."""
        fd, self._fd = self._fd, -1
        if self._memory is None and fd >= 0:
            os.close(fd)

    def __repr__(self) -> str:
        return (f'SharedWindow({self.name!r}, offset={self.offset:#x}, '
                f'size={self.size:#x})')


class SharedMemory:
    """
    A memfd of size bytes (a multiple of `PAGE_SIZE`), created zeroed
    with ``os.memfd_create(..., MFD_CLOEXEC)`` and ``os.ftruncate``, and
    owned by this object until `close`.  name identifies it in the
    children (``Machine.shared_memory[name]``) and names the memfd.
    `read`/`write` access the file directly (``os.pread``/``pwrite``),
    as another process would: they bypass every QEMU and never
    invalidate a child's translated code.  Linux only (memfd).
    """

    def __init__(self, name: str, size: int):
        if not isinstance(name, str) or not name or '/' in name:
            raise ValueError(f'invalid shared memory name {name!r}')
        _check_pages('size', size, True)
        if not hasattr(os, 'memfd_create'):
            raise NotImplementedError('shared memory needs memfd (Linux); '
                                      'a shared file is a later wave (D70)')
        self.name = name
        self.size = size
        self._lock = threading.Lock()
        self._fd = -1
        fd = os.memfd_create(f'pyqemu-{name}',
                             os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
        try:
            os.ftruncate(fd, size)
            # no child may resize the file under the others' mappings
            fcntl.fcntl(fd, fcntl.F_ADD_SEALS, fcntl.F_SEAL_SHRINK |
                        fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    @property
    def closed(self) -> bool:
        """Whether `close` ran."""
        return self._fd < 0

    @property
    def fd(self) -> int:
        """The memfd; ValueError once closed."""
        fd = self._fd
        if fd < 0:
            raise ValueError(f'shared memory {self.name} is closed')
        return fd

    def window(self, offset: int = 0,
               size: Optional[int] = None) -> SharedWindow:
        """
        The permitted window [offset, offset + size) of this memory for
        one instance (size defaults to the rest); ValueError for a
        window outside it or not page-aligned.
        """
        self.fd  # pylint: disable=pointless-statement
        _check_pages('offset', offset, False)
        if size is None:
            size = self.size - offset
        return SharedWindow(self.name, -1, offset, size, memory=self)

    def _check_access(self, offset: int, n: int) -> None:
        _check_int('offset', offset)
        _check_int('size', n)
        if offset < 0 or n < 0 or offset + n > self.size:
            raise ValueError(f'shared memory {self.name}: {offset:#x}+{n:#x} '
                             f'is outside its {self.size:#x} bytes')

    def read(self, offset: int, n: int) -> bytes:
        """n bytes at offset of the file."""
        self._check_access(offset, n)
        return os.pread(self.fd, n, offset)

    def write(self, offset: int, data: bytes) -> None:
        """Write the bytes-like data at offset of the file."""
        data = bytes(data)
        self._check_access(offset, len(data))
        done = 0
        while done < len(data):
            done += os.pwrite(self.fd, data[done:], offset + done)

    def close(self) -> None:
        """Close the memfd, once; the children keep their mappings."""
        with self._lock:
            fd, self._fd = self._fd, -1
        if fd >= 0:
            os.close(fd)

    def __enter__(self) -> 'SharedMemory':
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __del__(self) -> None:
        fd = getattr(self, '_fd', -1)
        if fd >= 0:
            self._fd = -1
            os.close(fd)

    def __repr__(self) -> str:
        state = 'closed' if self.closed else f'fd={self._fd}'
        return f'SharedMemory({self.name!r}, {self.size:#x}, {state})'
