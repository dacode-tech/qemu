#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Generated SD/eMMC boot media (D81, D84, D86; U444): pyqemu.media,
# pyqemu.machines.stm32mp1_media, the in-house image API
# (Machine.create_image/open_image, Image) and Machine.add_drive.
#
# - pure Python: the GPT bytes, layout validation and its errors, the
#   manifest key and check_media, the FWU metadata reader, the ST
#   FlashLayout derivation rules over a synthetic TSV and catalogue
#   entry (and over the pinned DK2 OP-TEE TSV when its members are in
#   the user cache), and the DK2 IR with SDMMC1 as stm32mp1-sdmmc and an
#   sd-card in its slot (over the pinned ST SVD when available);
# - Machine.local in a fresh child per scenario (QEMU's block layer):
#   the image API (create qcow2/raw/overlay, open, read, write, flush,
#   allocation, close, refusals); qcow2 generation from a synthetic
#   tar.gz catalogue entry (only clusters with data allocated, zero runs
#   and gaps unallocated, the bytes and GPT read back, byte-identical
#   regeneration), reuse and every regeneration trigger, the errors and
#   create_overlay; Machine.add_drive (qcow2 generated in the hook, raw
#   read-only, snapshot), Drive I/O and its errors, a stm32mp1-sdmmc with
#   an sd-card read and written by host MMIO (CMD17/CMD24 through the
#   FIFO), guest writes persisting and surviving a reuse but not a
#   regeneration, the fresh-run overlay leaving the image untouched, and
#   a missing image failing the construction (D26);
# - the DK2 over the pinned SVD: media generated in the hook read through
#   SDMMC1 at 0x58005000, and build(sdcard={'path': ...}) in a spawned
#   child; with PYQEMU_OSTL_TEST=1 and the pinned OpenSTLinux members in
#   the user cache, build(sdcard={'generate': ...}) generates the real
#   DK2 card in a spawned child and a local child reuses it and reads
#   its GPT through SDMMC1 (SDHC block addressing).
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_media.py \
#       --pkgdir <build>/pyqemu
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenarios are skipped;
# the DK2 ones are skipped when the pinned SVD is not available locally
# (PYQEMU_STM32MP157_SVD or the user input cache, D22).  Generated media
# live in temporary directories only.  No external tool is used.

import argparse
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import traceback
import uuid
import zlib
from pathlib import Path

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
SVD_ENV = 'PYQEMU_STM32MP157_SVD'
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu import media  # noqa: E402
from pyqemu import catalogue as cat  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    ClockRef, LinkRef, ProvenanceError, SchemaError,
)
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
from pyqemu.machines import stm32mp1_media as stm  # noqa: E402
from pyqemu.media import MediaLayout, MemberSource, Partition  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
MIB = 1 << 20
FIP_TYPE = stm.TYPE_GUIDS['FIP']
FIP_A = '4fd84c93-54ef-463f-a7ef-ae25ff887087'
FIP_B = '09c54952-d5bf-45af-acee-335303766fb3'
LINUX = '0fc63daf-8483-4772-8e79-3d69d8477de4'
RECORD = {
    'revision': 'v1', 'licence': 'Apache-2.0',
    'licence_source': 'https://example.invalid/LICENSE',
    'copyright': 'Example', 'provenance': 'synthetic test input',
    'reviewed_by': 'test', 'reviewed_date': '2026-12-29',
}
_SVD = []


def sha(data):
    return hashlib.sha256(data).hexdigest()


# --- synthetic inputs --------------------------------------------------------

FSBL = b'STM2' + bytes(range(256)) * 3
# a member with a 256 KiB zero run: its whole clusters stay unallocated
DATA = bytes((i * 7 + (i >> 9)) & 0xff for i in range(MIB)) + \
    bytes(256 << 10) + \
    bytes((i * 5 + 1) & 0xff for i in range(2 * MIB + 1234))
