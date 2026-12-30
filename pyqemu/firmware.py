# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.firmware: a board's load targets and its unified firmware-loading
API (D79; D68, D69, D81, D86; U446).

D79 layers a machine definition in three: a SoC file (a SoC constructor,
e.g. `pyqemu.machines.stm32mp157.soc_ir`), a board file that imports the
SoC and provides a board constructor (e.g.
`pyqemu.machines.stm32mp157c_dk2.construct`), and the high-level runtime
script that assembles boards, interconnects them and loads firmware.
This module is what the board constructor hands the script: a `Board`
with its live device instances and its load targets.

Modes
-----

A board boots in one of two modes; the loading API differs only by it:

- **direct** (D69; only where the board supports it): the board
  constructor takes a `pyqemu.ir.DirectBoot` (``direct=``) and lowers it
  through the IR (``prepare(...).direct_boot``): kernel, initrd and the
  patched DTB written at every reset, the entry CPU's reset registers.
  `Board.mode` is ``'direct'`` and `Board.direct_boot` its plan.
- **full** (D79): the script (or the board constructor's ``firmware=``,
  a list of `FirmwareLoad`) loads each firmware image into a load
  target with `Board.load` / `FirmwareTarget.load`.  There is no IR
  lowering of firmware images (no ``BootSpec(mode='firmware')``).

Load targets
------------

Every target has one ``load(path, *, format, address=None, offset=0,
size=None, load_address_offset=0, partition=None)`` returning a
`Loaded`; each refuses the arguments its kind does not take with
ValueError before anything is written:

- `MemoryTarget` (``kind`` ``'memory'``): an address-space view of the
  board (the system memory or a `pyqemu.board.View`, e.g. the secure
  view).  ``load`` is `pyqemu.board.Machine.load` (D68, U442): a raw
  blob (``address``, file ``offset``/``size``) or an ELF
  (``load_address_offset``) as QEMU ROM blobs, written at machine-ready
  and again at every system reset; inside the construction hook only.
  ``partition`` is refused.
- `MediaTarget` (``kind`` ``'media'``): a block medium the board serves
  to a device, e.g. the SD card in a slot (`pyqemu.board.Drive`, D81,
  D86).  ``load`` writes a raw image's bytes (``offset``/``size`` of
  the file) at byte ``address`` of the medium, or at ``address``
  (default 0) inside the GPT ``partition`` named so (`partitions`),
  through `pyqemu.board.Drive.write`: written now and flushed, so it
  persists in the image file unless the drive is a fresh-run
  ``snapshot``; it is not undone by a reset.  ELF images and
  ``load_address_offset`` are refused (a medium holds bytes, not
  segments).  In the hook or while the machine is not running.
- `MaskRomTarget` (``kind`` ``'mask-rom'``; D87 D6, U460): the SoC's
  boot ROM handing a first-stage boot image over to the CPU, as the
  mask ROM does on hardware after it read the image from the boot
  medium.  The target is SoC-neutral: it checks the standard ``load``
  arguments, reads the image bytes (``offset``/``size`` of the file)
  and delegates the handoff itself to a SoC-provided loader object
  (`MaskRomLoader`: its ``formats`` and ``handoff``), e.g. the
  STM32MP15 stub, STM32 v1 image and BootAPIContext of
  `pyqemu.machines.stm32mp157.Stm32Mp15MaskRom`.  ``address``,
  ``partition`` and ``load_address_offset`` are refused: the image
  format places the image, not the caller.  The loader decides when it
  may run.  The STM32MP15 one loads ROM blobs
  (`pyqemu.board.Machine.load_data`; D87 D5(b), D89, ``qemu:U472``):
  written at machine-ready and again at every system reset, so a guest
  reset re-enters the fresh image; like `MemoryTarget`, it loads inside
  the construction hook only (QEMUError/RuntimeError after it).  The
  `Loaded` ``low`` and
  ``high`` span every range the loader wrote, gaps included, so they
  are not one contiguous written block; ``size`` is the sum of the
  bytes written.
- an embedded-flash target (``kind`` ``'flash'``): a board with on-chip
  flash subclasses `FirmwareTarget` with the same ``load`` signature
  (programs the flash contents); none is implemented yet.

