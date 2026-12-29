# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.media: generated SD/eMMC boot media (D81, D86; U444).

A target script describes the media as a `MediaLayout`: its size, an
optional GPT partition table and its `Partition` entries, each at a
fixed offset, filled from a pinned catalogue member (`MemberSource`, an
entry id and a member role of a ``firmware`` catalogue entry, D22) or
left empty.  Whatever no source fills is a gap: it is never written, so
it stays an unallocated qcow2 cluster and reads as zeroes.
`generate_media` turns the layout into a qcow2 image through the
in-house image API (D86) and writes a manifest beside it; a
`pyqemu.board.Machine.add_drive` serves it to a device's ``drive``
property.  Board files supply layouts for their media (the
STM32MP157C-DK2 OP-TEE SD card is
`pyqemu.machines.stm32mp1_media.sdcard_layout`).

Where it runs
-------------

The layout, the GPT bytes, the manifest and the reuse check
(`check_media`) are pure Python: nothing imports the extension.
Writing an image needs QEMU's block layer, which is live in a machine
process: `generate_media` and `create_overlay` take a
`pyqemu.board.Machine` (``images``) inside its construction hook, before
``add_drive`` opens the media (what ``stm32mp157c_dk2.build(sdcard=
{'generate': ...})`` does, in a `Machine.local` or a `Machine.spawn`
child alike), or a ready machine that is not running.  No external
tool runs.

Image creation (D86)
--------------------

`pyqemu.board.Machine.create_image` creates an empty qcow2 of the
layout's size with `CLUSTER_SIZE` clusters (``bdrv_img_create()`` with
an explicit ``cluster_size``: no cluster allocated) under a temporary
name, `pyqemu.board.Machine.open_image` opens it through
QEMU's qcow2 driver, the GPT regions (`gpt_regions`) and each source's
bytes are written at their offsets, one 64 KiB qcow2 cluster at a time
skipping the all-zero ones (a zero run in a member stays unallocated
too, as the gaps), then the image is flushed, closed and renamed into
place.  The same inputs give the same image bytes (one writer, in
order, no time stamp).

Manifest and regeneration
-------------------------

``<name>.manifest.json`` next to ``<name>.qcow2`` records the layout
(every partition, its source's catalogue entry, role, archive path,
pinned sha256 and size), the layout's own inputs (`MediaLayout.inputs`,
e.g. the flash layout a board derived it from), `GENERATOR_VERSION`,
`MANIFEST_VERSION` and the image format; ``key`` is the sha256 of that
content in canonical JSON (`manifest`).  `generate_media` compares it
with the existing manifest (`check_media`): the same key and an
existing image reuse the image as it is, guest writes included; a
different key (a member pin, the layout or its version, the generator
version), a missing or unreadable manifest or image, or
``regenerate=True`` generates it again from the members, discarding
the guest's writes.  The image is never hashed: guest writes change it
by design (D81).  Generation holds an exclusive lock on ``<name>.lock``
in the media directory, writes the new image under a temporary name,
removes the old manifest, renames the image into place and then writes
the manifest, so an interrupted run leaves no manifest that matches a
partial image.

Persistence (D81): guest writes persist in the working image by default.
A fresh run (writes discarded at close, the image untouched) is
``Machine.add_drive(..., snapshot=True)``; a persistent overlay of
one's own is `create_overlay`.