# over 4 MiB (pyqemu.media reads a member 4 MiB at a time): data, a
# 1 MiB zero run across the 4 MiB read boundary, data again
BIG = bytes((i * 3 + 7) & 0xff | 1 for i in range(3 * MIB + MIB // 2)) + \
    bytes(MIB) + bytes((i * 11) & 0xff | 1 for i in range(3 * MIB // 4)) + \
    b'tail'
FIP = b'FIP!' + bytes(range(1, 256)) * 40
ROOT = 'img/stm32mp1/'


def fwu_blob(types_banks, version=2, bad_crc=False):
    """FWU metadata v2: one image entry per (type, (bank GUIDs...))."""
    banks = len(types_banks[0][1])
    entry = 32 + banks * 24
    desc = struct.pack('<BBHHH', banks, 0, len(types_banks), entry, 24)
    for t, bank in types_banks:
        desc += uuid.UUID(t).bytes_le + uuid.UUID(int=7).bytes_le
        for g in bank:
            desc += uuid.UUID(g).bytes_le + struct.pack('<II', 1, 0)
    size = 32 + len(desc)
    head = struct.pack('<IIIIHH4BI', version, 0, 1, size, 32, 0,
                       0xfc, 0xfc, 0xff, 0xff, 0)
    body = head + desc
    crc = zlib.crc32(body) ^ (1 if bad_crc else 0)
    return struct.pack('<I', crc) + body


META = fwu_blob([(FIP_TYPE, (FIP_A, FIP_B))])

TSV = '\n'.join([
    '#Opt\tId\tName\tType\tIP\tOffset\tBinary',
    '-\t0x01\tfsbl-boot\tBinary\tnone\t0x0\ttf-a/fsbl-usb.stm32',
    'P\t0x04\tfsbl1\tBinary\tmmc0\t0x00004400\ttf-a/fsbl.stm32',
    'P\t0x05\tfsbl2\tBinary\tmmc0\t0x00044400\ttf-a/fsbl.stm32',
    'PD\t0x06\tmetadata1\tFWU_MDATA\tmmc0\t0x00084400\tmetadata/metadata.bin',
    'PD\t0x07\tmetadata2\tFWU_MDATA\tmmc0\t0x000C4400\tmetadata/metadata.bin',
    'P\t0x08\tfip-a\tFIP\tmmc0\t0x00104400\tfip/fip.bin',
    'PED\t0x09\tfip-b\tFIP\tmmc0\t0x00504400\tnone',
    'PED\t0x0A\tu-boot-env\tENV\tmmc0\t0x00904400\tnone',
    'P\t0x10\tbootfs\tSystem\tmmc0\t0x00984400\tbootfs.ext4',
    'P\t0x12\trootfs\tFileSystem\tmmc0\t0x00A84400\trootfs.ext4',
    'PE\t0x14\tshrink\tFileSystem\tmmc0\t0x00F84400\tnone', ''])
TSV_PATH = ROOT + 'flashlayout/optee/FlashLayout_sdcard_test.tsv'


def synthetic_files(tsv=TSV, meta=META, fsbl=FSBL):
    """(archive path, bytes) of the synthetic firmware archive."""
    return [(TSV_PATH, tsv.encode()),
            (ROOT + 'tf-a/fsbl.stm32', fsbl),
            (ROOT + 'metadata/metadata.bin', meta),
            (ROOT + 'fip/fip.bin', FIP),
            (ROOT + 'bootfs.ext4', b'BOOTFS' + bytes(4096)),
            (ROOT + 'rootfs.ext4', DATA),
            (ROOT + 'big.bin', BIG)]


ROLES = ('flashlayout', 'fsbl', 'metadata', 'fip', 'bootfs', 'rootfs',
         'big')


def toml_entry(rec):
    lines = ['[[inputs]]']
    for k, v in rec.items():
        if k != 'members':
            lines.append(f'{k} = {json.dumps(v)}')
    for m in rec.get('members', ()):
        lines.append('[[inputs.members]]')
        lines += [f'{k} = {json.dumps(v)}' for k, v in m.items()]
    return '\n'.join(lines) + '\n'


def make_cache(tmp, files=None, entry_id='fw'):
    """
    A project InputCache over a catalogue with the firmware entry
    ``entry_id`` whose tar.gz (of ``files``) is a local source; returns
    (cache, catalogue entry).
    """
    files = synthetic_files() if files is None else files
    up = Path(tmp) / 'upstream'
    up.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    data = buf.getvalue()
    name = f'{entry_id}.tar.gz'
    (up / name).write_bytes(data)
    members = [{'role': r, 'path': f, 'sha256': sha(b), 'size': len(b)}
               for r, (f, b) in zip(ROLES, files)]
    rec = {'id': entry_id, 'kind': 'firmware', 'url': (up / name).as_uri(),
           'sha256': sha(data), 'size': len(data), 'path': name, **RECORD,
           'members': members}
    text = 'catalogue_version = 1\n\n' + toml_entry(rec)
    catalogue = cat.parse_catalogue(text, origin='test')
    cache = cat.InputCache.project(Path(tmp) / 'cache', catalogue=catalogue,
                                   source_dirs=[up], allow_fetch=False)
    return cache, catalogue.get(entry_id)


def small_layout(name='card', version='1', size=16 * MIB, entry='fw',
                 **kw):
    """A 16 MiB GPT card: fsbl1, a data partition, an empty one."""
    parts = (Partition('fsbl1', 0x4400, 0x40000, MemberSource(entry, 'fsbl'),
                       type_guid=stm.TYPE_GUIDS['Binary']),
             Partition('data', 0x100000, 0x400000,
                       MemberSource(entry, 'rootfs'), type_guid=LINUX,
                       guid='e91c4e10-16e6-4c0e-bd0e-77becf4a3582',
                       attributes=4),
             Partition('empty', 0x600000, 0x100000, type_guid=LINUX))
    return MediaLayout(name=name, version=version, size=size,
                       partitions=kw.pop('partitions', parts), **kw)


def check_raises(exc, fn, *a, text=None, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        if text is not None:
            assert text in str(e), (text, str(e))
        return e
    raise AssertionError(f'{fn.__name__}{a} did not raise {exc.__name__}')


# --- pure Python -----------------------------------------------------------

def test_gpt():
    """The GPT bytes: protective MBR, headers, CRCs, entries, backup."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        cache, _e = make_cache(tmp)
        layout = small_layout()
        media.validate_layout(layout, cache.catalogue)
        regions = media.gpt_regions(layout)
    (o0, primary), (o1, backup) = regions
    lbas = layout.size // 512
    assert o0 == 0 and len(primary) == 34 * 512
    assert o1 == (lbas - 33) * 512 and len(backup) == 33 * 512
    mbr = primary[:512]
    assert mbr[510:] == b'\x55\xaa' and mbr[450] == 0xee
    assert struct.unpack_from('<II', mbr, 454) == (1, lbas - 1)
    hdr = primary[512:1024]
    assert hdr[:8] == b'EFI PART'
    (rev, hsize, crc, _r, cur, alt, first, last) = \
        struct.unpack_from('<IIIIQQQQ', hdr, 8)
    assert (rev, hsize, cur, alt, first, last) == \
        (0x10000, 92, 1, lbas - 1, 34, lbas - 34)
    assert crc == zlib.crc32(hdr[:16] + b'\0' * 4 + hdr[20:92])
    disk = uuid.UUID(bytes_le=hdr[56:72])
    assert disk == media.derived_guid('card', 'disk')
    elba, n, esize, ecrc = struct.unpack_from('<QIII', hdr, 72)
    array = primary[1024:]
    assert (elba, n, esize, ecrc) == (2, 128, 128, zlib.crc32(array))
    assert backup[:len(array)] == array
    bhdr = backup[-512:]
    assert struct.unpack_from('<QQ', bhdr, 24) == (lbas - 1, 1)
    assert struct.unpack_from('<Q', bhdr, 72)[0] == lbas - 33
    entries = []
    for i in range(3):
        e = array[i * 128:(i + 1) * 128]
        entries.append((str(uuid.UUID(bytes_le=e[:16])),
                        str(uuid.UUID(bytes_le=e[16:32])),
                        *struct.unpack_from('<QQQ', e, 32),
                        e[56:].decode('utf-16-le').rstrip('\0')))
    assert entries == [
        (stm.TYPE_GUIDS['Binary'], str(media.derived_guid('card', 'fsbl1')),
         0x22, 0x22 + 0x200 - 1, 0, 'fsbl1'),
        (LINUX, 'e91c4e10-16e6-4c0e-bd0e-77becf4a3582', 0x800,
         0x800 + 0x2000 - 1, 4, 'data'),
        (LINUX, str(media.derived_guid('card', 'empty')), 0x3000,
         0x3000 + 0x800 - 1, 0, 'empty')], entries
    assert array[3 * 128:] == bytes(125 * 128)
    no_table = small_layout(table='none', partitions=(
        Partition('raw', 0, 0x1000, None),))
    assert media.gpt_regions(no_table) == ()


def test_layout_errors():
    """validate_layout refuses malformed layouts before any I/O."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        cache, _e = make_cache(tmp)
        c = cache.catalogue
        ok = small_layout()
        p0, p1, p2 = ok.partitions

        def bad(exc, text, **kw):
            parts = kw.pop('partitions', None)
            lay = small_layout(**kw) if parts is None else \
                small_layout(partitions=parts, **kw)
            check_raises(exc, media.validate_layout, lay, c, text=text)

        bad(SchemaError, 'media name', name='')
        bad(SchemaError, 'media name', name='a/b')
        bad(SchemaError, 'version', version='')
        bad(SchemaError, 'sectors', size=16 * MIB + 1)
        bad(SchemaError, 'table', table='mbr')
        bad(SchemaError, 'not a GUID', disk_guid='nope')
        bad(SchemaError, 'disk_guid needs', table='none',
            disk_guid=str(uuid.UUID(int=1)),
            partitions=(Partition('r', 0, 512),))
        bad(SchemaError, 'too small', size=64 * 512, partitions=())
        bad(SchemaError, 'twice', partitions=(p0, p0))
        bad(SchemaError, 'sectors', partitions=(
            Partition('x', 0x4401, 0x200, type_guid=LINUX),))
        bad(SchemaError, 'not empty', partitions=(
            Partition('x', 0x4400, 0, type_guid=LINUX),))
        bad(SchemaError, 'outside', partitions=(
            Partition('x', 0, 0x200, type_guid=LINUX),))
        bad(SchemaError, 'outside', partitions=(
            Partition('x', 16 * MIB - 512, 512, type_guid=LINUX),))
        bad(SchemaError, 'overlaps the GPT', partitions=(
            Partition('x', 0, 0x200),))
        bad(SchemaError, 'overlap', partitions=(
            p1, Partition('y', 0x200000, 0x1000, type_guid=LINUX)))
        bad(SchemaError, 'does not fit', partitions=(
            Partition('x', 0x4400, 0x200, MemberSource('fw', 'fsbl'),
                      type_guid=LINUX),))
        bad(SchemaError, 'need a type_guid', partitions=(
            Partition('x', 0x100000, 0x200, guid=LINUX),))
        bad(SchemaError, 'needs a GPT', table='none', partitions=(
            Partition('x', 0, 0x200, type_guid=LINUX),))
        bad(SchemaError, '36 UTF-16', partitions=(
            Partition('x' * 37, 0x4400, 0x200, type_guid=LINUX),))
        bad(SchemaError, '64-bit', partitions=(
            Partition('x', 0x4400, 0x200, type_guid=LINUX,
                      attributes=1 << 64),))
        bad(SchemaError, 'Partition', partitions=('x',))
        bad(SchemaError, 'MemberSource', partitions=(
            Partition('x', 0x4400, 0x200, ('fw', 'fsbl'),
                      type_guid=LINUX),))
        bad(ProvenanceError, 'no such catalogue entry', partitions=(
            Partition('x', 0x4400, 0x40000, MemberSource('nope', 'fsbl'),
                      type_guid=LINUX),))
        bad(ProvenanceError, 'no pinned member', partitions=(
            Partition('x', 0x4400, 0x40000, MemberSource('fw', 'nope'),
                      type_guid=LINUX),))
        bad(ProvenanceError, 'no pinned member',
            inputs=(MemberSource('fw', 'nope'),))
        check_raises(SchemaError, media.validate_layout, 'x', c)
        # the gaps: everything but the GPT and the source bytes
        gaps = media.media_gaps(ok, c)
        assert gaps == ((0x4400 + len(FSBL), 0x100000 - 0x4400 - len(FSBL)),
                        (0x100000 + len(DATA),
                         16 * MIB - 33 * 512 - 0x100000 - len(DATA))), gaps


def test_manifest_key():
    """The key follows the pins, the layout, its version, the generator."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        cache, _e = make_cache(tmp)
        c = cache.catalogue
        m = media.manifest(small_layout(), c)
        assert m['generator_version'] == media.GENERATOR_VERSION
        assert m['manifest_version'] == media.MANIFEST_VERSION
        src = m['layout']['partitions'][0]['source']
        assert src == {'entry': 'fw', 'role': 'fsbl',
                       'path': ROOT + 'tf-a/fsbl.stm32', 'sha256': sha(FSBL),
                       'size': len(FSBL)}, src
        key = m['key']
        assert key == media.manifest(small_layout(), c)['key']
        assert key != media.manifest(small_layout(version='2'), c)['key']
        assert key != media.manifest(
            small_layout(inputs=(MemberSource('fw', 'flashlayout'),)),
            c)['key']
        p = small_layout().partitions
        moved = (p[0], p[1], Partition('empty', 0x700000, 0x100000,
                                       type_guid=LINUX))
        assert key != media.manifest(small_layout(partitions=moved),
                                     c)['key']
        old = media.GENERATOR_VERSION
        try:
            media.GENERATOR_VERSION = old + 1
            assert key != media.manifest(small_layout(), c)['key']
        finally:
            media.GENERATOR_VERSION = old
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        cache, _e = make_cache(tmp, synthetic_files(fsbl=FSBL + b'v2'))
        assert key != media.manifest(small_layout(), cache.catalogue)['key']


def test_fwu_metadata():
    """The FWU metadata v2 reader and its refusals."""
    m = stm.fwu_metadata(META)
    assert (m.version, m.image_types, m.bank_images) == \
        (2, (FIP_TYPE,), ((FIP_A, FIP_B),)), m
    check_raises(SchemaError, stm.fwu_metadata, META[:20], text='shorter')
    check_raises(SchemaError, stm.fwu_metadata,
                 fwu_blob([(FIP_TYPE, (FIP_A, FIP_B))], bad_crc=True),
                 text='CRC32')
    check_raises(SchemaError, stm.fwu_metadata,
                 fwu_blob([(FIP_TYPE, (FIP_A, FIP_B))], version=1),
                 text='version 1')
    # an entry or bank size too small for its banks, with a valid CRC
    for off, value in ((4, 32 + 2 * 24 - 1), (6, 15)):
        body = bytearray(META[4:])
        struct.pack_into('<H', body, 28 + off, value)
        blob = struct.pack('<I', zlib.crc32(bytes(body))) + bytes(body)
        check_raises(SchemaError, stm.fwu_metadata, blob,
                     text='descriptor out of range')


def test_flashlayout_synthetic():
    """The ST rules over a synthetic TSV and catalogue entry."""
    rows = stm.parse_flashlayout(TSV)
    assert len(rows) == 11 and rows[0].opt == '-' and \
        rows[6].binary is None, rows
    check_raises(SchemaError, stm.parse_flashlayout, 'P\t1\tx\n',
                 text='columns')
    check_raises(SchemaError, stm.parse_flashlayout,
                 'P\t1\tx\tBinary\tmmc0\tzz\tf\n', text='offset')
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        _cache, e = make_cache(tmp)
        lay = stm.layout_from_flashlayout(TSV, e, metadata=META)
    assert lay.name == 'sdcard_test' and lay.table == 'gpt'
    # 0xF84400 + 512 MiB rounds to 2048 MiB, below the 14338 MiB default
    assert lay.size == stm.DEFAULT_SDCARD_MIB * MIB
    assert lay.version == stm.LAYOUT_VERSION
    assert lay.inputs == (MemberSource('fw', 'flashlayout'),
                          MemberSource('fw', 'metadata'))
    got = [(p.name, p.offset, p.size, p.source and p.source.role,
            p.type_guid, p.guid, p.attributes) for p in lay.partitions]
    end = lay.size - 33 * 512
    want = [
        ('fsbl1', 0x4400, 0x40000, 'fsbl', stm.TYPE_GUIDS['Binary'], None,
         0),
        ('fsbl2', 0x44400, 0x40000, 'fsbl', stm.TYPE_GUIDS['Binary'], None,
         0),
        ('metadata1', 0x84400, 0x40000, 'metadata',
         stm.TYPE_GUIDS['FWU_MDATA'], stm.PART_GUIDS['metadata1'], 0),
        ('metadata2', 0xC4400, 0x40000, 'metadata',
         stm.TYPE_GUIDS['FWU_MDATA'], stm.PART_GUIDS['metadata2'], 0),
        ('fip-a', 0x104400, 0x400000, 'fip', FIP_TYPE, FIP_A, 0),
        ('fip-b', 0x504400, 0x400000, None, FIP_TYPE, FIP_B, 0),
        ('u-boot-env', 0x904400, 0x80000, None, stm.TYPE_GUIDS['ENV'],
         None, 0),
        ('bootfs', 0x984400, 0x100000, 'bootfs', LINUX,
         stm.PART_GUIDS['bootfs'], 4),
        ('rootfs', 0xA84400, 0x500000, 'rootfs', LINUX,
         stm.PART_GUIDS['rootfs'], 0),
        ('shrink', 0xF84400, end - 0xF84400, None, LINUX, None, 0)]
    assert got == want, got
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        cache, e = make_cache(tmp)
        media.validate_layout(lay, cache.catalogue)
        # an explicit size; a last "empty" row only bounds the one before
        small = stm.layout_from_flashlayout(
            TSV.replace('shrink\tFileSystem\tmmc0\t0x00F84400\tnone',
                        'empty\tFileSystem\tmmc0\t0x00F84400\tnone'),
            e, metadata=META, size=32 * MIB, name='small')
        assert [p.name for p in small.partitions][-1] == 'rootfs'
        assert small.partitions[-1].size == 32 * MIB - 33 * 512 - 0xA84400
        assert small.size == 32 * MIB
        # the sd-card size rules: a power of 2 up to 2 GiB, 512 KiB
        # multiples above
        for bad_size in (24 * MIB, (2 << 30) + 512 * 1024 + 512):
            check_raises(SchemaError, stm.layout_from_flashlayout, TSV, e,
                         metadata=META, size=bad_size, text='sd-card')
        assert stm.layout_from_flashlayout(
            TSV, e, metadata=META, size=(3 << 30) + 512 * 1024).size == \
            (3 << 30) + 512 * 1024
        check_raises(SchemaError, stm.sdcard_layout, cache, entry='fw',
                     size=24 * MIB, text='sd-card')
        # the size rule: a binary as the last row counts its size
        mib = stm.flashlayout_min_mib(stm.parse_flashlayout(
            'P\t1\tx\tBinary\tmmc0\t0x40000000\tf\n'), lambda b: 600 * MIB)
        assert mib == 3072, mib
        # refusals
        check_raises(SchemaError, stm.layout_from_flashlayout,
                     TSV.replace('fip/fip.bin', 'fip/other.bin'), e,
                     metadata=META, text='not a pinned member')
        check_raises(SchemaError, stm.layout_from_flashlayout,
                     TSV.replace('\tENV\t', '\tWHAT\t'), e, metadata=META,
                     text='invalid partition type')
        check_raises(SchemaError, stm.layout_from_flashlayout, TSV, e,
                     text='FWU metadata')
        check_raises(SchemaError, stm.layout_from_flashlayout, TSV, e,
                     metadata=fwu_blob([(FIP_TYPE, (FIP_B, FIP_A))]),
                     text='image bank 0')
        check_raises(SchemaError, stm.layout_from_flashlayout, TSV, e,
                     metadata=fwu_blob([(LINUX, (FIP_A, FIP_B))]),
                     text='image bank')
        # sdcard_layout reads the TSV and the metadata through the cache
        lay2 = stm.sdcard_layout(cache, entry='fw')
        assert lay2 == lay
        check_raises(ProvenanceError, stm.sdcard_layout, cache,
                     entry='nope')


def _ostl_members():
    """The pinned DK2 TSV and metadata from the user cache, or None."""
    try:
        cache = cat.InputCache.user(allow_fetch=False)
        e = cache.catalogue.get(stm.CATALOGUE_ID)
        for role in (stm.FLASHLAYOUT_ROLE, stm.METADATA_ROLE):
            slot = cache.member_path(e, role)
            if not slot.is_file():
                return None
        return cache
    except ProvenanceError:
        return None


def _skip_ostl():
    if _ostl_members() is None:
        return 'the pinned OpenSTLinux TSV/metadata are not in the cache'
    return None


def test_pinned_flashlayout():
    """The pinned DK2 OP-TEE TSV gives the documented layout."""
    cache = _ostl_members()
    lay = stm.sdcard_layout(cache)
    assert lay.name == 'sdcard_stm32mp157c-dk2-optee'
    assert lay.size == 14338 * MIB
    got = [(p.name, p.offset, p.source and p.source.role)
           for p in lay.partitions]
    assert got == [
        ('fsbl1', 0x4400, 'fsbl'), ('fsbl2', 0x44400, 'fsbl'),
        ('metadata1', 0x84400, 'metadata'),
        ('metadata2', 0xC4400, 'metadata'), ('fip-a', 0x104400, 'fip'),
        ('fip-b', 0x504400, None), ('u-boot-env', 0x904400, None),
        ('bootfs', 0x984400, 'bootfs'), ('vendorfs', 0x4984400, 'vendorfs'),
        ('rootfs', 0x14384400, 'rootfs'), ('userfs', 0x214384400, 'userfs'),
        ('shrink', 0x314384400, None)], got
    by = {p.name: p for p in lay.partitions}
    assert (by['fip-a'].guid, by['fip-b'].guid) == (FIP_A, FIP_B)
    assert by['rootfs'].size == 8 << 30 and by['userfs'].size == 4 << 30
    assert by['bootfs'].attributes == 4
    media.validate_layout(lay, cache.catalogue)


test_pinned_flashlayout.skip = _skip_ostl


def svd():
    """The imported pinned SVD, or None when it is not available."""
    if not _SVD:
        try:
            _SVD.append(dk2.load_svd(cat.InputCache.user(allow_fetch=False),
                                     local=os.environ.get(SVD_ENV) or None))
        except ProvenanceError as e:
            _SVD.append(None)
            print(f'note: no STM32MP157 SVD ({e})')
    return _SVD[0]


def _skip_svd():
    if svd() is None:
        return 'the pinned STM32MP157 SVD is not available locally'
    return None


def test_dk2_ir():
    """SDMMC1 is stm32mp1-sdmmc on SPI 49; sdcard= adds the card."""
    for drive in (None, 'sdcard'):
        plan = dk2.prepare_machine(svd(), sdcard=drive)
        assert not plan.diagnostics, plan.diagnostics
        devs = {d.id: d for d in plan.machine.devices}
        h = devs['sdmmc1']
        assert (h.impl, h.qom_type) == ('qom', dk2.SDMMC_TYPE), h
        assert [(x.region, x.base, x.size) for x in h.mmio] == \
            [(0, 0x5800_5000, dk2.SDMMC_MMIO_SIZE)], h.mmio
        # U453: the IDMA masters the SoC's DMA view (a generic link)
        assert dict(h.links) == {'dma-memory': LinkRef(view='nonsecure')}
        assert dk2.SDMMC_DMA_VIEW == 'nonsecure'
        # U454: its kernel clock is the RCC's sdmmc1_k gate
        assert dict(h.clock_in) == {'kclk': ClockRef(device='rcc',
                                                     output='sdmmc1_k')}
        assert devs['rcc'].clock_out['sdmmc1_k'] == 'sdmmc1_k'
        links = [x for x in plan.machine.irq_links
                 if x.source.device == 'sdmmc1']
        # U455: and its card-inserted output on PB7, inverted (active
        # low), with or without a card in the slot
        assert [(x.source.line, x.target.device, x.target.line, x.invert)
                for x in links] == [('irq', 'gic', 49, False),
                                    ('card_inserted', 'gpiob', 'pin7',
                                     True)], links
        assert devs['gpiob'].qom_type == dk2.GPIO_TYPE
        assert devs['sdmmc2'].impl == 'svd_stub'
        assert devs['sdmmc3'].impl == 'svd_stub'
        # U461: the I2C4 bus of the STPMIC1 is always there
        sd_buses = [b for b in plan.machine.buses if b.kind == 'sd-bus']
        assert [b.id for b in plan.machine.buses
                if b.kind != 'sd-bus'] == [dk2.PMIC_BUS]
        if drive is None:
            assert 'sdcard' not in devs and not sd_buses
        else:
            card = devs['sdcard']
            assert (card.qom_type, dict(card.props), card.bus) == \
                (dk2.SDCARD_TYPE, {'drive': 'sdcard'}, dk2.SDCARD_BUS)
            (bus,) = sd_buses
            assert (bus.id, bus.kind, bus.provider, bus.local_name) == \
                (dk2.SDCARD_BUS, 'sd-bus', 'sdmmc1', 'sd-bus')
    check_raises(TypeError, dk2.machine_ir, svd(), sdcard=3)


test_dk2_ir.skip = _skip_svd


def test_check_media():
    """check_media: reuse needs the key and the image; no I/O."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        cache, _e = make_cache(tmp)
        out = Path(tmp) / 'media'
        lay = small_layout()
        assert media.check_media(lay, cache, directory=out) is None
        out.mkdir()
        key = media.manifest(lay, cache.catalogue)['key']
        (out / 'card.manifest.json').write_text(json.dumps({'key': key}))
        assert media.check_media(lay, cache, directory=out) is None
        (out / 'card.qcow2').write_bytes(b'')
        im = media.check_media(lay, cache, directory=out)
        assert (im.path, im.key, im.regenerated) == \
            (out / 'card.qcow2', key, False), im
        assert media.check_media(small_layout(version='2'), cache,
                                 directory=out) is None
        check_raises(ProvenanceError, media.check_media, lay, cache,
                     directory=Path(SRCROOT) / 'build-media',
                     text='source tree')
        check_raises(TypeError, media.check_media, lay, 'cache')
        # generation needs a machine's block layer: refused before I/O
        check_raises(TypeError, media.generate_media, object(), lay, cache,
                     directory=out)
        check_raises(TypeError, media.create_overlay, None, out / 'x',
                     out / 'y')


# --- machines: the in-house image API --------------------------------------

def expected_raw(layout, files):
    """The bytes the generator writes for ``layout`` (16 MiB scale)."""
    raw = bytearray(layout.size)
    for off, data in media.gpt_regions(layout):
        raw[off:off + len(data)] = data
    by_role = {r: b for r, (_f, b) in zip(ROLES, files)}
    for p in layout.partitions:
        if p.source is not None:
            data = by_role[p.source.role]
            raw[p.offset:p.offset + len(data)] = data
    return bytes(raw)


def nonzero_clusters(raw):
    c = media.CLUSTER_SIZE
    zero = bytes(c)
    return [i for i in range(0, len(raw), c) if raw[i:i + c] != zero]


def allocated_clusters(img):
    c = media.CLUSTER_SIZE
    out = []
    for start, length, alloc in img.allocation():
        assert start % c == 0 and (length % c == 0 or
                                   start + length == img.size), \
            (start, length)
        if alloc:
            out += range(start, start + length, c)
    return out


def read_all(img):
    return b''.join(img.read(o, min(16 * MIB, img.size - o))
                    for o in range(0, img.size, 16 * MIB))


def err(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__
    return 'none'


def scenario_image_api(m, tmp):
    """create/open/read/write/flush/allocation/close/overlay, refusals."""
    tmp = Path(tmp)
    q = tmp / 'a.qcow2'
    assert m.create_image(q, size=4 * MIB) == str(q)
    with m.open_image(q) as img:
        assert (img.size, img.format, img.read_only) == \
            (4 * MIB, 'qcow2', False)
        assert img.name == 'pyqemu-image.1' and img.path == str(q)
        assert img.allocation() == [(0, 4 * MIB, False)]
        assert img.read(0x1000, 16) == bytes(16)
        img.write(0x210000, b'in-house')
        img.flush()
        assert img.read(0x210000, 8) == b'in-house'
        c = media.CLUSTER_SIZE
        assert img.allocation() == [(0, 0x210000, False),
                                    (0x210000, c, True),
                                    (0x210000 + c, 4 * MIB - 0x210000 - c,
                                     False)], img.allocation()
        assert img.allocation(0x210000, 16) == [(0x210000, 16, True)]
        assert err(img.read, 4 * MIB - 4, 8) == 'QEMUError'
        assert err(img.write, 4 * MIB, b'x') == 'QEMUError'
        assert err(img.read, 1 << 64, 1) == 'ValueError'
        assert err(img.allocation, 1 << 64) == 'ValueError'
        assert err(img.allocation, (1 << 64) - 1, 2) == 'ValueError'
        assert err(img.allocation, -1) == 'ValueError'
        assert img.allocation(4 * MIB) == []
        assert sorted(m._images) == ['pyqemu-image.1']
    assert img.closed and repr(img) == '<Image closed>'
    assert err(img.read, 0, 1) == 'ValueError'
    img.close()
    assert m._images == {}
    # the write persisted; a read-only open refuses writes
    with m.open_image(q, read_only=True) as ro:
        assert ro.read(0x210000, 8) == b'in-house'
        assert err(ro.write, 0, b'x') == 'QEMUError'
    # an overlay: reads through, its writes stay in it
    ov = tmp / 'ov.qcow2'
    m.create_image(ov, backing=q)
    with m.open_image(ov) as o:
        assert o.size == 4 * MIB
        assert o.read(0x210000, 8) == b'in-house'
        assert o.allocation()[0] == (0, 4 * MIB, False), o.allocation()
        o.write(0, b'overlay')
    with m.open_image(q) as img:
        assert img.read(0, 7) == bytes(7)
    with m.open_image(ov) as o:
        assert o.read(0, 7) == b'overlay'
    # a node in use (an overlay's backing) refuses to close
    b = m.open_image(q, read_only=True)
    m._ext._blockdev_add(json.dumps(
        {'driver': 'qcow2', 'node-name': 'ov-user', 'backing': b.name,
         'file': {'driver': 'file', 'filename': str(ov)}}))
    assert err(b.close) == 'QEMUError' and not b.closed
    assert b.name in m._images
    m._ext._blockdev_del('ov-user')
    b.close()
    assert b.closed and b.name not in m._images
    # an explicit qcow2 cluster size is the allocation granularity
    small = tmp / 'c4k.qcow2'
    m.create_image(small, size=MIB, cluster_size=4096)
    with m.open_image(small) as img:
        img.write(0x10000, b'x')
        assert img.allocation() == [(0, 0x10000, False),
                                    (0x10000, 4096, True),
                                    (0x11000, MIB - 0x11000, False)]
    assert [err(m.create_image, small, size=MIB, cluster_size=3),
            err(m.create_image, small, size=MIB, cluster_size=True),
            err(m.create_image, small, size=MIB, cluster_size=0),
            err(m.create_image, tmp / 'r.raw', format='raw', size=MIB,
                cluster_size=4096)] == [
        'QEMUError', 'TypeError', 'ValueError', 'ValueError']
    # raw
    r = tmp / 'b.raw'
    m.create_image(r, format='raw', size=64 * 1024)
    assert r.stat().st_size == 64 * 1024
    with m.open_image(r, format='raw') as img:
        img.write(512, b'RAW')
        assert img.read(510, 6) == b'\0\0RAW\0'
    # refusals
    assert [err(m.create_image, q),
            err(m.create_image, q, size=True),
            err(m.create_image, q, size=-1),
            err(m.create_image, q, format='vmdk', size=1),
            err(m.create_image, r, format='raw', backing=q),
            err(m.create_image, '', size=1),
            err(m.create_image, 7, size=1),
            err(m.create_image, tmp / 'no' / 'x.qcow2', size=MIB),
            err(m.create_image, tmp / 'c.qcow2', backing=tmp / 'none'),
            err(m.open_image, tmp / 'none.qcow2'),
            err(m.open_image, r),
            err(m.open_image, q, read_only=1),
            err(m.open_image, q, format=3)] == [
        'ValueError', 'TypeError', 'ValueError', 'ValueError',
        'ValueError', 'ValueError', 'TypeError', 'QEMUError', 'QEMUError',
        'QEMUError', 'QEMUError', 'TypeError', 'TypeError']
    # a failed open leaves nothing open; images left open close with the
    # machine
    assert m._images == {}
    left = m.open_image(q)
    return {'left': left.name}


def test_image_api():
    """The in-house image API (D86) in a ready machine."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        out = run_scenario('image_api', tmp)
    assert out == {'left': 'pyqemu-image.11'}, out


test_image_api.machine = True


def scenario_generate(m, tmp):
    """Generation: sparse, the bytes, determinism, every trigger."""
    tmp = Path(tmp)
    files = synthetic_files()
    cache, _e = make_cache(tmp, files)
    out = tmp / 'media'
    lay = small_layout()
    im = media.generate_media(m, lay, cache, directory=out)
    assert im.regenerated and im.format == 'qcow2'
    assert im.path == out / 'card.qcow2'
    assert im.manifest_path == out / 'card.manifest.json'
    rec = json.loads(im.manifest_path.read_text())
    assert rec['key'] == im.key == media.manifest(lay,
                                                  cache.catalogue)['key']
    assert not [p.name for p in out.iterdir() if p.name.startswith('.')]
    want = expected_raw(lay, files)
    with m.open_image(im.path, read_only=True) as img:
        assert img.size == 16 * MIB
        assert read_all(img) == want
        got = allocated_clusters(img)
    assert got == nonzero_clusters(want), (got, nonzero_clusters(want))
    # the zero run inside the member and the empty partition: unallocated
    c = media.CLUSTER_SIZE
    assert 0x100000 + MIB + c not in got and 0x600000 not in got
    assert len(got) * c < 4 * MIB
    # a member over one 4 MiB read: the bytes and the zero run across
    # the read boundary stay right
    big = small_layout(name='big', partitions=small_layout().partitions + (
        Partition('big', 0x800000, 0x600000, MemberSource('fw', 'big'),
                  type_guid=LINUX),))
    bim = media.generate_media(m, big, cache, directory=out)
    want_big = expected_raw(big, files)
    with m.open_image(bim.path, read_only=True) as img:
        assert read_all(img) == want_big
        got_big = allocated_clusters(img)
        zero_run = img.allocation(0x800000 + 3 * MIB + MIB // 2, MIB)
    assert got_big == nonzero_clusters(want_big)
    assert zero_run == [(0x800000 + 3 * MIB + MIB // 2, MIB, False)], \
        zero_run
    data = im.path.read_bytes()
    ino = im.path.stat().st_ino

    def gen(layout=None, **kw):
        return media.generate_media(m, layout or lay, kw.pop('cache', cache),
                                    directory=out, **kw)

    r = gen()
    assert not r.regenerated and r.path.stat().st_ino == ino
    r = gen(regenerate=True)
    assert r.regenerated and r.path.stat().st_ino != ino
    assert r.path.read_bytes() == data         # deterministic
    assert not gen().regenerated
    r = gen(small_layout(version='2'))
    assert r.regenerated and r.key != im.key
    assert not gen(small_layout(version='2')).regenerated
    assert gen().regenerated
    old = media.GENERATOR_VERSION
    try:
        media.GENERATOR_VERSION = old + 1
        assert gen().regenerated
    finally:
        media.GENERATOR_VERSION = old
    assert gen().regenerated
    im.manifest_path.unlink()
    assert gen().regenerated
    im.manifest_path.write_text('{not json')
    assert gen().regenerated
    im.path.unlink()
    assert gen().regenerated
    assert not gen().regenerated
    # a new member pin
    cache2, _e = make_cache(tmp / 'v2', synthetic_files(fsbl=FSBL[::-1]))
    r = gen(cache=cache2)
    assert r.regenerated
    with m.open_image(r.path, read_only=True) as img:
        assert img.read(0x4400, len(FSBL)) == FSBL[::-1]
    return {'ok': True}


def test_generate():
    """qcow2 generation through the image API, reuse, regeneration."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        out = run_scenario('generate', tmp)
    assert out == {'ok': True}, out


test_generate.machine = True


def scenario_generate_errors(m, tmp):
    """Refusals: source tree, layout, pin, QEMU write failure."""
    tmp = Path(tmp)
    cache, _e = make_cache(tmp)
    lay = small_layout()
    check_raises(ProvenanceError, media.generate_media, m, lay, cache,
                 directory=Path(SRCROOT) / 'build-media', text='source tree')
    assert not (Path(SRCROOT) / 'build-media').exists()
    big = small_layout(partitions=(
        Partition('x', 0x4400, 0x200, MemberSource('fw', 'rootfs'),
                  type_guid=LINUX),))
    check_raises(SchemaError, media.generate_media, m, big, cache,
                 directory=tmp / 'never')
    assert not (tmp / 'never').exists()
    check_raises(TypeError, media.generate_media, m, lay, cache,
                 directory=tmp / 'm', regenerate='yes')
    check_raises(TypeError, media.generate_media, m, lay, 'cache')
    # a pin the archive does not match: nothing generated
    cache3, _e = make_cache(tmp / 'v3')
    src = tmp / 'v3' / 'upstream' / 'fw.tar.gz'
    src.write_bytes(src.read_bytes()[:-10])
    check_raises(ProvenanceError, media.generate_media, m, lay, cache3,
                 directory=tmp / 'v3media')
    assert not (tmp / 'v3media' / 'card.qcow2').exists()
    # QEMU cannot create the image (its temporary name is a dangling
    # symlink into a missing directory: no permission involved, so root
    # fails too): the old image and its manifest stay, nothing is left
    out = tmp / 'ro'
    im = media.generate_media(m, lay, cache, directory=out)
    old = im.path.read_bytes()
    (out / '.card.qcow2.tmp').symlink_to(tmp / 'missing' / 'x.qcow2')
    e = check_raises(Exception, media.generate_media, m, lay, cache,
                     directory=out, regenerate=True)
    assert type(e).__name__ == 'QEMUError', e
    assert im.path.read_bytes() == old
    assert media.check_media(lay, cache, directory=out) is not None
    assert not [p.name for p in out.iterdir() if p.name.startswith('.')]
    assert m._images == {}
    return {'ok': True}


def test_generate_errors():
    """Generation refusals leave no partial image or open node."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        out = run_scenario('generate_errors', tmp)
    assert out == {'ok': True}, out


test_generate_errors.machine = True


def scenario_overlay(m, tmp):
    """create_overlay through the image API."""
    tmp = Path(tmp)
    cache, _e = make_cache(tmp)
    im = media.generate_media(m, small_layout(), cache,
                              directory=tmp / 'media')
    ov = media.create_overlay(m, im.path, tmp / 'run.qcow2')
    with m.open_image(ov) as o, m.open_image(im.path,
                                             read_only=True) as b:
        assert o.size == 16 * MIB
        assert read_all(o) == read_all(b)
        assert all(not a for _s, _n, a in o.allocation())
    check_raises(media.MediaError, media.create_overlay, m, im.path, ov,
                 text='exists')
    check_raises(ValueError, media.create_overlay, m, im.path,
                 tmp / 'x.qcow2', base_format='vmdk')
    left = [p.name for p in tmp.iterdir() if p.name.startswith('.')]
    assert not left, left
    return {'ok': True}


def test_overlay():
    """create_overlay: a qcow2 over the generated image."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        out = run_scenario('overlay', tmp)
    assert out == {'ok': True}, out


test_overlay.machine = True


# --- machines: media served to a device ------------------------------------

class SdHost:
    """A host-driven SD card on an STM32 SDMMC v2 (RM0436): init, then
    CMD17/CMD24 through the FIFO."""

    ARGR, CMDR, RESP1, DTIMER, DLENR, DCTRL, STAR, ICR, IDMACTRL, FIFOR = (
        0x08, 0x0c, 0x14, 0x24, 0x28, 0x2c, 0x34, 0x38, 0x50, 0x80)
    IDMABASE = 0x58
    CPSMEN, CMDTRANS = 1 << 12, 1 << 6
    DTDIR, BLK512 = 1 << 1, 9 << 4
    DATAEND, DBCKEND, DPSMACT = 1 << 8, 1 << 10, 1 << 12
    ERRORS = 0x3f

    def __init__(self, mem, base):
        self.mem, self.base = mem, base
        self.cmd(0, 0, 0)
        self.cmd(8, 0x1aa, 1)
        self.cmd(55, 0, 1)
        self.cmd(41, 0x40ff8000, 2)
        self.block = bool(self.rd(self.RESP1) & (1 << 30))   # CCS: SDHC
        self.cmd(2, 0, 3)
        self.cmd(3, 0, 1)
        rca = self.rd(self.RESP1) >> 16
        self.cmd(7, rca << 16, 1)
        self.cmd(16, 512, 1)

    def rd(self, off):
        return int.from_bytes(self.mem.read(self.base + off, 4), 'little')

    def wr(self, off, v):
        self.mem.write(self.base + off, v.to_bytes(4, 'little'))

    def cmd(self, idx, arg, wait, data=False):
        self.wr(self.ICR, 0x1fe00fff)
        self.wr(self.ARGR, arg)
        self.wr(self.CMDR, idx | wait << 8 | self.CPSMEN |
                (self.CMDTRANS if data else 0))
        sta = self.rd(self.STAR)
        assert not sta & self.ERRORS, (idx, hex(sta))
        # sent: a gated kernel clock (U454) leaves it pending, CPSMACT
        assert sta & (1 << 6 | 1 << 7), (idx, hex(sta))
        return sta

    def _data(self, dtdir):
        self.wr(self.ICR, 0x1fe00fff)
        self.wr(self.IDMACTRL, 0)
        self.wr(self.DTIMER, 0xffffffff)
        self.wr(self.DLENR, 512)
        self.wr(self.DCTRL, self.BLK512 | (self.DTDIR if dtdir else 0))

    def _done(self):
        sta = self.rd(self.STAR)
        both = self.DATAEND | self.DBCKEND
        assert sta & both == both and not sta & self.DPSMACT, hex(sta)

    def arg(self, lba):
        return lba if self.block else lba * 512

    def idma(self, lba, addr, write=False):
        """CMD17 (CMD24 with ``write``) of one block by the IDMA in
        single-buffer mode, from/to bus address ``addr``; returns STAR."""
        self.wr(self.ICR, 0x1fe00fff)
        self.wr(self.IDMABASE, addr)
        self.wr(self.DTIMER, 0xffffffff)
        self.wr(self.DLENR, 512)
        self.wr(self.DCTRL, self.BLK512 | (0 if write else self.DTDIR))
        self.wr(self.IDMACTRL, 1)
        self.wr(self.ARGR, self.arg(lba))
        self.wr(self.CMDR, (24 if write else 17) | 1 << 8 | self.CPSMEN |
                self.CMDTRANS)
        sta = self.rd(self.STAR)
        self.wr(self.IDMACTRL, 0)
        return sta

    def read(self, lba):
        self._data(True)
        self.cmd(17, self.arg(lba), 1, True)
        data = b''.join(self.mem.read(self.base + self.FIFOR, 4)
                        for _ in range(128))
        self._done()
        return data

    def write(self, lba, data):
        assert len(data) == 512
        self._data(False)
        self.cmd(24, self.arg(lba), 1, True)
        for i in range(0, 512, 4):
            self.mem.write(self.base + self.FIFOR, data[i:i + 4])
        self._done()


SDMMC1 = 0x5800_5000
# STAR: the IDMA transfer error and the data errors it comes with
STA_RXOVERR, STA_TXUNDERR, STA_DTIMEOUT, STA_IDMATE = \
    1 << 5, 1 << 4, 1 << 3, 1 << 27
IDMA_ERR = STA_IDMATE | STA_RXOVERR | STA_TXUNDERR | STA_DTIMEOUT


def scenario_drive_api(tmp):
    """add_drive on media generated in the hook; Drive I/O; an sd-card."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device, Machine
    tmp = Path(tmp)
    cache, _e = make_cache(tmp)
    out = {}
    raw = tmp / 'ro.raw'
    raw.write_bytes(b'RAW!' + bytes(64 * 1024 - 4))

    def build(m):
        m.add_cpu('cortex-a15-arm-cpu')
        m.add_ram('ram', 0, 0x10000)
        # generated in the hook, before the drive opens it (D86)
        im = media.generate_media(m, small_layout(), cache,
                                  directory=tmp / 'media')
        out['regenerated'] = im.regenerated
        # the snapshot drive over a copy: QEMU's image locking refuses a
        # second node reading an image a writer holds
        copy = tmp / 'copy.qcow2'
        shutil.copyfile(im.path, copy)
        out['copy_sha'] = sha(copy.read_bytes())
        sd = m.add_drive('sd0', im.path)
        ro = m.add_drive('ro0', raw, format='raw', read_only=True)
        snap = m.add_drive('snap0', copy, snapshot=True, tmpdir=tmp)
        out['wrappers'] = [repr(sd), sd.name, sd.path == str(im.path),
                           sd.format, sd.read_only, sd.snapshot, ro.format,
                           ro.read_only, snap.snapshot,
                           os.path.exists(snap.overlay), sorted(m.drives)]
        out['errs'] = [
            err(m.add_drive, 'sd0', im.path),
            err(m.add_drive, '0x', im.path),
            err(m.add_drive, 'x' * 32, im.path),
            err(m.add_drive, 7, im.path),
            err(m.add_drive, 'x', 7),
            err(m.add_drive, 'x', ''),
            err(m.add_drive, 'x', 'a\0b'),
            err(m.add_drive, 'x', im.path, format='vmdk'),
            err(m.add_drive, 'x', im.path, format=3),
            err(m.add_drive, 'x', im.path, read_only='yes'),
            err(m.add_drive, 'x', im.path, snapshot=True, read_only=True),
            err(m.add_drive, 'x', im.path, tmpdir=tmp),
            err(m.add_drive, 'x', im.path, snapshot=True, tmpdir=3),
            err(m.add_drive, 'pyqemu-image.1', im.path)]
        host = Device('stm32mp1-sdmmc')
        m.attach(host, name='sdmmc')
        host.mmio[0].map(SDMMC1)
        card = Device('sd-card', drive=sd)
        m.attach(card, bus=host.bus('sd-bus'), name='card')
        out['prop'] = card.props['drive']
        out['wrong'] = err(Device, 'pl011', **{'migrate-clk': sd})
        out['in_hook'] = sd.read(512, 8).decode()

    with Machine.local('arm', build) as m:
        sd, ro, snap = m.drives['sd0'], m.drives['ro0'], m.drives['snap0']
        out['outside'] = err(m.add_drive, 'late', sd.path)
        out['sizes'] = [sd.size, ro.size, snap.size]
        host = SdHost(m.memory, SDMMC1)
        out['sdhc'] = host.block
        out['lba1'] = host.read(1)[:8].decode()
        out['fsbl'] = host.read(0x4400 // 512)[:16].hex()
        out['gap_before'] = host.read(0x700000 // 512) == bytes(512)
        host.write(0x700000 // 512, bytes(range(256)) * 2)
        out['gap_drive'] = sd.read(0x700000, 512) == bytes(range(256)) * 2
        out['gap_alloc'] = sd.allocation(0x700000, 512)[0][2]
        sd.write(0x700200, b'PYQEMU-U444' * 10)
        out['host_sees'] = host.read(0x700200 // 512)[:22].decode()
        out['ro_read'] = ro.read(0, 4).decode()
        snap.write(0x700400, b'SNAPSHOT')
        out['snap_read'] = snap.read(0x700400, 8).decode()
        out['snap_base'] = sd.read(0x700400, 8) == bytes(8)
        out['io_errs'] = [
            err(sd.read, sd.size - 4, 8),
            err(sd.read, -1, 8),
            err(sd.read, 0, True),
            err(sd.read, 0, (64 << 20) + 1),
            err(sd.write, 0, 'text'),
            err(sd.write, sd.size, b'x'),
            err(ro.write, 0, b'x'),
            err(sd.read, 1 << 64, 1),
            err(sd.read, (1 << 64) - 1, 1),
            err(sd.write, (1 << 64) - 2, b'xyz'),
            err(sd.read, 1 << 63, 1)]
        m.reset()
        out['after_reset'] = SdHost(m.memory, SDMMC1).read(
            0x700000 // 512)[:4].hex()
    out['closed'] = [sd.closed, repr(sd), err(sd.read, 0, 1),
                     os.path.exists(snap.overlay)]
    return out


def scenario_persisted(m, tmp):
    """After test_drive_api's child: reuse keeps the writes, regenerate
    drops them; the snapshot's base overlay stayed untouched."""
    tmp = Path(tmp)
    cache, _e = make_cache(tmp / 'again')
    lay = small_layout()
    # the same pins as the first child's cache (same synthetic bytes)
    im = media.generate_media(m, lay, cache, directory=tmp / 'media')
    out = {'reused': not im.regenerated}
    with m.open_image(im.path, read_only=True) as img:
        out['guest'] = img.read(0x700000, 4).hex()
        out['drive'] = img.read(0x700200, 22).decode()
        out['snap'] = img.read(0x700400, 8) == bytes(8)
    out['copy'] = sha((tmp / 'copy.qcow2').read_bytes())
    im = media.generate_media(m, lay, cache, directory=tmp / 'media',
                              regenerate=True)
    with m.open_image(im.path, read_only=True) as img:
        out['regenerated'] = img.read(0x700000, 4) == bytes(4)
    return out


def test_drive_api():
    """add_drive, Drive I/O, an sd-card on stm32mp1-sdmmc, persistence."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        out = run_scenario('drive_api', tmp, local=False)
        assert not [p for p in Path(tmp).iterdir()
                    if p.name.startswith('pyqemu-snap0-')]
        after = run_scenario('persisted', tmp)
    assert out['regenerated'] is True, out
    assert out['wrappers'] == [
        '<Drive sd0 qcow2>', 'sd0', True, 'qcow2', False, False,
        'raw', True, True, False, ['ro0', 'sd0', 'snap0']], out
    assert out['errs'] == [
        'ValueError', 'ValueError', 'ValueError', 'TypeError',
        'TypeError', 'ValueError', 'ValueError', 'ValueError',
        'TypeError', 'TypeError', 'ValueError', 'ValueError',
        'TypeError', 'ValueError'], out
    assert out['prop'] == 'sd0' and out['wrong'] == 'TypeError', out
    assert out['in_hook'] == 'EFI PART', out
    assert out['outside'] == 'RuntimeError', out
    assert out['sizes'] == [16 * MIB, 64 * 1024, 16 * MIB], out
    assert out['sdhc'] is False, out
    assert out['lba1'] == 'EFI PART', out
    assert out['fsbl'] == FSBL[:16].hex(), out
    assert out['gap_before'] is True and out['gap_drive'] is True, out
    assert out['gap_alloc'] is True, out
    assert out['host_sees'] == ('PYQEMU-U444' * 2), out
    assert out['ro_read'] == 'RAW!', out
    assert out['snap_read'] == 'SNAPSHOT' and out['snap_base'], out
    assert out['io_errs'] == [
        'QEMUError', 'ValueError', 'TypeError', 'ValueError',
        'TypeError', 'QEMUError', 'QEMUError', 'ValueError',
        'ValueError', 'ValueError', 'QEMUError'], out
    assert out['after_reset'] == '00010203', out
    assert out['closed'] == [True, '<Drive closed>', 'ValueError',
                             False], out
    assert after.pop('copy') == out['copy_sha'], 'the snapshot base changed'
    assert after == {'reused': True, 'guest': '00010203',
                     'drive': 'PYQEMU-U444' * 2, 'snap': True,
                     'regenerated': True}, after


test_drive_api.machine = True


def scenario_drive_refused(tmp, what):
    """
    In the hook: an image add_drive/open_image cannot open is a
    QEMUError that fails the build (D26); a create_image failure is a
    QEMUError that does not.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    out = {}

    def build(m):
        m.add_cpu('cortex-a15-arm-cpu')
        missing = Path(tmp) / 'missing.qcow2'
        try:
            if what == 'drive':
                m.add_drive('bad', missing)
            elif what == 'image':
                m.open_image(missing)
            else:
                m.create_image(Path(tmp) / 'no' / 'dir.qcow2', size=MIB)
        except Exception as e:  # pylint: disable=broad-except
            out['err'] = type(e).__name__
        out['left'] = sorted(m.drives) + sorted(m._images)

    try:
        Machine.local('arm', build).close()
        out['result'] = 'built'
    except Exception as e:  # pylint: disable=broad-except
        out['result'] = type(e).__name__
    return out


def test_drive_refused():
    """Open failures in the hook fail the construction; create does not."""
    for what, result in (('drive', 'ConstructionError'),
                         ('image', 'ConstructionError'),
                         ('create', 'built')):
        with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
            out = run_scenario('drive_refused', tmp, what, local=False)
        assert out == {'err': 'QEMUError', 'left': [],
                       'result': result}, (what, out)


test_drive_refused.machine = True


def scenario_dk2(tmp, source, mode):
    """
    The DK2 with an sd-card on SDMMC1: ``mode`` ``synthetic`` generates
    the synthetic card in the hook (fresh run); ``ostl`` reuses the real
    card (generate_sdcard) in ``tmp``.  Reads LBA 1 through SDMMC1.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    from pyqemu.construct import construct_from_ir
    out = {}

    def build(m):
        if mode == 'synthetic':
            cache, _e = make_cache(tmp)
            im = media.generate_media(m, small_layout(), cache,
                                      directory=Path(tmp) / 'media')
        else:
            im = dk2.generate_sdcard(m, directory=tmp)
        out['regenerated'] = im.regenerated
        drive = m.add_drive(dk2.SDCARD_DRIVE, im.path, snapshot=True)
        built.append(construct_from_ir(m, dk2.prepare_machine(
            dk2.load_svd(local=source or None), sdcard=drive.name)))

    built = []
    with Machine.local('arm', build, cpus=2) as m:
        gate = _dk2_kclk(m, built[0])
        if mode == 'synthetic':
            out['kclk'] = gate
        host = SdHost(m.memory, SDMMC1)
        out['sdhc'] = host.block
        out['lba1'] = host.read(1)[:8].decode()
        out['size'] = m.drives['sdcard'].size
        if mode == 'synthetic':
            out.update(_dk2_idma(built[0], host))
    return out


RCC_MP_AHB6ENSETR, RCC_MP_AHB6ENCLRR = 0x5000_0218, 0x5000_021C
SDMMC1EN = 1 << 16


def dk2_kclk_on(mem):
    """Open the DK2 RCC's SDMMC1 kernel clock gate (U454), as the
    firmware does before using the host; ``mem`` a memory or view."""
    mem.write(RCC_MP_AHB6ENSETR, SDMMC1EN.to_bytes(4, 'little'))


def _dk2_kclk(m, c):
    """
    U454: SDMMC1's kclk is the RCC's sdmmc1_k (a Python peripheral's
    clock output on a QOM device's input), gated by
    RCC_MP_AHB6ENSETR.SDMMC1EN: closed at reset, a CMD0 waits (CPSMEN,
    CPSMACT) and is sent when the firmware opens the gate; left open.
    """
    mem = m.memory

    def rd(a):
        return int.from_bytes(mem.read(a, 4), 'little')

    def wr(a, v):
        mem.write(a, v.to_bytes(4, 'little'))

    kclk = c.devices['sdmmc1'].clock_in('kclk')
    out = [kclk.hz]
    wr(SDMMC1 + SdHost.ICR, 0x1fe00fff)
    wr(SDMMC1 + SdHost.ARGR, 0)
    wr(SDMMC1 + SdHost.CMDR, SdHost.CPSMEN)          # CMD0, no response
    out += [rd(SDMMC1 + SdHost.STAR), rd(SDMMC1 + SdHost.CMDR)]
    wr(RCC_MP_AHB6ENSETR, SDMMC1EN)
    out += [kclk.hz, rd(SDMMC1 + SdHost.STAR), rd(SDMMC1 + SdHost.CMDR)]
    wr(RCC_MP_AHB6ENCLRR, SDMMC1EN)
    out.append(kclk.hz)
    wr(RCC_MP_AHB6ENSETR, SDMMC1EN)
    out.append(kclk.hz)
    return out


def _dk2_idma(c, host):
    """
    U453: SDMMC1's IDMA masters its dma-memory view (`SDMMC_DMA_VIEW`):
    SYSRAM through the TZMA1 port, the DDR through the TZC-400: closed
    at reset; region 0 secure read/write only, the value ST TF-A's
    stm32mp1_arch_security_setup() programs (TZC_REGION_S_RDWR, no
    NSAID); then, a test value no firmware is claimed to use, region 0
    also granting non-secure NSAID 0, which the IDMA's unspecified
    attributes are to the TZC (the attributes question: qemu:U456).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.peripheral import Attrs
    s, sec = c.views['secure'], Attrs(secure=True)
    tzc, ddr, sysram = 0x5C00_6000, 0xC000_0000, 0x2FFC_1000

    def rd(a, n=8):
        return s.read(a, n, attrs=sec)

    def wr(a, v):
        s.write(a, v.to_bytes(4, 'little'), attrs=sec)

    out = {'dma_link': [c.devices['sdmmc1'].props['dma-memory'],
                        c.views[dk2.SDMMC_DMA_VIEW].path]}
    sta = host.idma(1, sysram)
    out['sysram'] = [sta & IDMA_ERR, rd(sysram).decode()]
    # TZC gate keeper closed: the DDR answers a DECERR to the IDMA
    out['ddr_closed'] = host.idma(1, ddr) & IDMA_ERR
    # region 0 secure read/write only (TF-A's early value): a refused
    # non-secure access is RAZ/WI with ACTION 0, the block never lands
    wr(tzc + 0x110, 0xC000_0003)
    wr(tzc + 0x008, 3)
    out['ddr_secure_only'] = [host.idma(1, ddr) & IDMA_ERR,
                              rd(ddr) == bytes(8)]
    # plus NSAID 0 read/write (a test value): the block lands; and back
    # to the card
    wr(tzc + 0x114, 0x0001_0001)
    out['ddr_open'] = [host.idma(1, ddr) & IDMA_ERR, rd(ddr).decode()]
    s.write(ddr + 0x200, b'PYQEMU-U453-IDMA' * 32, attrs=sec)
    out['to_card'] = [host.idma(0x700000 // 512, ddr + 0x200, write=True) &
                      IDMA_ERR,
                      host.read(0x700000 // 512)[:16].decode()]
    return out


def test_dk2_sdcard():
    """DK2: media generated in the hook, read through SDMMC1."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        out = run_scenario('dk2', tmp, os.environ.get(SVD_ENV, ''),
                           'synthetic', local=False)
    link, view = out.pop('dma_link')
    assert link == view and link is not None, (link, view)
    # U454: gated (0 Hz, the CMD0 pending: STAR.CPSMACT, CMDR.CPSMEN),
    # then the HSI 64 MHz and the CMD0 sent (CMDSENT), off and on again
    cpsmact, cmdsent = 1 << 13, 1 << 7
    assert out.pop('kclk') == [0, cpsmact, SdHost.CPSMEN, 64_000_000,
                               cmdsent, 0, 0, 64_000_000], out
    assert out == {'regenerated': True, 'sdhc': False, 'lba1': 'EFI PART',
                   'size': 16 * MIB, 'sysram': [0, 'EFI PART'],
                   'ddr_closed': STA_IDMATE | STA_RXOVERR,
                   'ddr_secure_only': [0, True],
                   'ddr_open': [0, 'EFI PART'],
                   'to_card': [0, 'PYQEMU-U453-IDMA']}, out


test_dk2_sdcard.machine = True
test_dk2_sdcard.skip = _skip_svd


def scenario_make_card(m, tmp):
    cache, _e = make_cache(tmp)
    im = media.generate_media(m, small_layout(), cache,
                              directory=Path(tmp) / 'media')
    return {'path': str(im.path)}


def _spawn_dk2(build_args):
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    with board.Machine.spawn(
            target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
            pythonpath=[PKGDIR, SRCROOT, TESTS],
            build_args=build_args) as p:
        prop = p.qmp('qom-get', path='/machine/sdcard', property='drive')
        typ = p.qmp('qom-get', path='/machine/sdcard', property='type')
        blk = [n['node-name'] for n in p.qmp('query-named-block-nodes')]
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    assert (prop, typ) == (dk2.SDCARD_DRIVE, dk2.SDCARD_TYPE), (prop, typ)
    assert dk2.SDCARD_DRIVE in blk, blk


def test_dk2_build_sdcard():
    """DK2 build(sdcard={'path': ...}) through Machine.spawn build_args."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        path = run_scenario('make_card', tmp)['path']
        _spawn_dk2({'sdcard': {'path': path, 'format': 'qcow2'}})
        for bad in ({}, {'path': path, 'generate': {}}):
            try:
                dk2.build(None, sdcard=bad)
            except TypeError:
                pass
            else:
                raise AssertionError(f'sdcard={bad!r} accepted')
        # a generated card is a qcow2: another format is refused
        check_raises(ValueError, dk2.build, None,
                     sdcard={'generate': {}, 'format': 'raw'},
                     text='generate takes no format')


test_dk2_build_sdcard.machine = True
test_dk2_build_sdcard.skip = _skip_svd


#: GPIOB_IDR on the DK2 (U455): bit 7 is the microSD card detect (PB7)
GPIOB_IDR = 0x5000_3010


def _pb7(p):
    """GPIOB_IDR bit 7 of the spawned DK2 (HMP ``xp``, the CPU's view)."""
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1wx {GPIOB_IDR:#x}'})
    return int(out.split(':', 1)[1].split()[0], 16) >> 7 & 1


def _pb7_run(build_args, card):
    """
    PB7 of a spawned DK2 with ``build_args``: as built, then with a card
    (``card`` true) ejected, after a reset, its medium inserted again and
    after another reset; for an empty slot after a reset.
    """
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    sd = '/machine/' + dk2.SDCARD_CARD

    def reset(p):
        p.qmp('system_reset')
        assert p.events.wait('RESET', timeout=120) is not None

    with board.Machine.spawn(
            target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
            pythonpath=[PKGDIR, SRCROOT, TESTS],
            build_args=build_args) as p:
        out = [_pb7(p)]
        if card:
            p.qmp('eject', id=sd, force=True)
            out.append(_pb7(p))
            reset(p)
            out.append(_pb7(p))
            # the card's node outlives the eject: insert it again
            p.qmp('blockdev-insert-medium', id=sd,
                  **{'node-name': dk2.SDCARD_DRIVE})
            out.append(_pb7(p))
        reset(p)
        out.append(_pb7(p))
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    return out


def test_dk2_card_detect():
    """
    U455: the DK2's microSD card detect, PB7 active low (the pinned DTB's
    cd-gpios): GPIOB_IDR bit 7 reads 0 with a card in SDMMC1's slot and
    1 without, following the SDBus card-inserted output through an eject,
    its medium inserted again and system resets; an empty slot reads 1.
    """
    with tempfile.TemporaryDirectory(prefix='u455-') as tmp:
        path = run_scenario('make_card', tmp)['path']
        card = _pb7_run({'sdcard': {'path': path, 'format': 'qcow2'}},
                        True)
    assert card == [0, 1, 1, 0, 0], card
    empty = _pb7_run({}, False)
    assert empty == [1, 1], empty


test_dk2_card_detect.machine = True
test_dk2_card_detect.skip = _skip_svd


#: GPIOA_IDR on the DK2 (U472, D89): bit 14 is the USER button (PA14)
GPIOA_IDR = 0x5000_2010


def _pa14_run(build_args):
    """GPIOA_IDR bit 14 of a spawned DK2 with ``build_args``: as built,
    then after a system reset."""
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]

    def pa14(p):
        out = p.qmp('human-monitor-command',
                    **{'command-line': f'xp /1wx {GPIOA_IDR:#x}'})
        return int(out.split(':', 1)[1].split()[0], 16) >> 14 & 1

    with board.Machine.spawn(
            target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
            pythonpath=[PKGDIR, SRCROOT, TESTS],
            build_args=build_args) as p:
        out = [pa14(p)]
        p.qmp('system_reset')
        assert p.events.wait('RESET', timeout=120) is not None
        out.append(pa14(p))
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    return out


def test_dk2_user_button():
    """
    U472 (D89 1A): the DK2's USER button, PA14 active low with a
    pull-up (the pinned U-Boot DTS button-user): GPIOA_IDR bit 14 reads
    1 released (the default) and 0 when the board is built with it
    pressed, across a system reset.
    """
    assert dk2.USER_BUTTON == dk2.GpioPin('GPIOA', 14, active_low=True)
    assert _pa14_run({}) == [1, 1]
    assert _pa14_run({'pressed': ['user']}) == [0, 0]


test_dk2_user_button.machine = True
test_dk2_user_button.skip = _skip_svd


def _skip_ostl_machine():
    if os.environ.get('PYQEMU_OSTL_TEST') != '1':
        return 'PYQEMU_OSTL_TEST=1 is not set'
    return _skip_svd() or _skip_ostl()


def test_dk2_ostl_sdcard():
    """The real DK2 card: generated by a spawned build, read via SDMMC1."""
    with tempfile.TemporaryDirectory(prefix='u444-') as tmp:
        _spawn_dk2({'sdcard': {'generate': {'directory': tmp},
                               'snapshot': True}})
        names = sorted(p.name for p in Path(tmp).iterdir())
        out = run_scenario('dk2', tmp, os.environ.get(SVD_ENV, ''), 'ostl',
                           local=False)
        rec = json.loads((Path(tmp) / 'sdcard_stm32mp157c-dk2-optee'
                          '.manifest.json').read_text())
    assert names == ['sdcard_stm32mp157c-dk2-optee.lock',
                     'sdcard_stm32mp157c-dk2-optee.manifest.json',
                     'sdcard_stm32mp157c-dk2-optee.qcow2'], names
    assert out == {'regenerated': False, 'sdhc': True, 'lba1': 'EFI PART',
                   'size': 14338 * MIB}, out
    assert [x['source'] and x['source']['role']
            for x in rec['layout']['partitions']][:5] == \
        ['fsbl', 'fsbl', 'metadata', 'metadata', 'fip'], rec


test_dk2_ostl_sdcard.machine = True
test_dk2_ostl_sdcard.skip = _skip_ostl_machine


# --- child processes ---------------------------------------------------------

def child_main(argv):
    """
    Run scenario ``argv[0]`` in this (child) process and print its JSON
    result: with ``argv[1] == 'local'`` inside a ready `Machine.local`
    (``scenario_<name>(m, *args)``), else on its own
    (``scenario_<name>(*args)``, which makes its machine).
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Machine
    name, mode, args = argv[0], argv[1], argv[2:]
    fn = globals()[f'scenario_{name}']
    if mode == 'local':
        def build(m):
            m.add_cpu('cortex-a15-arm-cpu')
            m.add_ram('ram', 0, 0x10000)

        with Machine.local('arm', build) as m:
            out = fn(m, *args)
    else:
        out = fn(*args)
    print(json.dumps(out))


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def run_scenario(name, *args, local=True, timeout=600):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    script = ('import sys, test_media; '
              'test_media.child_main(sys.argv[1:])')
    proc = subprocess.run([sys.executable, '-c', script, name,
                           'local' if local else 'own', *map(str, args)],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only and args.only not in name:
            continue
        machine = getattr(fn, 'machine', False)
        if PKGDIR and not machine:
            # the pure tests run in the pyqemu-media test, not twice
            continue
        reason = _skip_machine() if machine else None
        if reason is None and getattr(fn, 'skip', None) is not None:
            reason = fn.skip()
        if reason:
            print(f'SKIP {name}: {reason}')
            continue
        try:
            fn()
            ran += 1
            print(f'PASS {name}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