Ownership: targets and the board hold the machine's wrappers (they own
nothing in QEMU); they are valid for the machine's lifetime and refuse
use after it closes through those wrappers.  No module state.
"""

import os
import struct
import zlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, NamedTuple, Optional

from .media import MediaError

__all__ = ('Loaded', 'FirmwareLoad', 'FirmwareTarget', 'MemoryTarget',
           'MediaTarget', 'MaskRomHandoff', 'MaskRomLoader',
           'MaskRomTarget', 'GptPartition', 'Board', 'MODES')

#: the boot modes of a `Board`
MODES = ('full', 'direct')

_SECTOR = 512
#: one media write: below `pyqemu.board.Drive`'s 64 MiB per call
_CHUNK = 16 << 20
#: the most GPT entry bytes read (128 entries of 128 bytes is 16 KiB)
_GPT_MAX_ENTRY_BYTES = 1 << 20


class Loaded(NamedTuple):
    """
    What a `FirmwareTarget.load` loaded: the ``target`` name and its
    ``kind`` (``'memory'``, ``'media'``, ``'mask-rom'``, ``'flash'``),
    the image ``format`` and file ``path``, the range [``low``,
    ``high``) it spans in the target (guest addresses of the view for
    memory, byte offsets of the medium for media, the guest addresses
    from the lowest to the highest byte the handoff wrote for a mask
    ROM), the ``size`` in bytes loaded (for a mask ROM, every byte the
    handoff wrote) and, for an ELF or a mask-ROM image, its ``entry``
    point (`pyqemu.board.LoadedImage.entry`).
    """
    target: str
    kind: str
    format: str
    path: str
    low: int
    high: int
    size: int
    entry: Optional[int]


@dataclass(frozen=True)
class FirmwareLoad:
    """
    One firmware load of a board's full boot (``firmware=`` of the board
    constructor, `Board.load_all`): the arguments of `Board.load`.  A
    mapping of these fields (JSON for a spawned build) is accepted by
    `from_value`.
    """

    target: str
    path: str
    format: str
    address: Optional[int] = None
    offset: int = 0
    size: Optional[int] = None
    load_address_offset: int = 0
    partition: Optional[str] = None

    @classmethod
    def from_value(cls, value: Any) -> 'FirmwareLoad':
        """``value`` as a `FirmwareLoad`: one, or a mapping of its fields
        (TypeError otherwise, or for an unknown/missing field)."""
        if isinstance(value, FirmwareLoad):
            return value
        if isinstance(value, Mapping):
            try:
                return cls(**dict(value))
            except TypeError as e:
                raise TypeError(f'firmware load {dict(value)!r}: {e}') \
                    from e
        raise TypeError(f'a firmware load is a FirmwareLoad or a mapping '
                        f'of its fields, not {type(value).__name__}')

    def kwargs(self) -> Dict[str, Any]:
        """The keyword arguments of `FirmwareTarget.load`."""
        return {'format': self.format, 'address': self.address,
                'offset': self.offset, 'size': self.size,
                'load_address_offset': self.load_address_offset,
                'partition': self.partition}


def _int(what: str, value: Any, optional: bool = False) -> None:
    if value is None and optional:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f'{what} must be an int' +
                        (' or None' if optional else ''))


class FirmwareTarget(ABC):
    """
    A load target of a board (module doc): ``name`` (its key in
    `Board.targets`) and ``kind``.  Subclasses implement `load`.
    """

    kind = ''

    def __init__(self, name: str):
        if not isinstance(name, str) or not name:
            raise TypeError('a target name is a non-empty str')
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    @abstractmethod
    def load(self, path: Any, *, format: str,
             address: Optional[int] = None, offset: int = 0,
             size: Optional[int] = None, load_address_offset: int = 0,
             partition: Optional[str] = None) -> Loaded:
        # pylint: disable=redefined-builtin,too-many-arguments
        """Load the firmware file ``path`` (module doc)."""

    def __repr__(self) -> str:
        return f'<{type(self).__name__} {self._name}>'


class MemoryTarget(FirmwareTarget):
    """
    An address-space view of a board as a load target (module doc):
    ``view`` is the machine's `pyqemu.board.Memory` or one of its
    `pyqemu.board.View`; `load` is `pyqemu.board.Machine.load`.
    """

    kind = 'memory'

    def __init__(self, machine: Any, name: str, view: Any):
        super().__init__(name)
        self._machine = machine
        self._view = view

    @property
    def view(self) -> Any:
        """The `pyqemu.board.Memory` or `pyqemu.board.View`."""
        return self._view

    def load(self, path: Any, *, format: str,
             address: Optional[int] = None, offset: int = 0,
             size: Optional[int] = None, load_address_offset: int = 0,
             partition: Optional[str] = None) -> Loaded:
        # pylint: disable=redefined-builtin,too-many-arguments
        """
        `pyqemu.board.Machine.load` into the view (D68): its arguments,
        checks and errors; ValueError for a ``partition``.
        """
        if partition is not None:
            raise ValueError(f'{self._name}: a memory target has no '
                             'partition; give the address')
        li = self._machine.load(self._view, path, format=format,
                                address=address, offset=offset, size=size,
                                load_address_offset=load_address_offset)
        return Loaded(self._name, self.kind, li.format, li.path, li.low,
                      li.high, li.size, li.entry)


class GptPartition(NamedTuple):
    """A GPT entry of a medium: ``name``, byte ``offset`` and ``size``,
    its ``type_guid`` and unique ``guid`` (lower-case strings)."""
    name: str
    offset: int
    size: int
    type_guid: str
    guid: str


def _guid(raw: bytes) -> str:
    a, b, c = struct.unpack_from('<IHH', raw)
    return (f'{a:08x}-{b:04x}-{c:04x}-{raw[8:10].hex()}-'
            f'{raw[10:16].hex()}')


class MediaTarget(FirmwareTarget):
    """
    A block medium of a board as a load target (module doc): ``drive``
    the `pyqemu.board.Drive` a device serves (e.g. the SD card in a
    slot) and ``image`` the `pyqemu.media.MediaImage` it was generated
    as, if the board generated it (else None).  `read`, `write`, `size`
    and `path` are the drive's.
    """

    kind = 'media'

    def __init__(self, name: str, drive: Any, image: Any = None):
        super().__init__(name)
        self._drive = drive
        self._image = image

    @property
    def drive(self) -> Any:
        """The `pyqemu.board.Drive` (block node) served to the device."""
        return self._drive

    @property
    def image(self) -> Any:
        """The generated `pyqemu.media.MediaImage`, or None."""
        return self._image

    @property
    def path(self) -> str:
        """The image file the drive opened."""
        return self._drive.path

    @property
    def size(self) -> int:
        """The medium's size in bytes."""
        return self._drive.size

    def read(self, offset: int, size: int) -> bytes:
        """`pyqemu.board.Drive.read`."""
        return self._drive.read(offset, size)

    def write(self, offset: int, data: Any) -> None:
        """`pyqemu.board.Drive.write` (flushed)."""
        self._drive.write(offset, data)

    def partitions(self) -> Dict[str, GptPartition]:
        """
        The medium's GPT entries by name, in table order, read from the
        primary GPT (LBA 1, 512-byte sectors; header and entry CRC32s
        checked).  An entry with an empty name is named ``#<n>``, its
        0-based index in the entry array.  `pyqemu.media.MediaError`,
        raised before any read past the medium, for a medium too small
        for a GPT, without a valid primary GPT, with an entry array or
        an entry outside the medium, an entry that ends before it
        starts, or two entries of one name.
        """
        total = self._drive.size
        if total < 2 * _SECTOR:
            raise MediaError(f'{self._name}: no GPT (the medium is '
                             f'{total:#x} bytes)')
        hdr = self._drive.read(_SECTOR, _SECTOR)
        if hdr[:8] != b'EFI PART':
            raise MediaError(f'{self._name}: no GPT (no "EFI PART" '
                             'signature at LBA 1)')
        hsize, hcrc = struct.unpack_from('<II', hdr, 12)
        if not 92 <= hsize <= _SECTOR:
            raise MediaError(f'{self._name}: bad GPT header size {hsize}')
        check = bytearray(hdr[:hsize])
        check[16:20] = b'\0\0\0\0'
        if zlib.crc32(check) != hcrc:
            raise MediaError(f'{self._name}: GPT header CRC mismatch')
        lba, count, esize, ecrc = struct.unpack_from('<QIII', hdr, 72)
        if esize < 128 or esize % 8 or count * esize > _GPT_MAX_ENTRY_BYTES:
            raise MediaError(f'{self._name}: bad GPT entry array '
                             f'({count} entries of {esize} bytes)')
        if lba < 2 or lba * _SECTOR + count * esize > total:
            raise MediaError(f'{self._name}: the GPT entry array at LBA '
                             f'{lba:#x} ({count * esize:#x} bytes) is '
                             f'outside the medium ({total:#x} bytes)')
        table = self._drive.read(lba * _SECTOR, count * esize)
        if zlib.crc32(table) != ecrc:
            raise MediaError(f'{self._name}: GPT entry array CRC mismatch')
        out: Dict[str, GptPartition] = {}
        for i in range(count):
            e = table[i * esize:(i + 1) * esize]
            if not any(e[:16]):
                continue
            first, last = struct.unpack_from('<QQ', e, 32)
            name = e[56:128].decode('utf-16-le', 'replace').split('\0')[0]
            if not name:
                name = f'#{i}'
            if last < first:
                raise MediaError(f'{self._name}: GPT entry {name!r} ends '
                                 'before it starts')
            if (last + 1) * _SECTOR > total:
                raise MediaError(f'{self._name}: GPT entry {name!r} (LBA '
                                 f'{first:#x}..{last:#x}) runs past the '
                                 f'end of the medium ({total:#x} bytes)')
            if name in out:
                raise MediaError(f'{self._name}: two GPT entries named '
                                 f'{name!r}')
            out[name] = GptPartition(name, first * _SECTOR,
                                     (last - first + 1) * _SECTOR,
                                     _guid(e[:16]), _guid(e[16:32]))
        return out

    def load(self, path: Any, *, format: str,
             address: Optional[int] = None, offset: int = 0,
             size: Optional[int] = None, load_address_offset: int = 0,
             partition: Optional[str] = None) -> Loaded:
        # pylint: disable=redefined-builtin,too-many-arguments
        """
        Write ``size`` bytes (default: the rest) of the raw image file
        ``path`` from its byte ``offset`` onto the medium (module doc):
        at byte ``address`` of the medium, or, with ``partition``, at
        ``address`` (default 0) inside that GPT partition.

        Checked before anything is written: TypeError for an argument of
        the wrong type; ValueError for ``format`` other than ``'raw'``,
        a ``load_address_offset``, no ``address`` without ``partition``,
        a negative value, an empty or out-of-file range, or a range past
        the end of the partition or of the medium (both always checked),
        and for an unknown ``partition`` (naming the ones there);
        `pyqemu.media.MediaError` for a GPT `partitions` refuses (no
        valid GPT, an entry outside the medium); OSError for the file.
        Then the drive's errors (QEMUError for a read-only drive or an
        I/O error; what was written before stays).
        """
        if format != 'raw':
            raise ValueError(f'{self._name}: a medium takes raw images, '
                             f'not {format!r}')
        _int('load_address_offset', load_address_offset)
        if load_address_offset:
            raise ValueError(f'{self._name}: a medium takes no '
                             'load_address_offset')
        _int('address', address, optional=True)
        _int('offset', offset)
        _int('size', size, optional=True)
        if partition is not None and not isinstance(partition, str):
            raise TypeError('partition must be a str or None')
        if isinstance(path, bytes):
            raise TypeError('path must be a str or os.PathLike')
        path = os.fspath(path)
        if not isinstance(path, str) or not path or '\0' in path:
            raise ValueError(f'invalid file path {path!r}')
        if partition is None and address is None:
            raise ValueError(f'{self._name}: give the address on the '
                             'medium or a partition')
        rel = 0 if address is None else address
        if rel < 0 or offset < 0:
            raise ValueError('address and offset must not be negative')
        if size is not None and size <= 0:
            raise ValueError(f'size {size:#x} is empty or negative')
        with open(path, 'rb') as fh:
            length = os.fstat(fh.fileno()).st_size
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
            if partition is None:
                base, limit, where = 0, self._drive.size, 'the medium'
            else:
                parts = self.partitions()
                if partition not in parts:
                    raise ValueError(
                        f'{self._name}: no partition {partition!r} (has '
                        f'{", ".join(parts) or "none"})')
                base, limit = parts[partition].offset, parts[partition].size
                where = f'partition {partition!r}'
            if rel + size > limit:
                raise ValueError(f'{size:#x} bytes at {rel:#x} run past '
                                 f'the end of {where} ({limit:#x} bytes)')
            total = self._drive.size
            if base + rel + size > total:
                raise ValueError(f'{size:#x} bytes at {base + rel:#x} run '
                                 f'past the end of the medium ({total:#x} '
                                 'bytes)')
            fh.seek(offset)
            pos, left = base + rel, size
            while left:
                data = fh.read(min(left, _CHUNK))
                if not data:
                    raise OSError(f'{path} shrank while loading it')
                self._drive.write(pos, data)
                pos += len(data)
                left -= len(data)
        return Loaded(self._name, self.kind, 'raw', os.path.abspath(path),
                      base + rel, base + rel + size, size, None)


