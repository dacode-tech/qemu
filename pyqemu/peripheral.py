# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.peripheral: the Python side of a Python peripheral (U27).

The descriptors and error classes of a peripheral implemented in Python
and hosted by the fork's generic ``pyqemu-peripheral`` sysbus device
(.agents/knowledge/patterns/python-peripheral-api.md sections 3, 6 and
7); `pyqemu.board` re-exports them and `Machine.add_peripheral` binds an
instance.  Pure Python: importing this module imports no extension.

A `Peripheral` subclass declares its MMIO regions as `MMIORegion`
descriptors in ``REGIONS`` and implements ``read``/``write``; every
guest access to a region calls one of them with the region index, the
region-relative offset, the access size in bytes and the access's
`Attrs`.  A read returns an int (masked to the size); a write returns
nothing.  A bus error is signalled by raising a `PeripheralAccessError`
(``PeripheralBusError``, ``PeripheralDecodeError``,
``PeripheralAccessDenied``), whose ``result`` is a MemTxResult bit set:
the extension keeps 1..7 and turns 0 or anything else into
``MEMTX_ERROR``.  Any other exception, and a read that does not return
an int, is ``MEMTX_ERROR`` too; no exception reaches QEMU.

Callbacks run with QEMU's BQL and the GIL held, on the thread that made
the access (a vCPU thread or the thread that built the machine): they
must be short, touch only the peripheral's own state and never call
QEMU or the `pyqemu.board` wrappers.

