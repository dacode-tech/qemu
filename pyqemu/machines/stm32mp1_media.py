# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp1_media: the STM32MP1 SD-card boot media layout
(E11 W5, U444; D22, D74, D79, D81).

`sdcard_layout` derives the `pyqemu.media.MediaLayout` of an ST
OpenSTLinux SD card from the pinned FlashLayout TSV of a ``firmware``
catalogue entry (by default ``stm32mp1-openstlinux``, member
``flashlayout``: ``FlashLayout_sdcard_stm32mp157c-dk2-optee.tsv``, the
STM32MP157C-DK2 OP-TEE SD card) and the pinned members its rows name;
`pyqemu.media.generate_media` turns it into the qcow2 image through the
in-house image API (D86: QEMU's block layer in the machine process) and
the DK2's SD card serves it (`pyqemu.machines.stm32mp157c_dk2`
``build(sdcard=...)``, ``generate_sdcard``).  The layout itself is pure
Python; nothing is invented here: every offset comes from the TSV and
every value below from a pinned input (D86, which supersedes D85 and
keeps its rules: the ST script cited by in-archive path and sha256,
UUIDv5 GUIDs, the 14338 MiB default, the unpinned-member error).

Layout source
-------------

The rules are those of ST's ``create_sdcard_from_flashlayout.sh`` of the
same pinned archive (`ST_SCRIPT`: path and sha256 inside the archive
pinned by the catalogue entry, MIT-licensed; read for its rules and
constants, no code taken), which is how ST turns this TSV into an SD-card
image (``sgdisk -og -a 1``, then one ``sgdisk -n`` per row, then ``dd``):

- rows whose ``Opt`` is ``P``, ``E``, ``PD``, ``DP``, ``PE`` or ``PED``
  are read (``-`` rows, the USB programmer's boot stages, are not); a
  last row named ``empty`` only bounds the one before it;
- each read row on ``mmc0`` (the SD card) is a GPT partition, in TSV
  order, from its ``Offset`` to the next read row's offset (the last one
  to the end of the usable space);
- rows with ``Opt`` ``P``, ``PD``, ``DP``, ``PE`` or ``PED`` and a
  ``Binary`` are filled with it from the partition start; ``E`` rows and
  ``none`` binaries stay empty (gaps);
- the GPT type comes from the row ``Type`` (`TYPE_GUIDS`, ``sgdisk``
  codes 8301 and 8300 resolved to their GUIDs), the unique GUID from
  the partition name (`PART_GUIDS`; ``fip-a*``/``fip-b*`` by name
  prefix whatever the type, as the script does), and ``boot``/
  ``bootfs`` get the legacy-BIOS-bootable attribute (bit 2);
- the card is `DEFAULT_SDCARD_MIB` MiB (the script's ``SDCARD_SIZE``
  default), or more when the script's size rule
  (`flashlayout_min_mib`) asks for more.

Deviations, documented: the GUIDs the script leaves to ``sgdisk``'s
random choice (the disk GUID and the partitions not in `PART_GUIDS`:
``fsbl1``, ``fsbl2``, ``u-boot-env``, ``shrink`` on the DK2) are derived
from the layout and partition names (`pyqemu.media.derived_guid`), so
the image is reproducible; a row's binary must be a pinned member of the
entry (the script warns and leaves the partition empty), resolved from
the TSV's directory and up to three parents, as the script searches; the
``--force-rootfs`` resizing is not offered.  The FIP partitions are
cross-checked against the pinned FWU metadata member (`fwu_metadata`):
its image type GUID and per-bank image GUIDs must be the ``FIP`` type
and the ``fip-a``/``fip-b`` unique GUIDs, which is how TF-A finds the
FIP to boot.