class MaskRomHandoff(NamedTuple):
    """
    What a `MaskRomLoader.handoff` did: the image ``format`` it handed
    over, the guest address ``ranges`` it wrote (``(low, high)`` pairs,
    each non-empty: e.g. the ROM stub, the image and the boot context)
    and the image ``entry`` point the boot CPU starts at (or None).
    """
    format: str
    ranges: tuple
    entry: Optional[int]


class MaskRomLoader(ABC):
    """
    The SoC half of a `MaskRomTarget` (module doc): ``formats`` are the
    image formats it hands over; `handoff` parses the image bytes,
    checks them and writes what the SoC's mask ROM would leave behind
    (a ROM stub, the image, a boot context).  It raises before any
    write for an image it refuses.  Implementations hold the machine's
    wrappers only and no module state.
    """

    formats: tuple = ()

    @abstractmethod
    def handoff(self, data: bytes, *, format: str,
                path: str) -> MaskRomHandoff:
        # pylint: disable=redefined-builtin
        """Hand the image ``data`` (read from ``path``) over."""


class MaskRomTarget(FirmwareTarget):
    """
    A SoC's mask ROM as a load target (module doc; D87 D6): ``loader``
    is the SoC's `MaskRomLoader` (any object with its ``formats`` and
    ``handoff``).  `load` checks the standard arguments and reads the
    image, the loader writes it.
    """

    kind = 'mask-rom'

    def __init__(self, name: str, loader: Any):
        super().__init__(name)
        formats = getattr(loader, 'formats', None)
        if not callable(getattr(loader, 'handoff', None)) or \
                not isinstance(formats, tuple) or not formats or \
                not all(isinstance(f, str) and f for f in formats):
            raise TypeError(f'{name}: the loader needs a non-empty '
                            'formats tuple of str and a handoff method')
        self._loader = loader

    @property
    def loader(self) -> Any:
        """The SoC's `MaskRomLoader`."""
        return self._loader

    @property
    def formats(self) -> tuple:
        """The image formats the loader hands over."""
        return tuple(self._loader.formats)

    def load(self, path: Any, *, format: str,
             address: Optional[int] = None, offset: int = 0,
             size: Optional[int] = None, load_address_offset: int = 0,
             partition: Optional[str] = None) -> Loaded:
        # pylint: disable=redefined-builtin,too-many-arguments
        """
        Hand the boot image in the file ``path`` over through the SoC's
        loader: ``size`` bytes (default: the rest of the file) from its
        byte ``offset`` are the image (e.g. an image inside a larger
        file); where it goes is the image format's business.

        Checked before the loader runs: TypeError for an argument of
        the wrong type; ValueError for a ``format`` the loader does not
        take, an ``address``, a ``partition``, a ``load_address_offset``,
        a negative ``offset``, an empty or out-of-file range; OSError
        for the file.  Then the loader's errors (ValueError for an
        image it refuses, before it writes anything).

        The `Loaded` ``low`` and ``high`` are [lowest, highest) over all
        the ranges the loader wrote.  That is the span of the writes,
        not one contiguous written block (e.g. a ROM stub at 0 and an
        image near the top of SRAM).  Its ``size`` is the sum of the
        bytes written, and its ``entry`` is the image's.
        """
        if not isinstance(format, str):
            raise TypeError('format must be a str')
        if format not in self._loader.formats:
            raise ValueError(f'{self._name}: a mask ROM takes '
                             f'{", ".join(self._loader.formats)} images, '
                             f'not {format!r}')
        _int('address', address, optional=True)
        if address is not None:
            raise ValueError(f'{self._name}: a mask-ROM image is placed by '
                             'its format; give no address')
        if partition is not None:
            raise ValueError(f'{self._name}: a mask ROM has no partition')
        _int('load_address_offset', load_address_offset)
        if load_address_offset:
            raise ValueError(f'{self._name}: a mask ROM takes no '
                             'load_address_offset')
        _int('offset', offset)
        _int('size', size, optional=True)
        if isinstance(path, bytes):
            raise TypeError('path must be a str or os.PathLike')
        path = os.fspath(path)
        if not isinstance(path, str) or not path or '\0' in path:
            raise ValueError(f'invalid file path {path!r}')
        if offset < 0:
            raise ValueError('offset must not be negative')
        if size is not None and size <= 0:
            raise ValueError(f'size {size:#x} is empty or negative')
        with open(path, 'rb') as fh:
            length = os.fstat(fh.fileno()).st_size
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
            fh.seek(offset)
            data = fh.read(size)
        if len(data) != size:
            raise OSError(f'{path} shrank while loading it')
        path = os.path.abspath(path)
        done = self._loader.handoff(data, format=format, path=path)
        if not isinstance(done, MaskRomHandoff) or not done.ranges or \
                any(not isinstance(r, tuple) or len(r) != 2 or
                    not r[0] < r[1] for r in done.ranges):
            raise TypeError(f'{self._name}: the loader returned '
                            f'{done!r}, not a MaskRomHandoff with '
                            'non-empty ranges')
        return Loaded(self._name, self.kind, done.format, path,
                      min(lo for lo, _hi in done.ranges),
                      max(hi for _lo, hi in done.ranges),
                      sum(hi - lo for lo, hi in done.ranges), done.entry)