Scope of U27: the MMIO bridge.  The ``realize``/``reset``/``unrealize``
callbacks of the lifecycle are U28's; ``reset`` is a required override
already (it is not called yet).  ``accepts`` (valid.accepts) is
deferred: it can be reached without the BQL (U225).
"""

import enum
import re
from dataclasses import dataclass
from typing import Any, Optional

__all__ = ('MEMTX_OK', 'MEMTX_ERROR', 'MEMTX_DECODE_ERROR',
           'MEMTX_ACCESS_ERROR', 'MAX_REGIONS', 'AccessSize', 'Attrs',
           'Endian', 'MMIORegion', 'Peripheral', 'PeripheralAccessDenied',
           'PeripheralAccessError', 'PeripheralBusError',
           'PeripheralDecodeError')

# include/exec/memattrs.h
MEMTX_OK = 0
MEMTX_ERROR = 1 << 0
MEMTX_DECODE_ERROR = 1 << 1
MEMTX_ACCESS_ERROR = 1 << 2
# QDEV_MAX_MMIO (include/hw/core/sysbus.h): sysbus_init_mmio() asserts it
MAX_REGIONS = 32

_NAME = re.compile(r'[A-Za-z0-9_.-]+$')
_ACCESS_SIZES = (1, 2, 4, 8)
_UINT64 = (1 << 64) - 1


class PeripheralAccessError(Exception):
    """
    Raised by a peripheral's read/write to fail the access: ``result``
    is the MemTxResult (a nonzero bit set of the MEMTX_* values).  The
    class default is ``MEMTX_ERROR``; ``result=`` overrides it.
    """

    result: Any = MEMTX_ERROR

    def __init__(self, *args: Any, result: Any = None):
        super().__init__(*args)
        if result is not None:
            self.result = result


class PeripheralBusError(PeripheralAccessError):
    """The device returned an error (MEMTX_ERROR)."""

    result = MEMTX_ERROR


class PeripheralDecodeError(PeripheralAccessError):
    """Nothing at that offset (MEMTX_DECODE_ERROR)."""

    result = MEMTX_DECODE_ERROR


class PeripheralAccessDenied(PeripheralAccessError):
    """The access is not allowed (MEMTX_ACCESS_ERROR)."""

    result = MEMTX_ACCESS_ERROR


class Endian(enum.Enum):
    """
    A region's endianness (enum device_endian).  ``NATIVE`` is QEMU's
    legacy DEVICE_NATIVE_ENDIAN, which some targets opt out of: it is
    refused; name ``LITTLE`` or ``BIG``.
    """

    NATIVE = 0
    BIG = 1
    LITTLE = 2


def _check_int(what: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{what} must be an int')


@dataclass(frozen=True)
class AccessSize:
    """
    Access sizes in bytes: ``min`` and ``max`` are 1, 2, 4 or 8, min <=
    max; ``unaligned`` allows unaligned accesses.  As ``valid`` they are
    guest-visible (QEMU fails other accesses with MEMTX_DECODE_ERROR);
    as ``impl`` they are what the callbacks see (QEMU splits or rounds
    other accesses).
    """

    min: int = 1
    max: int = 8
    unaligned: bool = False

    def __post_init__(self) -> None:
        for what in ('min', 'max'):
            value = getattr(self, what)
            _check_int(f'AccessSize.{what}', value)
            if value not in _ACCESS_SIZES:
                raise ValueError(f'AccessSize.{what} must be 1, 2, 4 or 8, '
                                 f'not {value}')
        if self.min > self.max:
            raise ValueError(f'AccessSize: min {self.min} > max {self.max}')
        if not isinstance(self.unaligned, bool):
            raise TypeError('AccessSize.unaligned must be a bool')


@dataclass(frozen=True)
class MMIORegion:
    """
    One MMIO region of a peripheral: a name (letters, digits, ``_.-``),
    a size in bytes (non-zero, below 2**64 - 1), the endianness
    (``LITTLE`` by default; ``NATIVE`` is refused) and the ``valid`` and
    ``impl`` access sizes (default 1..8, aligned).  ``impl.unaligned``
    needs ``valid.unaligned``, and a ``BIG`` region needs ``impl.min <=
    valid.min`` (QEMU's rounding of a big-endian access computes a
    negative shift).  ``accepts`` is deferred and must be None.  Where
    the region is mapped is decided when it is mapped
    (``Device.mmio[n].map``), not here.

    QEMU rounds an access smaller than ``impl.min`` up to ``impl.min``
    bytes at the same offset, so a legal guest access can cross the end
    of the region: with ``valid.min=1`` and ``impl.min=4``, a byte
    access to one of the last three bytes of the region does; the
    access then fails with MEMTX_DECODE_ERROR without calling the
    peripheral.  Choose ``impl.min`` accordingly (``valid.min >=
    impl.min``, or ``impl.min=1``) or leave room at the region's end.
    """

    name: str
    size: int
    endian: Endian = Endian.LITTLE
    valid: AccessSize = AccessSize()
    impl: AccessSize = AccessSize()
    accepts: Optional[Any] = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME.match(self.name):
            raise ValueError(f'invalid region name {self.name!r}')
        _check_int('MMIORegion.size', self.size)
        # QEMU reads a size of UINT64_MAX as 2**64
        if not 0 < self.size < _UINT64:
            raise ValueError(f'region {self.name}: size {self.size:#x} is '
                             f'out of range')
        if not isinstance(self.endian, Endian):
            raise TypeError(f'region {self.name}: endian must be an Endian')
        if self.endian is Endian.NATIVE:
            raise ValueError(f'region {self.name}: Endian.NATIVE is the '
                             f'legacy native endianness, which targets may '
                             f'opt out of; use Endian.LITTLE or Endian.BIG')
        for what in ('valid', 'impl'):
            if not isinstance(getattr(self, what), AccessSize):
                raise TypeError(f'region {self.name}: {what} must be an '
                                f'AccessSize')
        if self.impl.unaligned and not self.valid.unaligned:
            raise ValueError(f'region {self.name}: impl.unaligned needs '
                             f'valid.unaligned')
        if self.endian is Endian.BIG and self.impl.min > self.valid.min:
            raise ValueError(f'region {self.name}: a big-endian region '
                             f'needs impl.min <= valid.min')
        if self.accepts is not None:
            raise ValueError(f'region {self.name}: accepts is not supported '
                             f'yet (valid.accepts can be called without '
                             f'the BQL; U225)')


@dataclass(frozen=True)
class Attrs:
    """The MemTxAttrs of an access (include/exec/memattrs.h)."""

    secure: bool = False
    space: int = 0
    user: bool = False
    memory: bool = False
    debug: bool = False
    requester_id: int = 0
    pid: int = 0
    address_type: int = 0
    unspecified: bool = False


class Peripheral:
    """
    The base class of a Python peripheral; see the module docstring.
    A subclass sets ``REGIONS`` (at most `MAX_REGIONS`) and overrides
    ``reset`` and the accessors it implements: the default ``read`` and
    ``write`` raise `PeripheralDecodeError`.
    """

    REGIONS: tuple = ()

    def reset(self, kind: Any) -> None:
        """Required override: restore the reset values (called by U28)."""
        raise NotImplementedError('a Peripheral subclass implements reset()')

    def read(self, region: int, offset: int, size: int,
             attrs: Attrs) -> int:
        """The value of the size-byte access at offset of region."""
        raise PeripheralDecodeError(f'no read at {offset:#x} of region '
                                    f'{region}')

    def write(self, region: int, offset: int, value: int, size: int,
              attrs: Attrs) -> None:
        """Store the size-byte value at offset of region."""
        raise PeripheralDecodeError(f'no write at {offset:#x} of region '
                                    f'{region}')


def _regions(obj: Any) -> tuple:
    """
    obj's checked region descriptors, before QEMU is called: TypeError
    for a non-Peripheral or a bad REGIONS, ValueError for more than
    MAX_REGIONS regions, duplicate names or a missing reset override.
    """
    if not isinstance(obj, Peripheral):
        raise TypeError('the peripheral must be a pyqemu.board.Peripheral '
                        'instance')
    if type(obj).reset is Peripheral.reset:
        raise ValueError(f'{type(obj).__name__} does not override reset()')
    regions = obj.REGIONS
    if not isinstance(regions, (tuple, list)):
        raise TypeError('REGIONS must be a tuple of MMIORegion')
    regions = tuple(regions)
    for r in regions:
        if not isinstance(r, MMIORegion):
            raise TypeError('REGIONS must be a tuple of MMIORegion')
    if len(regions) > MAX_REGIONS:
        raise ValueError(f'{type(obj).__name__}: {len(regions)} regions; a '
                         f'sysbus device has at most {MAX_REGIONS}')
    names = [r.name for r in regions]
    if len(set(names)) != len(names):
        raise ValueError(f'{type(obj).__name__}: duplicate region names')
    return regions