For the pinned DK2 OP-TEE TSV this gives 12 partitions: ``fsbl1``
0x4400 and ``fsbl2`` 0x44400 (TF-A), ``metadata1``/``metadata2``
0x84400/0xC4400, ``fip-a`` 0x104400 (FIP), ``fip-b`` 0x504400 and
``u-boot-env`` 0x904400 (empty), ``bootfs`` 0x984400, ``vendorfs``
0x4984400, ``rootfs`` 0x14384400, ``userfs`` 0x214384400 (ext4
images) and ``shrink`` 0x314384400 (empty, to the end), on a
14338 MiB card; everything else is unallocated.
"""

import uuid
import zlib
from dataclasses import dataclass

from ..catalogue import CatalogueEntry, InputCache
from ..ir import SchemaError
from ..media import (SECTOR_SIZE, GPT_BACKUP_SECTORS, MediaLayout,
                     MemberSource, Partition)

__all__ = ('CATALOGUE_ID', 'FLASHLAYOUT_ROLE', 'METADATA_ROLE',
           'LAYOUT_VERSION', 'SDCARD_TOKEN', 'ST_SCRIPT',
           'DEFAULT_SDCARD_MIB', 'TYPE_GUIDS', 'PART_GUIDS',
           'BOOTABLE_NAMES', 'FlashLayoutRow', 'FwuMetadata',
           'parse_flashlayout', 'flashlayout_min_mib', 'fwu_metadata',
           'check_sdcard_size', 'SDSC_MAX',
           'layout_from_flashlayout', 'sdcard_layout')

CATALOGUE_ID = 'stm32mp1-openstlinux'
FLASHLAYOUT_ROLE = 'flashlayout'
METADATA_ROLE = 'metadata'
#: the version of these derivation rules (part of the manifest key)
LAYOUT_VERSION = 'st-flashlayout-sdcard/1'
#: the TSV ``IP`` of the SD card
SDCARD_TOKEN = 'mmc0'
#: ST's SD-card script in the pinned archive (path, sha256): the source
#: of the rules and the constants below
ST_SCRIPT = ('stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06/'
             'images/stm32mp1/scripts/create_sdcard_from_flashlayout.sh',
             'ac4e95feb66de018a3f8a36f4b89b9e6'
             '679380024a53ee12ef7baf04005e8279')
#: the script's default card size (``SDCARD_SIZE``), MiB
DEFAULT_SDCARD_MIB = 14338
_MIB = 1 << 20
#: QEMU's SDSC limit (hw/sd/sd.c SDSC_MAX_CAPACITY)
SDSC_MAX = 2 << 30
_GIB = 1 << 30
_READ = ('P', 'E', 'PD', 'DP', 'PE', 'PED')
_FILLED = ('P', 'PD', 'DP', 'PE', 'PED')
_LINUX_FS = '0fc63daf-8483-4772-8e79-3d69d8477de4'
#: GPT type GUID by TSV ``Type`` (``sgdisk`` 8301 "Linux reserved" for
#: Binary, 8300 "Linux filesystem" for System/FileSystem, ef00 ESP;
#: FIP, FWU_MDATA and ENV the script's own GUIDs)
TYPE_GUIDS = {
    'Binary': '8da63339-0007-60c0-c436-083ac8230908',
    'FIP': '19d5df83-11b0-457b-be2c-7559c13142a5',
    'FWU_MDATA': '8a7a84a0-8387-40f6-ab41-a8b9a5a60d23',
    'System': _LINUX_FS,
    'FileSystem': _LINUX_FS,
    'ESP': 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b',
    'ENV': '3de21764-95bd-54bd-a5c3-4abe786f38a8',
}
_BOOTFS = 'c9b01b31-b604-4c2a-95b4-e23ab45fd0c5'
_VENDORFS = '8abdaae5-d940-463a-8326-a2c6af788fe6'
_ROOTFS = 'e91c4e10-16e6-4c0e-bd0e-77becf4a3582'
_USERFS = '2d750516-056c-4fae-9d73-f3141f1cffb4'
#: unique partition GUID by partition name (the script's PARTUUIDs)
PART_GUIDS = {
    'boot': _BOOTFS, 'bootfs': _BOOTFS,
    'bootfs-a': _BOOTFS, 'bootfs_a': _BOOTFS,
    'bootfs-b': '67a73cea-322c-42c0-b477-6ef0039fefed',
    'bootfs_b': '67a73cea-322c-42c0-b477-6ef0039fefed',
    'vendorfs': _VENDORFS, 'vendorfs-a': _VENDORFS,
    'vendorfs_a': _VENDORFS,
    'vendorfs-b': 'd168dbce-65f3-423c-86af-a11528890b30',
    'vendorfs_b': 'd168dbce-65f3-423c-86af-a11528890b30',
    'rootfs': _ROOTFS, 'rootfs-a': _ROOTFS, 'rootfs_a': _ROOTFS,
    'rootfs-b': '360db83f-c038-4e10-ae79-1dce8846d2f0',
    'rootfs_b': '360db83f-c038-4e10-ae79-1dce8846d2f0',
    'userfs': _USERFS, 'userfs-a': _USERFS, 'userfs_a': _USERFS,
    'userfs-b': '7e036063-979d-4000-949d-33ab3e987de0',
    'userfs_b': '7e036063-979d-4000-949d-33ab3e987de0',
    'metadata1': '5f91c128-e120-48d7-bb64-9fa9aed4c7e3',
    'metadata2': 'f469f981-5985-4206-8fb3-839956035a65',
}
_FIP_A = '4fd84c93-54ef-463f-a7ef-ae25ff887087'
_FIP_B = '09c54952-d5bf-45af-acee-335303766fb3'
#: partitions with the legacy-BIOS-bootable attribute (bit 2)
BOOTABLE_NAMES = ('boot', 'bootfs')


@dataclass(frozen=True)
class FlashLayoutRow:
    """One TSV row: ``Opt``, ``Id``, ``Name``, ``Type``, ``IP``,
    ``Offset`` (bytes) and ``Binary`` (None for ``none``)."""

    opt: str
    id: str
    name: str
    type: str
    ip: str
    offset: int
    binary: str | None


@dataclass(frozen=True)
class FwuMetadata:
    """
    The FWU metadata (Arm PSA firmware update, version 2) fields the
    FIP cross-check uses: ``image_types`` (one type GUID per image) and
    ``bank_images`` (per image, the image GUID of each bank).
    """

    version: int
    active_index: int
    image_types: tuple[str, ...]
    bank_images: tuple[tuple[str, ...], ...]


def parse_flashlayout(text: str) -> tuple[FlashLayoutRow, ...]:
    """
    The rows of a FlashLayout TSV (``#`` lines and blank lines skipped;
    at least the seven columns ``Opt Id Name Type IP Offset Binary``,
    tab-separated).  `SchemaError` for a short row or an offset that is
    not an integer.
    """
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        cols = line.split('\t')
        if len(cols) < 7:
            raise SchemaError(f'line {n}: {len(cols)} columns, expected at '
                              'least 7', at=f'flashlayout:{n}')
        try:
            offset = int(cols[5], 0)
        except ValueError as e:
            raise SchemaError(f'line {n}: offset {cols[5]!r} is not an '
                              'integer', at=f'flashlayout:{n}') from e
        binary = cols[6].strip()
        rows.append(FlashLayoutRow(cols[0].strip(), cols[1].strip(),
                                   cols[2].strip(), cols[3].strip(),
                                   cols[4].strip(), offset,
                                   None if binary in ('', 'none')
                                   else binary))
    return tuple(rows)


def _read_rows(rows: tuple) -> tuple:
    """The script's read rows: selected, a last ``empty`` row dropped."""
    read = [r for r in rows if r.opt in _READ]
    if read and read[-1].name == 'empty':
        read.pop()
    return tuple(read)