class Board:
    """
    A board built by its board constructor (D79): the ``name`` (the
    machine IR's), the ``machine`` and the `pyqemu.construct.
    Construction` (``construction``) it was lowered into, its boot
    `mode` (``'full'`` or ``'direct'``), its load ``targets``
    (`FirmwareTarget` by name) and the ``chardevs`` it made (by role,
    e.g. ``'console'``).  `devices` gives the live device instances by
    IR id.  Made by the board constructor inside the construction hook.
    """

    def __init__(self, name: str, construction: Any, *,
                 targets: Mapping[str, FirmwareTarget],
                 chardevs: Optional[Mapping[str, Any]] = None,
                 supports_direct: bool = False):
        self._name = name
        self._construction = construction
        self._targets = dict(targets)
        self._chardevs = dict(chardevs or {})
        self._supports_direct = supports_direct
        for key, t in self._targets.items():
            if not isinstance(t, FirmwareTarget) or t.name != key:
                raise ValueError(f'target {key!r} is not a FirmwareTarget '
                                 'of that name')
        if self.mode == 'direct' and not supports_direct:
            raise ValueError(f'{name}: this board has no direct boot')

    @property
    def name(self) -> str:
        return self._name

    @property
    def machine(self) -> Any:
        """The `pyqemu.board.Machine`."""
        return self._construction.machine

    @property
    def construction(self) -> Any:
        """The `pyqemu.construct.Construction`."""
        return self._construction

    @property
    def supports_direct(self) -> bool:
        """Whether the board constructor takes ``direct=`` (D69)."""
        return self._supports_direct

    @property
    def mode(self) -> str:
        """``'direct'`` when the plan has a direct boot, else ``'full'``."""
        return 'full' if self.direct_boot is None else 'direct'

    @property
    def direct_boot(self) -> Any:
        """The plan's `pyqemu.construct.DirectBootPlan`, or None."""
        return self._construction.plan.direct_boot

    @property
    def targets(self) -> Dict[str, FirmwareTarget]:
        """The load targets by name (a copy)."""
        return dict(self._targets)

    @property
    def chardevs(self) -> Dict[str, Any]:
        """The chardevs the board made, by role (a copy)."""
        return dict(self._chardevs)

    @property
    def devices(self) -> Dict[str, Any]:
        """The live device instances by IR id (a copy)."""
        return dict(self._construction.devices)

    def target(self, name: str) -> FirmwareTarget:
        """The target ``name``; ValueError naming the ones there."""
        if name not in self._targets:
            raise ValueError(f'{self._name}: no load target {name!r} (has '
                             f'{", ".join(self._targets) or "none"})')
        return self._targets[name]

    def load(self, target: str, path: Any, *, format: str,
             address: Optional[int] = None, offset: int = 0,
             size: Optional[int] = None, load_address_offset: int = 0,
             partition: Optional[str] = None) -> Loaded:
        # pylint: disable=redefined-builtin,too-many-arguments
        """`FirmwareTarget.load` of the target named ``target``."""
        return self.target(target).load(
            path, format=format, address=address, offset=offset, size=size,
            load_address_offset=load_address_offset, partition=partition)

    def load_all(self, loads: Iterable[Any]) -> tuple:
        """Each `FirmwareLoad` (or mapping of its fields) of ``loads``
        through `load`, in order; their `Loaded` records."""
        out = []
        for spec in loads:
            spec = FirmwareLoad.from_value(spec)
            out.append(self.load(spec.target, spec.path, **spec.kwargs()))
        return tuple(out)

    def __repr__(self) -> str:
        return f'<{type(self).__name__} {self._name} {self.mode}>'