Location: by default ``<user state>/media/<layout name>/``
(`default_media_dir`, beside the input cache of `pyqemu.catalogue`), or
the caller's ``directory`` (a test's temporary directory); never inside
the QEMU source tree (`ProvenanceError`), and never committed (D22).
"""

import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
import uuid
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

from .catalogue import InputCache, qemu_source_root, user_state_root
from .ir import ProvenanceError, SchemaError

__all__ = ('GENERATOR_VERSION', 'MANIFEST_VERSION', 'SECTOR_SIZE',
           'GPT_ENTRIES', 'GPT_ENTRY_SIZE', 'GPT_HEADER_SECTORS',
           'CLUSTER_SIZE', 'MediaError', 'MemberSource', 'Partition',
           'MediaLayout', 'MediaImage', 'validate_layout', 'gpt_regions',
           'media_gaps', 'manifest', 'default_media_dir', 'check_media',
           'generate_media', 'create_overlay', 'derived_guid')

#: bumped when the generator writes different bytes for the same layout
GENERATOR_VERSION = 1
#: the manifest's own format
MANIFEST_VERSION = 1
SECTOR_SIZE = 512
#: the GPT shape of sgdisk/UEFI defaults: 128 entries of 128 bytes
GPT_ENTRIES = 128
GPT_ENTRY_SIZE = 128
#: protective MBR, GPT header and the entry array: LBA 0..33
GPT_HEADER_SECTORS = 2 + GPT_ENTRIES * GPT_ENTRY_SIZE // SECTOR_SIZE
#: the backup entry array and header at the end: 33 sectors
GPT_BACKUP_SECTORS = 1 + GPT_ENTRIES * GPT_ENTRY_SIZE // SECTOR_SIZE
_GPT_NAME_CHARS = 36
_CHUNK = 4 << 20
#: the qcow2 cluster size generated media are created with (passed
#: explicitly as the cluster_size creation option, QEMU's default too):
#: the allocation granularity of the zero-cluster skipping
CLUSTER_SIZE = 64 << 10
_GUID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL,
                             'https://www.qemu.org/pyqemu/media')


class MediaError(Exception):
    """An overlay target exists, or ``images`` is not a machine."""


@dataclass(frozen=True)
class MemberSource:
    """The pinned member ``role`` of the ``firmware`` catalogue ``entry``."""

    entry: str
    role: str


@dataclass(frozen=True)
class Partition:
    """
    One region of the media: ``size`` bytes at ``offset`` (both whole
    sectors), filled from ``source`` from its start (the rest of the
    region, and the whole region without a source, is a gap).  With a
    GPT (`MediaLayout.table`), a region with a ``type_guid`` is a table
    entry, in layout order: ``guid`` its unique GUID (None: derived from
    the layout and partition names, `derived_guid`), ``attributes`` its
    64-bit attribute field (bit 2: legacy BIOS bootable), ``name`` its
    GPT name (at most 36 UTF-16 code units).  A region without a
    ``type_guid`` is raw data outside the table.
    """

    name: str
    offset: int
    size: int
    source: MemberSource | None = None
    type_guid: str | None = None
    guid: str | None = None
    attributes: int = 0


@dataclass(frozen=True)
class MediaLayout:
    """
    The media of a target script: ``size`` bytes (whole sectors), its
    partition table (``'gpt'`` or ``'none'``), ``disk_guid`` (GPT; None:
    derived), the `Partition` regions, ``version`` (the layout's own
    version, part of the manifest key; bump it when the layout rules
    change) and ``inputs``, the pinned members the layout itself was
    derived from (cited in the manifest, part of its key).  ``name``
    names the image files (``<name>.qcow2``): a letter or digit, then
    letters, digits, ``.``, ``_``, ``-``.  ``origin`` says in prose where
    the offsets come from (recorded in the manifest).
    """

    name: str
    version: str
    size: int
    partitions: tuple[Partition, ...]
    table: str = 'gpt'
    disk_guid: str | None = None
    inputs: tuple[MemberSource, ...] = ()
    origin: str = ''


@dataclass(frozen=True)
class MediaImage:
    """
    A generated media image: ``path`` (the qcow2), ``manifest_path``,
    ``format`` (``'qcow2'``), ``size`` (its virtual size, the layout's),
    ``key`` (the manifest key), ``regenerated`` (this call wrote it; else
    the existing image was reused, guest writes included) and the
    ``layout``.  Open it with ``Machine.add_drive(name, image.path,
    format=image.format)``.
    """

    path: Path
    manifest_path: Path
    format: str
    size: int
    key: str
    regenerated: bool
    layout: MediaLayout


# --- layout ------------------------------------------------------------------

def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _guid(value: str, at: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (TypeError, ValueError, AttributeError) as e:
        raise SchemaError(f'{value!r} is not a GUID', at=at) from e


def derived_guid(layout_name: str, what: str) -> uuid.UUID:
    """
    The deterministic GUID the generator gives ``what`` (a partition
    name, or ``'disk'``) of layout ``layout_name`` when the layout has
    none: a name-based (version 5) UUID, so the same layout gives the
    same table bytes (a partitioning tool would draw random ones).
    """
    return uuid.uuid5(_GUID_NAMESPACE, f'{layout_name}\0{what}')


def _check_name(name: Any, at: str) -> None:
    if not isinstance(name, str) or not name or len(name) > 64 or \
            not (name[0].isascii() and name[0].isalnum()) or \
            not all(c.isascii() and (c.isalnum() or c in '._-')
                    for c in name):
        raise SchemaError(f'media name {name!r} must be a letter or digit, '
                          'then letters, digits, ".", "_" or "-" (at most '
                          '64)', at=at)


def _pins(layout: MediaLayout, catalogue: Any) -> dict:
    """MemberSource -> ArchiveMember of the catalogue, checked."""
    out = {}
    for src in tuple(p.source for p in layout.partitions
                     if p.source is not None) + tuple(layout.inputs):
        if not isinstance(src, MemberSource) or \
                not isinstance(src.entry, str) or \
                not isinstance(src.role, str):
            raise SchemaError('a source is a MemberSource of str entry '
                              'and role', at=f'media.{layout.name}')
        at = f'{layout.name}:{src.entry}:{src.role}'
        try:
            entry = catalogue.get(src.entry)
        except (KeyError, ProvenanceError) as e:
            raise ProvenanceError(f'{src.entry}: no such catalogue entry',
                                  at=at) from e
        if entry.kind != 'firmware':
            raise ProvenanceError(f'{src.entry}: a {entry.kind} input has '
                                  'no archive members', at=at)
        try:
            out[src] = entry.member(src.role)
        except (KeyError, ProvenanceError) as e:
            raise ProvenanceError(f'{src.entry}: no pinned member '
                                  f'{src.role!r}', at=at) from e
    return out


def validate_layout(layout: MediaLayout, catalogue: Any) -> dict:
    """
    Check ``layout`` against the catalogue (no member is read):
    `SchemaError` for a malformed name, version, size, table, GUID or
    partition (a field of the wrong type, an offset or size that is not
    a whole number of sectors, a region outside the media or over the
    GPT's own sectors, two regions that overlap, a duplicate name, a
    GPT name too long, a source larger than its region, a ``guid`` or
    ``attributes`` without a ``type_guid``); `ProvenanceError` for a
    source or input that is not a pinned ``firmware`` member.  Returns
    the pinned `pyqemu.catalogue.ArchiveMember` of each source/input.
    """
    if not isinstance(layout, MediaLayout):
        raise SchemaError('a layout is a MediaLayout', at='media')
    at = f'media.{layout.name}'
    _check_name(layout.name, at)
    if not isinstance(layout.version, str) or not layout.version:
        raise SchemaError('version must be a non-empty str', at=at)
    if not isinstance(layout.origin, str):
        raise SchemaError('origin must be a str', at=at)
    if layout.table not in ('gpt', 'none'):
        raise SchemaError(f'table {layout.table!r} is not "gpt" or "none"',
                          at=at)
    if not _is_int(layout.size) or layout.size <= 0 or \
            layout.size % SECTOR_SIZE:
        raise SchemaError(f'size {layout.size!r} is not a positive whole '
                          f'number of {SECTOR_SIZE}-byte sectors', at=at)
    if not isinstance(layout.partitions, tuple) or \
            not isinstance(layout.inputs, tuple):
        raise SchemaError('partitions and inputs must be tuples', at=at)
    gpt = layout.table == 'gpt'
    low, high = 0, layout.size
    if gpt:
        if layout.disk_guid is not None:
            _guid(layout.disk_guid, f'{at}.disk_guid')
        low = GPT_HEADER_SECTORS * SECTOR_SIZE
        high = layout.size - GPT_BACKUP_SECTORS * SECTOR_SIZE
        if high <= low:
            raise SchemaError('the media is too small for a GPT', at=at)
    elif layout.disk_guid is not None:
        raise SchemaError('disk_guid needs a GPT', at=at)
    if not all(isinstance(p, Partition) for p in layout.partitions):
        raise SchemaError('a partition is a Partition', at=at)
    pins = _pins(layout, catalogue)
    names = set()
    entries = 0
    spans = []
    for p in layout.partitions:
        pat = f'{at}.{p.name}'
        if not isinstance(p.name, str) or not p.name or '\0' in p.name:
            raise SchemaError('a partition name is a non-empty str', at=pat)
        if p.name in names:
            raise SchemaError(f'partition {p.name!r} appears twice', at=pat)
        names.add(p.name)
        for what, v in (('offset', p.offset), ('size', p.size)):
            if not _is_int(v) or v < 0 or v % SECTOR_SIZE:
                raise SchemaError(f'{what} {v!r} is not a whole number of '
                                  f'{SECTOR_SIZE}-byte sectors', at=pat)
        if p.size == 0:
            raise SchemaError('a partition is not empty', at=pat)
        if not _is_int(p.attributes) or not 0 <= p.attributes < 1 << 64:
            raise SchemaError('attributes must be a 64-bit int', at=pat)
        if p.type_guid is None:
            if p.guid is not None or p.attributes:
                raise SchemaError('guid and attributes need a type_guid (a '
                                  'GPT entry)', at=pat)
            lo, hi = (0, layout.size)
        else:
            if not gpt:
                raise SchemaError('a type_guid needs a GPT', at=pat)
            _guid(p.type_guid, f'{pat}.type_guid')
            if p.guid is not None:
                _guid(p.guid, f'{pat}.guid')
            if len(p.name.encode('utf-16-le')) > 2 * _GPT_NAME_CHARS:
                raise SchemaError(f'a GPT name has at most '
                                  f'{_GPT_NAME_CHARS} UTF-16 code units',
                                  at=pat)
            entries += 1
            lo, hi = (low, high)
        if p.offset < lo or p.offset + p.size > hi:
            raise SchemaError(f'[{p.offset:#x}, {p.offset + p.size:#x}) '
                              f'is outside [{lo:#x}, {hi:#x}), the space '
                              'it may use', at=pat)
        if gpt and p.type_guid is None and \
                not (p.offset >= low and p.offset + p.size <= high):
            raise SchemaError('a raw region overlaps the GPT', at=pat)
        if p.source is not None:
            member = pins[p.source]
            if member.size > p.size:
                raise SchemaError(f'source {p.source.entry}:'
                                  f'{p.source.role} ({member.size} bytes) '
                                  f'does not fit in {p.size} bytes',
                                  at=pat)
        spans.append((p.offset, p.offset + p.size, p.name))
    if entries > GPT_ENTRIES:
        raise SchemaError(f'a GPT has at most {GPT_ENTRIES} entries', at=at)
    spans.sort()
    for (_s0, e0, n0), (s1, _e1, n1) in zip(spans, spans[1:]):
        if s1 < e0:
            raise SchemaError(f'partitions {n0!r} and {n1!r} overlap',
                              at=at)
    return pins


def media_gaps(layout: MediaLayout, catalogue: Any
               ) -> tuple[tuple[int, int], ...]:
    """
    The ``(offset, size)`` ranges of the validated ``layout`` no source
    fills and the GPT does not use: they stay unallocated clusters.
    """
    pins = validate_layout(layout, catalogue)
    used = []
    if layout.table == 'gpt':
        used.append((0, GPT_HEADER_SECTORS * SECTOR_SIZE))
        used.append((layout.size - GPT_BACKUP_SECTORS * SECTOR_SIZE,
                     layout.size))
    for p in layout.partitions:
        if p.source is not None and pins[p.source].size:
            used.append((p.offset, p.offset + pins[p.source].size))
    used.sort()
    gaps, pos = [], 0
    for s, e in used:
        if s > pos:
            gaps.append((pos, s - pos))
        pos = max(pos, e)
    if pos < layout.size:
        gaps.append((pos, layout.size - pos))
    return tuple(gaps)


# --- GPT ---------------------------------------------------------------------

def _gpt_header(layout: MediaLayout, disk: uuid.UUID, current: int,
                backup: int, entries_lba: int, entries_crc: int) -> bytes:
    lbas = layout.size // SECTOR_SIZE
    first = GPT_HEADER_SECTORS
    last = lbas - GPT_BACKUP_SECTORS - 1
    fields = [b'EFI PART', (0x00010000).to_bytes(4, 'little'),
              (92).to_bytes(4, 'little'), b'\0' * 4, b'\0' * 4,
              current.to_bytes(8, 'little'), backup.to_bytes(8, 'little'),
              first.to_bytes(8, 'little'), last.to_bytes(8, 'little'),
              disk.bytes_le, entries_lba.to_bytes(8, 'little'),
              GPT_ENTRIES.to_bytes(4, 'little'),
              GPT_ENTRY_SIZE.to_bytes(4, 'little'),
              entries_crc.to_bytes(4, 'little')]
    head = b''.join(fields)
    assert len(head) == 92
    crc = zlib.crc32(head)
    head = head[:16] + crc.to_bytes(4, 'little') + head[20:]
    return head + b'\0' * (SECTOR_SIZE - len(head))


def gpt_regions(layout: MediaLayout) -> tuple[tuple[int, bytes], ...]:
    """
    The GPT of a validated ``layout`` as ``(offset, bytes)`` regions: the
    protective MBR, primary header and entry array at offset 0, the
    backup entry array and header in the last 33 sectors (UEFI 2.x
    layout, 128 entries of 128 bytes: the shape ``sgdisk`` writes);
    entries in layout order, absent GUIDs derived (`derived_guid`).
    Empty for ``table='none'``.
    """
    if layout.table != 'gpt':
        return ()
    lbas = layout.size // SECTOR_SIZE
    disk = uuid.UUID(layout.disk_guid) if layout.disk_guid else \
        derived_guid(layout.name, 'disk')
    array = bytearray(GPT_ENTRIES * GPT_ENTRY_SIZE)
    n = 0
    for p in layout.partitions:
        if p.type_guid is None:
            continue
        guid = uuid.UUID(p.guid) if p.guid else derived_guid(layout.name,
                                                              p.name)
        name = p.name.encode('utf-16-le')
        e = (uuid.UUID(p.type_guid).bytes_le + guid.bytes_le +
             (p.offset // SECTOR_SIZE).to_bytes(8, 'little') +
             ((p.offset + p.size) // SECTOR_SIZE - 1).to_bytes(8, 'little') +
             p.attributes.to_bytes(8, 'little') +
             name + b'\0' * (2 * _GPT_NAME_CHARS - len(name)))
        array[n * GPT_ENTRY_SIZE:(n + 1) * GPT_ENTRY_SIZE] = e
        n += 1
    array = bytes(array)
    crc = zlib.crc32(array)
    # protective MBR: one 0xEE partition over the disk (LBA 1 on)
    mbr = bytearray(SECTOR_SIZE)
    mbr[446:462] = (bytes((0x00, 0x00, 0x02, 0x00, 0xee, 0xff, 0xff,
                           0xff)) + (1).to_bytes(4, 'little') +
                    min(lbas - 1, 0xffffffff).to_bytes(4, 'little'))
    mbr[510:512] = b'\x55\xaa'
    primary = bytes(mbr) + _gpt_header(layout, disk, 1, lbas - 1, 2, crc) \
        + array
    backup_lba = lbas - GPT_BACKUP_SECTORS
    backup = array + _gpt_header(layout, disk, lbas - 1, 1, backup_lba, crc)
    return ((0, primary), (backup_lba * SECTOR_SIZE, backup))


# --- manifest ----------------------------------------------------------------

def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True).encode()


def _pin_record(src: MemberSource, member: Any) -> dict:
    return {'entry': src.entry, 'role': src.role, 'path': member.path,
            'sha256': member.sha256, 'size': member.size}


def manifest(layout: MediaLayout, catalogue: Any,
             image_format: str = 'qcow2') -> dict:
    """
    The manifest of ``layout`` (validated, `validate_layout`): its
    content (format and generator versions, image format, the layout
    with each source's and input's pin) and ``key``, the sha256 of that
    content in canonical JSON.  No member is read: the pins are the
    catalogue's.
    """
    pins = validate_layout(layout, catalogue)
    parts = []
    for p in layout.partitions:
        parts.append({
            'name': p.name, 'offset': p.offset, 'size': p.size,
            'type_guid': p.type_guid, 'guid': p.guid,
            'attributes': p.attributes,
            'source': None if p.source is None
            else _pin_record(p.source, pins[p.source])})
    content = {
        'format': 'pyqemu-media-manifest',
        'manifest_version': MANIFEST_VERSION,
        'generator': 'pyqemu.media',
        'generator_version': GENERATOR_VERSION,
        'image_format': image_format,
        'layout': {
            'name': layout.name, 'version': layout.version,
            'size': layout.size, 'table': layout.table,
            'disk_guid': layout.disk_guid, 'sector_size': SECTOR_SIZE,
            'origin': layout.origin,
            'inputs': [_pin_record(s, pins[s]) for s in layout.inputs],
            'partitions': parts}}
    return dict(content, key=hashlib.sha256(_canonical(content)).hexdigest())


# --- generation --------------------------------------------------------------

def default_media_dir(name: str, env: Mapping[str, str] | None = None
                      ) -> Path:
    """``<user state>/media/<name>`` (`pyqemu.catalogue.user_state_root`)."""
    _check_name(name, 'media')
    return user_state_root(env) / 'media' / name


def _guard_dir(directory: Path) -> Path:
    directory = Path(os.path.abspath(directory))
    root = qemu_source_root()
    if root is not None and \
            directory.resolve().is_relative_to(root.resolve()):
        raise ProvenanceError(f'media directory {directory} is inside the '
                              f'QEMU source tree {root}; generated media '
                              'live outside it (D22, D81)',
                              at=str(directory))
    return directory


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    with open(path, 'a+b') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _read_manifest(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f'.{path.name}.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _check_images(images: Any) -> None:
    if not callable(getattr(images, 'create_image', None)) or \
            not callable(getattr(images, 'open_image', None)):
        raise TypeError('images must be a pyqemu.board.Machine (in its hook '
                        'or ready), whose block layer writes the image')


def _write_sparse(image: Any, offset: int, src: Any) -> None:
    """
    Copy the file object ``src`` to ``image`` at ``offset``, one qcow2
    cluster (`CLUSTER_SIZE`, aligned to the media) at a time, skipping
    all-zero clusters: the image is new, so they stay unallocated.
    """
    zero = bytes(CLUSTER_SIZE)
    pos = offset
    while True:
        buf = src.read(_CHUNK)
        if not buf:
            return
        view = memoryview(buf)
        run_start = None
        k = pos - pos % CLUSTER_SIZE
        end = pos + len(buf)
        while k < end:
            a, b = max(k, pos), min(k + CLUSTER_SIZE, end)
            piece = view[a - pos:b - pos]
            if piece == zero[:b - a]:
                if run_start is not None:
                    image.write(run_start, view[run_start - pos:a - pos])
                    run_start = None
            elif run_start is None:
                run_start = a
            k += CLUSTER_SIZE
        if run_start is not None:
            image.write(run_start, view[run_start - pos:end - pos])
        pos = end


def _populate(images: Any, path: Path, layout: MediaLayout,
              files: dict) -> None:
    """Create the qcow2 at ``path`` and write the GPT and the sources."""
    images.create_image(path, format='qcow2', size=layout.size,
                        cluster_size=CLUSTER_SIZE)
    image = images.open_image(path, format='qcow2')
    try:
        for off, data in gpt_regions(layout):
            image.write(off, data)
        for p in layout.partitions:
            if p.source is None:
                continue
            with open(files[p.source], 'rb') as src:
                _write_sparse(image, p.offset, src)
        image.flush()
    except BaseException:
        # the first error is the one to report, not a failing close
        try:
            image.close()
        except Exception:  # pylint: disable=broad-except
            pass
        raise
    image.close()


def _paths(layout: MediaLayout, directory: Any) -> tuple:
    d = default_media_dir(layout.name) if directory is None \
        else Path(os.fspath(directory))
    d = _guard_dir(d)
    return d, d / f'{layout.name}.qcow2', d / f'{layout.name}.manifest.json'


def check_media(layout: MediaLayout, cache: InputCache, *,
                directory: 'str | os.PathLike | None' = None
                ) -> MediaImage | None:
    """
    The existing image of ``layout`` in ``directory`` (default
    `default_media_dir`) if its manifest has this layout's key and the
    image is there (`generate_media` would reuse it), else None.  Pure
    Python: nothing is written or extracted.  Errors as
    `validate_layout`, `ProvenanceError` for a ``directory`` inside the
    QEMU source tree.
    """
    if not isinstance(cache, InputCache):
        raise TypeError('cache must be a pyqemu.catalogue.InputCache')
    key = manifest(layout, cache.catalogue)['key']
    _d, image, man = _paths(layout, directory)
    have = _read_manifest(man)
    if have is not None and have.get('key') == key and image.is_file():
        return MediaImage(image, man, 'qcow2', layout.size, key, False,
                          layout)
    return None


def generate_media(images: Any, layout: MediaLayout, cache: InputCache, *,
                   directory: 'str | os.PathLike | None' = None,
                   regenerate: bool = False,
                   local: 'Mapping[str, str | os.PathLike] | None' = None
                   ) -> MediaImage:
    """
    The qcow2 image of ``layout`` in ``directory`` (default
    `default_media_dir`): ``<name>.qcow2`` and ``<name>.manifest.json``
    (module doc).  An existing image whose manifest has this layout's
    key is reused unless ``regenerate`` (`check_media`); otherwise the
    sources are extracted from ``cache``
    (`pyqemu.catalogue.InputCache.members`, one archive pass per
    catalogue entry; ``local`` maps an entry id to a local copy of its
    archive) and the image is written again through the in-house image
    API of ``images``, a `pyqemu.board.Machine` in its construction hook
    or ready and not running, discarding what the guest wrote.  Call it
    before ``add_drive`` opens the image: a machine that has the old
    image open keeps it (the new one is renamed over it).

    Errors: `SchemaError`/`ProvenanceError` from `validate_layout`
    before anything is read or written, `ProvenanceError` for a
    ``directory`` inside the QEMU source tree or a member that cannot be
    extracted or fails its pin, the extension's QEMUError when QEMU's
    block layer cannot create or write the image (the old image, if any,
    stays as it was, with no manifest when the failure came after its
    removal began), TypeError for an argument of the wrong type.
    """
    if not isinstance(regenerate, bool):
        raise TypeError('regenerate must be a bool')
    if not isinstance(cache, InputCache):
        raise TypeError('cache must be a pyqemu.catalogue.InputCache')
    _check_images(images)
    want = manifest(layout, cache.catalogue)
    key = want['key']
    d, image, man = _paths(layout, directory)
    d.mkdir(parents=True, exist_ok=True)
    with _locked(d / f'{layout.name}.lock'):
        if not regenerate:
            have = check_media(layout, cache, directory=d)
            if have is not None:
                return have
        by_entry: dict[str, list[MemberSource]] = {}
        for p in layout.partitions:
            if p.source is not None:
                by_entry.setdefault(p.source.entry, []).append(p.source)
        files = {}
        for entry, srcs in by_entry.items():
            loc = None if local is None else local.get(entry)
            got = cache.members(entry, [s.role for s in srcs], local=loc)
            for s, r in zip(srcs, got):
                files[s] = r.path
        fresh = d / f'.{layout.name}.qcow2.tmp'
        try:
            _populate(images, fresh, layout, files)
            # no manifest may match a half-replaced image
            man.unlink(missing_ok=True)
            os.replace(fresh, image)
            _write_atomic(man, json.dumps(want, indent=1, sort_keys=True)
                          + '\n')
        finally:
            fresh.unlink(missing_ok=True)
    return MediaImage(image, man, 'qcow2', layout.size, key, True, layout)


def create_overlay(images: Any, base: 'str | os.PathLike',
                   overlay: 'str | os.PathLike', *,
                   base_format: str = 'qcow2') -> Path:
    """
    A qcow2 ``overlay`` over the image ``base`` through the in-house
    image API of ``images`` (a `pyqemu.board.Machine` in its hook or
    ready; ``Machine.create_image(..., backing=base)``): the guest's
    writes go to the overlay and ``base`` stays as generated, for a
    persistent overlay of one's own (a fresh run is
    ``Machine.add_drive(..., snapshot=True)``).  The overlay records
    ``base``'s absolute path; regenerating ``base`` invalidates it.  It
    is created under a temporary name beside ``overlay`` and hard-linked
    into place, so an existing file is never replaced: `MediaError` if
    there is one; the extension's QEMUError if QEMU cannot open ``base``
    or write the overlay.
    """
    _check_images(images)
    base = Path(os.path.abspath(os.fspath(base)))
    overlay = _guard_dir(Path(os.fspath(overlay)))
    if base_format not in ('qcow2', 'raw'):
        raise ValueError(f'unknown image format {base_format!r}')
    if overlay.exists():
        raise MediaError(f'{overlay} exists')
    fd, tmp = tempfile.mkstemp(prefix=f'.{overlay.name}.',
                               dir=overlay.parent)
    os.close(fd)
    try:
        images.create_image(tmp, format='qcow2', backing=base,
                            backing_format=base_format)
        try:
            os.link(tmp, overlay)
        except FileExistsError as e:
            raise MediaError(f'{overlay} exists') from e
    finally:
        os.unlink(tmp)
    return overlay