def _is_b(name: str) -> bool:
    return name.endswith(('-b', '_b'))


def flashlayout_min_mib(rows: tuple, member_size) -> int:
    """
    The card size, MiB, the script's size rule asks for: the last read
    row's offset plus its image size (a ``none`` binary counts 512 MiB,
    or the previous partition's size for an A/B ``-b`` row), rounded up
    to a whole GiB with at least 512 MiB to spare.  ``member_size``
    maps a binary to its size.
    """
    read = _read_rows(rows)
    if not read:
        raise SchemaError('the flash layout has no partition',
                          at='flashlayout')
    last = read[-1]
    if last.binary is None:
        if _is_b(last.name) and len(read) > 1:
            image = last.offset - read[-2].offset
        else:
            image = 512 * _MIB
    else:
        image = member_size(last.binary)
    size = last.offset + image
    mib = (size + _GIB) // _GIB * 1024
    if mib * _MIB - size < 512 * _MIB:
        mib = (size + _GIB + 512 * _MIB) // _GIB * 1024
    return mib


def check_sdcard_size(size: int) -> None:
    """
    `SchemaError` unless ``size`` is a card size QEMU's ``sd-card``
    accepts (``hw/sd/sd.c``): a power of 2 up to 2 GiB (SDSC), a
    multiple of 512 KiB above it (SDHC/SDXC).
    """
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise SchemaError(f'sd-card size {size!r} is not a positive int',
                          at='size')
    if size <= SDSC_MAX:
        if size & (size - 1):
            raise SchemaError(f'sd-card size {size:#x} up to 2 GiB must be '
                              'a power of 2', at='size')
    elif size % (512 << 10):
        raise SchemaError(f'sd-card size {size:#x} above 2 GiB must be a '
                          'multiple of 512 KiB', at='size')


def _guid_le(data: bytes) -> str:
    return str(uuid.UUID(bytes_le=bytes(data)))


def fwu_metadata(data: bytes) -> FwuMetadata:
    """
    Parse FWU metadata version 2 (``metadata.bin``: CRC32 of the rest,
    version, active and previous index, size, descriptor offset, bank
    states, then the descriptor: banks, images, entry sizes, and per
    image its type and location GUIDs and per bank its image GUID).
    `SchemaError` for another version, a bad CRC or a truncated blob.
    """
    at = 'fwu-metadata'
    if len(data) < 32:
        raise SchemaError('FWU metadata shorter than its header', at=at)
    crc, version, active = (int.from_bytes(data[i:i + 4], 'little')
                            for i in (0, 4, 8))
    if version != 2:
        raise SchemaError(f'FWU metadata version {version} (only 2 is '
                          'read)', at=at)
    size = int.from_bytes(data[16:20], 'little')
    desc = int.from_bytes(data[20:22], 'little')
    if size > len(data) or desc + 8 > size:
        raise SchemaError('FWU metadata size or descriptor offset out of '
                          'range', at=at)
    if zlib.crc32(data[4:size]) != crc:
        raise SchemaError('FWU metadata CRC32 mismatch', at=at)
    banks = data[desc]
    images = int.from_bytes(data[desc + 2:desc + 4], 'little')
    img_size = int.from_bytes(data[desc + 4:desc + 6], 'little')
    bank_size = int.from_bytes(data[desc + 6:desc + 8], 'little')
    if bank_size < 16 or img_size < 32 + banks * bank_size or \
            desc + 8 + images * img_size > size:
        raise SchemaError('FWU metadata descriptor out of range', at=at)
    types, bank_images = [], []
    for i in range(images):
        e = desc + 8 + i * img_size
        types.append(_guid_le(data[e:e + 16]))
        bank_images.append(tuple(
            _guid_le(data[e + 32 + b * bank_size:e + 48 + b * bank_size])
            for b in range(banks)))
    return FwuMetadata(version, active, tuple(types), tuple(bank_images))


def _member_of(entry: CatalogueEntry, flashlayout_path: str,
               binary: str) -> str:
    """The role of the pinned member a TSV ``Binary`` names."""
    by_path = {m.path: m.role for m in entry.members}
    base = flashlayout_path.rsplit('/', 1)[0] if '/' in flashlayout_path \
        else ''
    parts = [p for p in base.split('/') if p]
    for up in range(4):
        if up > len(parts):
            break
        cand = '/'.join(parts[:len(parts) - up] + [binary])
        if cand in by_path:
            return by_path[cand]
    raise SchemaError(f'{entry.id}: the flash layout binary {binary!r} is '
                      'not a pinned member (searched from the TSV '
                      'directory and three parents)', at=binary)


def layout_from_flashlayout(text: str, entry: CatalogueEntry, *,
                            flashlayout: str = FLASHLAYOUT_ROLE,
                            name: str | None = None,
                            size: int | None = None,
                            metadata: bytes | None = None
                            ) -> MediaLayout:
    """
    The `MediaLayout` of the SD card the FlashLayout TSV ``text``
    describes, its binaries resolved to the pinned members of the
    ``firmware`` catalogue ``entry`` (module doc); pure, no member read.
    ``flashlayout`` is the TSV's member role (cited in the layout
    inputs, with ``metadata``'s when the FIP is cross-checked).
    ``name`` names the image (default: the TSV basename without
    ``.tsv``, lower-cased); ``size`` overrides the card size in bytes
    (default `DEFAULT_SDCARD_MIB` MiB or the script's larger minimum);
    it must be a size QEMU's ``sd-card`` accepts (`check_sdcard_size`).
    ``metadata``, the FWU metadata bytes of the member the layout
    writes to its ``FWU_MDATA`` partitions, cross-checks the FIP
    partitions (`fwu_metadata`); it is required when there is one.
    `SchemaError` for a malformed TSV, an unknown ``Type``, a binary
    that is not pinned, a FIP/metadata mismatch or a card size
    ``sd-card`` refuses.
    """
    tsv = entry.member(flashlayout)
    rows = parse_flashlayout(text)
    read = _read_rows(rows)

    def member_size(binary: str) -> int:
        return entry.member(_member_of(entry, tsv.path, binary)).size

    if size is None:
        size = max(DEFAULT_SDCARD_MIB, flashlayout_min_mib(rows,
                                                           member_size)) \
            * _MIB
    check_sdcard_size(size)
    if name is None:
        name = tsv.name.rsplit('.', 1)[0].lower().removeprefix('flashlayout_')
    lbas = size // SECTOR_SIZE
    end = (lbas - GPT_BACKUP_SECTORS) * SECTOR_SIZE
    on_card = [i for i, r in enumerate(read) if r.ip == SDCARD_TOKEN]
    parts = []
    meta_src = None
    for k, i in enumerate(on_card):
        r = read[i]
        if r.type not in TYPE_GUIDS:
            raise SchemaError(f'invalid partition type {r.type!r} for '
                              f'{r.name}', at=r.name)
        if k != len(on_card) - 1:
            stop = read[i + 1].offset if i + 1 < len(read) else end
        elif _is_b(r.name) and i > 0:
            stop = r.offset + (r.offset - read[i - 1].offset)
        else:
            stop = end
        src = None
        if r.opt in _FILLED and r.binary is not None:
            src = MemberSource(entry.id, _member_of(entry, tsv.path,
                                                    r.binary))
            if r.type == 'FWU_MDATA':
                meta_src = src
        guid = PART_GUIDS.get(r.name)
        # as the script: the fip-a*/fip-b* PARTUUIDs go by name, whatever
        # the row's Type (the FWU cross-check covers FIP-type rows)
        if r.name.startswith('fip-a'):
            guid = _FIP_A
        elif r.name.startswith('fip-b'):
            guid = _FIP_B
        parts.append(Partition(
            r.name, r.offset, stop - r.offset, source=src,
            type_guid=TYPE_GUIDS[r.type], guid=guid,
            attributes=4 if r.name in BOOTABLE_NAMES else 0))
    inputs = (MemberSource(entry.id, tsv.role),)
    fips = [p for p in parts if p.type_guid == TYPE_GUIDS['FIP']]
    if fips:
        if meta_src is None or metadata is None:
            raise SchemaError('a FIP partition needs the FWU metadata to '
                              'cross-check it (metadata=)', at='fip')
        _check_fip(fwu_metadata(metadata), fips)
        inputs += (meta_src,)
    return MediaLayout(
        name=name, version=LAYOUT_VERSION, size=size,
        partitions=tuple(parts), table='gpt', inputs=inputs,
        origin=(f'{entry.id}:{tsv.path} by the rules of {ST_SCRIPT[0]} '
                f'(sha256 {ST_SCRIPT[1]})'))


def _check_fip(meta: FwuMetadata, fips: list) -> None:
    for p in fips:
        bank = 1 if p.name.startswith('fip-b') else 0
        ok = any(t == p.type_guid and bank < len(b) and b[bank] == p.guid
                 for t, b in zip(meta.image_types, meta.bank_images))
        if not ok:
            raise SchemaError(f'{p.name}: type {p.type_guid} and GUID '
                              f'{p.guid} are not image bank {bank} of the '
                              'FWU metadata', at=p.name)


def sdcard_layout(cache: InputCache, *, entry: str = CATALOGUE_ID,
                  flashlayout: str = FLASHLAYOUT_ROLE,
                  name: str | None = None, size: int | None = None,
                  local=None) -> MediaLayout:
    """
    `layout_from_flashlayout` of the pinned FlashLayout member
    ``flashlayout`` of catalogue ``entry`` (default: the DK2 OP-TEE SD
    card of ``stm32mp1-openstlinux``), read through ``cache``
    (`pyqemu.catalogue.InputCache.member_bytes`; ``local`` a local copy
    of the archive), with the FWU metadata member the layout writes for
    the FIP cross-check.  Feed it to `pyqemu.media.generate_media`.
    """
    e = cache.catalogue.get(entry)
    text = cache.member_bytes(e, flashlayout, local=local)[1].decode()
    rows = _read_rows(parse_flashlayout(text))
    meta = None
    tsv = e.member(flashlayout)
    for r in rows:
        if r.ip == SDCARD_TOKEN and r.type == 'FWU_MDATA' and \
                r.opt in _FILLED and r.binary is not None:
            role = _member_of(e, tsv.path, r.binary)
            meta = cache.member_bytes(e, role, local=local)[1]
            break
    return layout_from_flashlayout(text, e, flashlayout=flashlayout,
                                   name=name, size=size, metadata=meta)
