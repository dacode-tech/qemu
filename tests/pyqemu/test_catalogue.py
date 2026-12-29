#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The SVD/DTS resolve, hash and cache stage (pyqemu U260, OC4).
#
# pyqemu.catalogue loads the pinned-input catalogue, resolves inputs
# with sha256 checks (fetching an absent one from its pinned URL),
# caches the pre-processed SVD and compiles DTS to a cached DTB with
# cpp and dtc -@.  The tests use synthetic inputs behind file:// URLs
# and stub cpp/dtc scripts, so they need no network, no system dtc, no
# QEMU build and no extension.  One test also runs the system cpp, if
# present, with the stub dtc.  With PYQEMU_ONLINE_TEST=1 one more test
# fetches the committed STM32F405 SVD into a temporary cache.  The
# firmware-archive tests build small tar.gz files; none needs the real
# ST OpenSTLinux archive.  With PYQEMU_OSTL_TEST=1 and that archive
# seeded in the user state cache, one more test extracts all of its
# pinned members into the user cache (no fetch, nothing in the tree).
#
# Usage: test_catalogue.py [unittest args]
# Importing pyqemu imports qemu.qmp; the vendored wheel under
# python/wheels is put on the path for it.

"""The SVD/DTS resolve, hash and cache stage (pyqemu U260)."""

import dataclasses
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python'),
                os.path.join(SRCDIR, 'python', 'wheels',
                             'qemu_qmp-0.0.6-py3-none-any.whl')]

# pylint: disable=wrong-import-position,missing-function-docstring
from pyqemu import catalogue as cat  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    DtsCompileError, Provenance, ProvenanceError)

STM32_SHA = '261c70ebbeb17bc982abc7d3c8e257b78e5a89457ddf2d9655bf2f2502f95134'
STM32MP157_SHA = \
    '141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f'
STM32MP1_ZIP_SHA = \
    'f758a3f2f8c734812850086e0894035efdea39a9ff2266a6c8996d16970a6897'
OSTL_SHA = '4f70ec442d8e5caf13c56c906fd115ebd127c06862e2535658f3b840d3a09b38'
OSTL_NAME = \
    'FLASH-stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06.tar.gz'
OSTL_PREFIX = \
    'stm32mp1-openstlinux-6.18-yocto-wrynose-mpu-v26.11.06/images/stm32mp1/'
OSTL_PINS = (    # sha256 prefix and size per role, in OSTL_ROLES order
    ('dd2f3a8a64e8', 229835), ('45683213db5f', 490),
    ('7da57045756e', 2037510), ('40f67e4c126c', 1041),
    ('791e75b1f07b', 44), ('3c08927184cf', 94232),
    ('90a9d0611b2f', 487424), ('15ef4e3efb0d', 1330824),
    ('21154beb9c75', 124200), ('60bc344871d4', 9744960),
    ('8a1a2d7319d5', 9744896), ('b46c35a808bc', 122737),
    ('9e09f1923565', 120), ('50c1f4b793ee', 1173),
    ('eb0e4ecee6d3', 67108864), ('74ccdf8e7ea0', 16777216),
    ('daac9bb08648', 557473792), ('a18a0a296de5', 62939136),
    ('4a3a3253a836', 912084), ('922ccefc3e6d', 7232280),
    ('74ef4a18f99c', 12805752), ('facd3824ab29', 20422))
OSTL_ROLES = (
    'fsbl', 'fw-config', 'fip', 'fip-manifest', 'optee-header',
    'optee-pager', 'optee-pageable', 'uboot', 'uboot-dtb', 'kernel',
    'kernel-zimage', 'dtb', 'metadata', 'flashlayout', 'bootfs', 'vendorfs',
    'rootfs', 'userfs', 'fsbl-elf', 'bl32-elf', 'uboot-elf', 'bl2-dts')

RECORD = {
    'revision': 'v1', 'licence': 'Apache-2.0',
    'licence_source': 'https://example.invalid/LICENSE',
    'copyright': 'Example', 'provenance': 'synthetic test input',
    'reviewed_by': 'test', 'reviewed_date': '2026-12-19',
}

STUB_CPP = r'''#!{python}
import os, re, sys
VERSION = {version!r}
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
if args == ['--version']:
    print(VERSION)
    sys.exit(0)
with open(os.path.join(here, 'calls.log'), 'a') as f:
    f.write('cpp ' + ' '.join(args) + '\n')
incs, defs, out, deps, src = [], [], None, None, args[-1]
i = 0
while i < len(args) - 1:
    a = args[i]
    if a in ('-I', '-o', '-MF', '-MT', '-x'):
        if a == '-I':
            incs.append(args[i + 1])
        elif a == '-o':
            out = args[i + 1]
        elif a == '-MF':
            deps = args[i + 1]
        i += 2
        continue
    if a.startswith('-D'):
        defs.append(a[2:])
    i += 1
read = []
def load(path):
    read.append(os.path.abspath(path))
    text = open(path).read()
    if 'CPP_FAIL' in text:
        sys.stderr.write('stub-cpp: error: CPP_FAIL in ' + path + '\n')
        sys.exit(1)
    res = []
    for line in text.splitlines():
        m = re.match(r'#include "(.*)"', line)
        if not m:
            res.append(line)
            continue
        for d in [os.path.dirname(path)] + incs:
            p = os.path.join(d, m.group(1))
            if os.path.exists(p):
                res.append(load(p))
                break
        else:
            sys.stderr.write('stub-cpp: ' + m.group(1) + ': not found\n')
            sys.exit(1)
    return '\n'.join(res)
text = load(src)
with open(out, 'w') as f:
    f.write(text + '\n/* defines: ' + ' '.join(defs) + ' */\n')
if not os.environ.get('STUB_CPP_NO_DEPS') and 'NO_DEPS' not in text:
    with open(deps, 'w') as f:
        f.write('pyqemu-dts: ' + ' \\\n '.join(
            p.replace(' ', '\\ ') for p in read) + '\n')
'''

STUB_DTC = r'''#!{python}
import hashlib, os, sys
VERSION = {version!r}
here = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
if args == ['--version']:
    print(VERSION)
    sys.exit(0)
with open(os.path.join(here, 'calls.log'), 'a') as f:
    f.write('dtc ' + ' '.join(args) + '\n')
assert args[0] == '-@', args
out = args[args.index('-o') + 1]
text = open(args[-1], 'rb').read()
if b'DTC_FAIL' in text:
    sys.stderr.write('stub-dtc: ERROR: DTC_FAIL\n')
    sys.exit(2)
if b'DTC_NOOUT' in text:
    sys.exit(0)
with open(out, 'wb') as f:
    if b'DTC_GARBAGE' in text:
        f.write(b'garbage')
    else:
        f.write(b'\xd0\x0d\xfe\xed' + hashlib.sha256(text).digest())
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


def toml_entry(rec):
    lines = ['[[inputs]]']
    for k, v in rec.items():
        if k != 'members':
            lines.append(f'{k} = {json.dumps(v)}')
    for m in rec.get('members', ()):
        lines.append('[[inputs.members]]')
        lines += [f'{k} = {json.dumps(v)}' for k, v in m.items()]
    return '\n'.join(lines) + '\n'


def member(role, path, data, **kw):
    return {'role': role, 'path': path, 'sha256': sha(data),
            'size': len(data), **kw}


def files_under(root):
    """Every file below ``root`` (none when it does not exist)."""
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob('*')
                  if not p.is_dir())


def make_tar(path, files, mode='w:gz'):
    """
    Write a tar archive: ``files`` are ``(name, bytes)`` for regular
    files or ``(name, tarfile type, linkname)`` for other entries.
    """
    with tarfile.open(path, mode) as tar:
        for f in files:
            info = tarfile.TarInfo(f[0])
            if len(f) == 2:
                info.size = len(f[1])
                tar.addfile(info, io.BytesIO(f[1]))
            else:
                info.type, info.linkname = f[1], f[2]
                tar.addfile(info)
    return Path(path).read_bytes()


def toml(entries, version=1):
    return f'catalogue_version = {version}\n\n' + '\n'.join(
        toml_entry(e) for e in entries)


# Files that may live in pyqemu/machines: metadata, build glue and
# machine sources.  Anything else, and any file matching a pinned input
# hash, is vendored input (D22).
MACHINE_SOURCE_NAMES = frozenset({'catalogue.toml', 'meson.build'})
MACHINE_SOURCE_SUFFIXES = ('.py', '.S')


def machine_source_violations(mdir, pins):
    bad = []
    for p in sorted(mdir.iterdir()):
        if p.name == '__pycache__':
            continue
        if not (p.is_file() and
                (p.name in MACHINE_SOURCE_NAMES or
                 p.name.endswith(MACHINE_SOURCE_SUFFIXES))):
            bad.append(p.name)
        elif hashlib.sha256(p.read_bytes()).hexdigest() in pins:
            bad.append(p.name)
    return bad


class Fixture(unittest.TestCase):
    """A temp dir with an upstream dir of inputs and a catalogue."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='pyqemu-cat-test-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.up = self.tmp / 'upstream'
        self.up.mkdir()
        self.entries = []

    def add(self, entry_id, kind, data, name=None, **extra):
        name = name or entry_id
        (self.up / name).parent.mkdir(parents=True, exist_ok=True)
        (self.up / name).write_bytes(data)
        rec = {'id': entry_id, 'kind': kind,
               'url': (self.up / name).as_uri(), 'sha256': sha(data),
               'size': len(data), **RECORD, **extra}
        self.entries.append(rec)
        return rec

    def catalogue(self):
        path = self.tmp / 'catalogue.toml'
        path.write_text(toml(self.entries))
        return cat.load_catalogue(path)

    def cache(self, name='cache', **kw):
        return cat.InputCache.project(self.tmp / name,
                                      catalogue=self.catalogue(), **kw)


class CatalogueTest(Fixture):
    def test_committed_catalogue(self):
        c = cat.load_catalogue()
        self.assertEqual(c.version, 1)
        e = c.get('stm32f405-svd')
        self.assertEqual(e.kind, 'svd')
        self.assertEqual(e.sha256, STM32_SHA)
        self.assertEqual(e.size, 2164865)
        self.assertEqual(e.revision,
                         'c65f8551e57c770344d229dcaa0bf838fa29aff4')
        self.assertIn(e.revision, e.url)
        self.assertEqual(e.path, 'STM32F405.svd')
        self.assertIn('no grant to redistribute', e.licence)
        self.assertIn('do not vendor', e.licence)
        self.assertIn('License.html', e.licence_source)
        self.assertIn('data/STMicro/STM32F405.svd', e.provenance)
        self.assertEqual(e.copyright, 'STMicroelectronics International N.V.')
        self.assertEqual(e.reviewed_date, '2026-12-19')
        self.assertEqual(cat.default_catalogue_path(),
                         Path(SRCDIR, 'pyqemu', 'machines',
                              'catalogue.toml'))

    def test_committed_stm32mp157_svd(self):
        # D76 (U368): the official ST archive is the source; the entry
        # pins the extracted STM32MP157x.svd v1.7 member, and records
        # the archive's own hash, size and member path
        e = cat.load_catalogue().get('stm32mp157-svd')
        self.assertEqual(e.kind, 'svd')
        self.assertEqual(e.sha256, STM32MP157_SHA)
        self.assertEqual(e.size, 5123859)
        self.assertEqual(e.path, 'STM32MP157x.svd')
        self.assertEqual(e.url,
                         'https://www.st.com/resource/en/svd/stm32mp1-svd.zip')
        self.assertIn('Apache-2.0', e.licence)
        self.assertIn('2024 STMicroelectronics', e.copyright)
        for text in (STM32MP1_ZIP_SHA, '1257897 bytes',
                     'STM32MP1_svd/STM32MP1_svd_v1.1/STM32MP157x.svd'):
            self.assertIn(text, e.provenance)
        self.assertEqual((e.reviewed_by, e.reviewed_date),
                         ('user', '2026-12-24'))
        self.assertIn('never for svd entries', e.notes)
        # the pinned member resolves from a seeded cache without a fetch
        data = b'not the SVD'
        ic = cat.InputCache.project(self.tmp / 'mp1', allow_fetch=False)
        with self.assertRaises(ProvenanceError) as cm:
            ic.resolve('stm32mp157-svd')
        self.assertIn('fetching is disabled', str(cm.exception))
        slot = ic.input_path(e)
        self.assertEqual(slot, self.tmp / 'mp1' / 'inputs' / 'sha256' /
                         STM32MP157_SHA / 'STM32MP157x.svd')
        slot.parent.mkdir(parents=True)
        slot.write_bytes(data)
        with self.assertRaises(ProvenanceError) as cm:
            ic.resolve('stm32mp157-svd')
        self.assertIn('the catalogue pins 5123859', str(cm.exception))

    def test_committed_openstlinux(self):
        # U398 (D22, D74/G1): the user-pinned ST OpenSTLinux Starter
        # Package 7.0.0 archive with its SD-card boot set members
        e = cat.load_catalogue().get('stm32mp1-openstlinux')
        self.assertEqual(e.kind, 'firmware')
        self.assertEqual((e.sha256, e.size), (OSTL_SHA, 1174220502))
        self.assertEqual(e.path, OSTL_NAME)
        self.assertEqual(
            e.url, 'https://www.st.com/cloudfront/publish/'
            'STM32MP1_OpenSTLinux_Starter_Package/7.0.0/en/' + OSTL_NAME)
        for text in ('7.0.0', 'wrynose', '6.18.37', 'st-image-weston'):
            self.assertIn(text, e.revision)
        self.assertEqual(e.licence_source,
                         'https://wiki.st.com/stm32mpu/wiki/'
                         'OpenSTLinux_licenses')
        self.assertIn('do not vendor', e.licence)
        self.assertEqual((e.reviewed_by, e.reviewed_date),
                         ('user', '2026-12-28'))
        self.assertIn('login', e.notes)
        self.assertEqual(e.includes + e.overlays, ())
        self.assertEqual(tuple(m.role for m in e.members), OSTL_ROLES)
        self.assertTrue(all(m.path.startswith(OSTL_PREFIX)
                            for m in e.members))
        self.assertEqual(
            (e.member('fsbl').path, e.member('fsbl').sha256,
             e.member('fsbl').size),
            (OSTL_PREFIX + 'arm-trusted-firmware/'
             'tf-a-stm32mp157c-dk2-optee-sdcard.stm32',
             'dd2f3a8a64e8beac6a45796d8ecb3bde092f04e18f0dcb5ef9ac3a288babba81',
             229835))
        rootfs = e.member(OSTL_PREFIX + 'st-image-weston-openstlinux-weston-'
                          'stm32mp1.splitted-rootfs.ext4')
        self.assertEqual(
            (rootfs.role, rootfs.sha256, rootfs.size),
            ('rootfs',
             'daac9bb086488a27fbd3883ef825c7153d54d99394f21431e61e47ed78ea97f2',
             557473792))
        self.assertEqual(e.member('metadata').size, 120)
        self.assertEqual(
            tuple((m.sha256[:12], m.size) for m in e.members),
            OSTL_PINS)
        # seeded-cache resolution without the real archive or a fetch
        ic = cat.InputCache.project(self.tmp / 'fw', allow_fetch=False)
        for call in (lambda: ic.resolve('stm32mp1-openstlinux'),
                     lambda: ic.member('stm32mp1-openstlinux', 'fsbl')):
            with self.assertRaises(ProvenanceError) as cm:
                call()
            self.assertIn('fetching is disabled', str(cm.exception))
        slot = ic.input_path(e)
        self.assertEqual(slot, self.tmp / 'fw' / 'inputs' / 'sha256' /
                         OSTL_SHA / OSTL_NAME)
        slot.parent.mkdir(parents=True)
        slot.write_bytes(b'not the archive')
        with self.assertRaises(ProvenanceError) as cm:
            ic.resolve('stm32mp1-openstlinux')
        self.assertIn('the catalogue pins 1174220502', str(cm.exception))
        mslot = ic.member_path(e, 'fsbl')
        self.assertEqual(mslot, self.tmp / 'fw' / 'inputs' / 'sha256' /
                         e.member('fsbl').sha256 /
                         'tf-a-stm32mp157c-dk2-optee-sdcard.stm32')
        mslot.parent.mkdir(parents=True)
        mslot.write_bytes(b'not the FSBL')
        with self.assertRaises(ProvenanceError) as cm:
            ic.member(e, 'fsbl')
        self.assertIn('the catalogue pins 229835', str(cm.exception))

    def test_no_svd_vendored(self):
        # metadata, build glue and sources only: no input bytes (D22)
        mdir = Path(SRCDIR, 'pyqemu', 'machines')
        names = sorted(p.name for p in mdir.iterdir()
                       if p.name != '__pycache__')
        self.assertIn('catalogue.toml', names)
        self.assertIn('meson.build', names)
        pins = {e.sha256 for e in cat.load_catalogue()}
        pins |= {m.sha256 for e in cat.load_catalogue() for m in e.members}
        self.assertEqual(machine_source_violations(mdir, pins), [])

    def test_no_vendoring_rule(self):
        mdir = self.tmp / 'machines'
        mdir.mkdir()
        for name in ('catalogue.toml', 'meson.build', 'machine.py',
                     'stub.S'):
            (mdir / name).write_bytes(b'source\n')
        pins = {sha(b'vendored svd')}
        self.assertEqual(machine_source_violations(mdir, pins), [])
        for name, data in (('STM32.svd', b'<device/>'),
                           ('firmware.bin', b'\0'),
                           ('stub.o', b'\x7fELF'),
                           ('archive.gz', b'\x1f\x8b')):
            (mdir / name).write_bytes(data)
        self.assertEqual(machine_source_violations(mdir, pins),
                         ['STM32.svd', 'archive.gz', 'firmware.bin',
                          'stub.o'])
        for name in ('STM32.svd', 'firmware.bin', 'stub.o', 'archive.gz'):
            (mdir / name).unlink()
        (mdir / 'machine.py').write_bytes(b'vendored svd')
        self.assertEqual(machine_source_violations(mdir, pins),
                         ['machine.py'])

    def test_valid(self):
        self.add('a-svd', 'svd', b'<device/>')
        self.add('inc', 'dts', b'/* inc */', name='sub/inc.dtsi',
                 path='sub/inc.dtsi')
        self.add('ov', 'overlay', b'/* ov */', includes=['inc'])
        self.add('board', 'dts', b'/dts-v1/;', includes=['inc'],
                 overlays=['ov'], notes='n')
        c = self.catalogue()
        self.assertEqual(len(c), 4)
        self.assertIn('board', c)
        self.assertEqual(c.get('board').overlays, ('ov',))
        self.assertEqual(c.get('inc').path, 'sub/inc.dtsi')
        self.assertEqual(c.get('a-svd').path, 'a-svd')
        with self.assertRaises(ProvenanceError):
            c.get('nope')

    def bad(self, text):
        with self.assertRaises(ProvenanceError) as cm:
            cat.parse_catalogue(text, origin='t')
        return str(cm.exception)

    def entry(self, **kw):
        rec = {'id': 'x', 'kind': 'svd', 'url': 'https://e.invalid/x.svd',
               'sha256': '0' * 64, 'size': 1, **RECORD}
        rec.update(kw)
        return {k: v for k, v in rec.items() if v is not None}

    def test_invalid(self):
        self.assertIn('licence', self.bad(toml([self.entry(licence=None)])))
        for field in ('licence_source', 'copyright', 'provenance',
                      'reviewed_by', 'reviewed_date', 'sha256', 'url',
                      'revision', 'size'):
            self.bad(toml([self.entry(**{field: None})]))
        self.bad(toml([self.entry(licence='  ')]))
        self.bad(toml([self.entry(sha256='A' * 64)]))
        self.bad(toml([self.entry(sha256='0' * 63)]))
        self.bad(toml([self.entry(kind='dtb')]))
        self.bad(toml([self.entry(size=0)]))
        self.bad(toml([self.entry(size=True)]))
        self.bad(toml([self.entry(id='Bad/Id')]))
        self.bad(toml([self.entry(url='ftp://e.invalid/x')]))
        self.bad(toml([self.entry(reviewed_date='19.12.2026')]))
        self.bad(toml([self.entry(path='../x')]))
        self.bad(toml([self.entry(path='/x')]))
        for path in ('a"b', 'a\nb', 'a\x01b', 'a\\b', 'a b', 'a//b', 'a/',
                     "a'b", 'a/./b'):
            self.assertIn('path', self.bad(toml([self.entry(path=path)])))
        # a URL basename is checked like an explicit path
        self.bad(toml([self.entry(url='https://e.invalid/a%22b.svd')]))
        self.assertIn('malformed url',
                      self.bad(toml([self.entry(url='http://[::1/x.svd')])))
        self.bad(toml([self.entry(reviewed_date='20261219')]))
        self.bad(toml([self.entry(reviewed_date='2026-12-19T00:00')]))
        self.bad(toml([self.entry()]).replace('catalogue_version = 1',
                                              'catalogue_version = 1.0'))
        self.bad(toml([self.entry()]).replace('catalogue_version = 1',
                                              'catalogue_version = true'))
        self.bad(toml([self.entry(extra='?')]))
        self.bad(toml([self.entry(includes=['x'])]))
        self.assertIn('duplicate',
                      self.bad(toml([self.entry(), self.entry()])))
        self.bad(toml([self.entry(kind='dts', overlays=['nope'])]))
        self.bad(toml([self.entry(kind='dts', includes=['y']),
                       self.entry(id='y', kind='svd')]))
        self.bad(toml([self.entry()], version=2))
        self.bad('catalogue_version = 1\nfoo = 1\n')
        self.bad('catalogue_version = ')
        with self.assertRaises(ProvenanceError):
            cat.load_catalogue(self.tmp / 'missing.toml')

    def test_invalid_members(self):
        good = {'role': 'fsbl', 'path': 'd/a.bin', 'sha256': '1' * 64,
                'size': 2}

        def fw(*members, **kw):
            rec = self.entry(kind='firmware', url='https://e.invalid/a.tgz',
                             **kw)
            if members != (None,):
                rec['members'] = [dict(m) for m in members]
            return toml([rec])

        c = cat.parse_catalogue(fw(good, dict(good, role='b', path='d/b')))
        e = c.get('x')
        self.assertEqual([m.role for m in e.members], ['fsbl', 'b'])
        self.assertEqual(e.member('d/b').name, 'b')
        with self.assertRaises(ProvenanceError):
            e.member('nope')
        self.assertIn('members', self.bad(fw(None)))
        self.assertIn('members', self.bad(fw()))
        for kind in ('svd', 'dts', 'overlay'):
            self.assertIn('no members', self.bad(toml([dict(
                self.entry(kind=kind), members=[good])])))
        self.assertIn('duplicate role',
                      self.bad(fw(good, dict(good, path='d/c'))))
        self.assertIn('duplicate path',
                      self.bad(fw(good, dict(good, role='c'))))
        self.assertIn('unknown field', self.bad(fw(dict(good, mode='x'))))
        # a role spelled like another member's path is ambiguous
        self.assertIn('also the path', self.bad(
            fw(dict(good, path='kernel'), dict(good, role='kernel',
                                               path='d/k'))))
        self.assertIn('also the path', self.bad(
            fw(dict(good, role='kernel', path='d/k'),
               dict(good, role='b', path='kernel'))))
        self.assertEqual(cat.parse_catalogue(fw(dict(good, role='a',
                                                     path='a')))
                         .get('x').member('a').path, 'a')
        for key in ('role', 'path', 'sha256', 'size'):
            m = dict(good)
            del m[key]
            self.assertIn('missing', self.bad(fw(m)))
        for bad in ({'role': 'Bad'}, {'role': ''}, {'sha256': 'A' * 64},
                    {'size': 0}, {'size': True}, {'size': '2'},
                    {'path': '../a'}, {'path': '/a'}, {'path': 'a/./b'},
                    {'path': 'a//b'}, {'path': 'a b'}):
            self.bad(fw(dict(good, **bad)))
        self.assertIn('expected a table', self.bad(
            fw(None).replace('[[inputs]]', '[[inputs]]\nmembers = [1]')))
        self.assertIn('no includes',
                      self.bad(fw(good, includes=['y'])))

    def test_toml_date(self):
        text = toml([self.entry()]).replace('"2026-12-19"', '2026-12-19')
        c = cat.parse_catalogue(text)
        self.assertEqual(c.get('x').reviewed_date, '2026-12-19')

    def test_immutable(self):
        self.add('a', 'svd', b'x')
        c = self.catalogue()
        self.assertIs(cat.load_catalogue(c), c)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            c.entries = ()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            c.get('a').sha256 = '1' * 64
        self.assertIsInstance(c.entries, tuple)
        ic = self.cache()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ic.root = self.tmp

    def test_no_mutable_module_state(self):
        for name, value in vars(cat).items():
            if name.startswith('__'):
                continue
            self.assertNotIsInstance(value, (list, dict, set, bytearray),
                                     name)


class LocationTest(Fixture):
    def test_user_state_root(self):
        self.assertEqual(cat.user_state_root({'XDG_STATE_HOME': '/s',
                                              'HOME': '/h'}),
                         Path('/s/qemu'))
        self.assertEqual(cat.user_state_root({'XDG_STATE_HOME': 'rel',
                                              'HOME': '/h'}),
                         Path('/h/.local/state/qemu'))
        self.assertEqual(cat.user_state_root({'HOME': '/h'}),
                         Path('/h/.local/state/qemu'))

    def test_user_and_project(self):
        self.add('a', 'svd', b'abc')
        c = self.catalogue()
        env = {'XDG_STATE_HOME': str(self.tmp / 'state'), 'HOME': '/none'}
        user = cat.InputCache.user(env=env, catalogue=c)
        self.assertEqual(user.scope, 'user')
        self.assertEqual(user.root, self.tmp / 'state' / 'qemu')
        r = user.resolve('a')
        self.assertEqual(r.path, self.tmp / 'state' / 'qemu' / 'inputs' /
                         'sha256' / sha(b'abc') / 'a')
        env = {'HOME': str(self.tmp / 'home')}
        user = cat.InputCache.user(env=env, catalogue=c)
        self.assertTrue(user.resolve('a').path.is_relative_to(
            self.tmp / 'home' / '.local' / 'state' / 'qemu'))
        proj = cat.InputCache.project(self.tmp / 'proj', catalogue=c)
        self.assertEqual(proj.scope, 'project')
        self.assertTrue(proj.resolve('a').path.is_relative_to(
            self.tmp / 'proj'))

    def test_source_tree_refused(self):
        self.add('a', 'svd', b'abc')
        c = self.catalogue()
        tree = self.tmp / 'qemu-src'
        tree.mkdir()
        for bad in (tree, tree / 'build' / 'cache'):
            with self.assertRaises(ProvenanceError):
                cat.InputCache.project(bad, catalogue=c, source_root=tree)
        with self.assertRaises(ProvenanceError):
            cat.InputCache.user(env={'XDG_STATE_HOME': str(tree)},
                                catalogue=c, source_root=tree)
        with self.assertRaises(ProvenanceError):
            cat.InputCache.project(self.tmp / 'ok', catalogue=c,
                                   source_root=tree,
                                   source_dirs=[tree / 'svd'])
        ic = cat.InputCache.project(self.tmp / 'ok', catalogue=c,
                                    source_root=tree)
        (tree / 'a').write_bytes(b'abc')
        with self.assertRaises(ProvenanceError):
            ic.resolve('a', local=tree / 'a')
        self.assertFalse((tree / 'build').exists())
        with self.assertRaises(TypeError):
            cat.InputCache.project(self.tmp / 'ok', catalogue=c,
                                   source_root=tree,
                                   source_dirs=str(self.tmp / 'svd'))
        # no guard when source_root is None
        cat.InputCache.project(tree / 'c', catalogue=c, source_root=None)

    def test_default_guard_is_this_tree(self):
        self.assertEqual(cat.qemu_source_root(), Path(SRCDIR))
        with self.assertRaises(ProvenanceError):
            cat.InputCache.project(Path(SRCDIR, 'build-pyqemu-cache'))
        self.assertFalse(Path(SRCDIR, 'build-pyqemu-cache').exists())


class SvdTest(Fixture):
    def setUp(self):
        super().setUp()
        self.data = b'<device><name>X</name></device>\n'
        self.add('x-svd', 'svd', self.data, name='X.svd', path='X.svd')
        self.calls = []

    def processor(self, data):
        self.calls.append(data)
        return 'processed:' + sha(data)

    def test_fetch_into_cache(self):
        ic = self.cache()
        r = ic.resolve('x-svd')
        self.assertEqual(r.origin, 'fetched')
        self.assertEqual(r.path, ic.root / 'inputs' / 'sha256' /
                         sha(self.data) / 'X.svd')
        self.assertEqual(r.path.read_bytes(), self.data)
        self.assertEqual([p.name for p in r.path.parent.iterdir()],
                         ['X.svd'])
        self.assertEqual(ic.resolve('x-svd').origin, 'cache')
        prov = r.provenance('/device')
        self.assertEqual((prov.source, prov.source_id, prov.catalog_sha256),
                         ('svd', 'x-svd', sha(self.data)))

    def test_local_source_verified(self):
        src = self.tmp / 'project-svd'
        src.mkdir()
        (src / 'X.svd').write_bytes(self.data)
        ic = self.cache(source_dirs=[src])
        r = ic.resolve('x-svd')
        self.assertEqual((r.origin, r.path), ('local', src / 'X.svd'))
        self.assertFalse((ic.root / 'inputs').exists())
        (src / 'X.svd').write_bytes(self.data.replace(b'X', b'Y'))
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd')
        (src / 'X.svd').write_bytes(self.data + b' ')
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd')
        other = self.tmp / 'explicit.svd'
        other.write_bytes(self.data)
        self.assertEqual(ic.resolve('x-svd', local=other).path, other)
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd', local=self.tmp / 'missing.svd')

    def test_cached_input_tampered(self):
        ic = self.cache()
        r = ic.resolve('x-svd')
        r.path.write_bytes(b'tampered')
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd')

    def test_fetch_mismatch_and_failure(self):
        (self.up / 'X.svd').write_bytes(self.data.replace(b'X', b'Z'))
        ic = self.cache()
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd')
        (self.up / 'X.svd').unlink()
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd')
        self.assertFalse((ic.root / 'inputs').exists())
        ic = self.cache(allow_fetch=False)
        (self.up / 'X.svd').write_bytes(self.data)
        with self.assertRaises(ProvenanceError):
            ic.resolve('x-svd')

    def test_processed_cache(self):
        ic = self.cache()
        a = ic.svd_artifact('x-svd', self.processor, name='regs',
                            version='1')
        self.assertTrue(a.rebuilt)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0], self.data)
        self.assertEqual(a.text, 'processed:' + sha(self.data))
        self.assertEqual(a.read_bytes(), a.data)
        self.assertEqual(a.path.parent.parent,
                         ic.root / 'svd' / 'x-svd' / 'regs')
        self.assertEqual(a.path.name, 'artifact')
        rec = json.loads((a.path.parent / 'record.json').read_text())
        self.assertEqual(rec['input_sha256'], sha(self.data))
        self.assertEqual(rec['catalog_id'], 'x-svd')
        self.assertEqual(rec['processor'], 'regs')
        self.assertEqual(rec['processor_version'], '1')
        self.assertEqual(rec['artifact_type'], 'text')
        self.assertEqual(rec['artifact_sha256'], sha(a.read_bytes()))
        self.assertEqual(dict(a.record), rec)
        with self.assertRaises(TypeError):
            a.record['x'] = 1
        self.assertEqual(sorted(p.name for p in a.path.parent.iterdir()),
                         ['artifact', 'record.json'])

        b = ic.svd_artifact('x-svd', self.processor, name='regs',
                            version='1')
        self.assertFalse(b.rebuilt)
        self.assertEqual(len(self.calls), 1)
        v2 = ic.svd_artifact('x-svd', self.processor, name='regs',
                             version='2')
        self.assertEqual(len(self.calls), 2)
        # versions use separate slots and do not evict each other
        self.assertNotEqual(v2.path, a.path)
        self.assertFalse(ic.svd_artifact('x-svd', self.processor,
                                         name='regs', version='1').rebuilt)
        a.path.write_bytes(b'corrupt')
        c = ic.svd_artifact('x-svd', self.processor, name='regs',
                            version='1')
        self.assertTrue(c.rebuilt)
        self.assertEqual(c.text, 'processed:' + sha(self.data))

    def test_artifact_changed_after_return(self):
        ic = self.cache()
        a = ic.svd_artifact('x-svd', self.processor, name='regs',
                            version='1')
        good = a.data
        a.path.write_bytes(b'another build')
        self.assertEqual(a.data, good)
        with self.assertRaises(ProvenanceError):
            a.read_bytes()
        a.path.unlink()
        with self.assertRaises(ProvenanceError):
            a.read_bytes()
        b = ic.svd_artifact('x-svd', self.processor, name='regs',
                            version='1')
        self.assertTrue(b.rebuilt)
        self.assertEqual(b.data, good)
        self.assertEqual(b.read_bytes(), good)

    def test_svd_change_rebuilds(self):
        ic = self.cache()
        ic.svd_artifact('x-svd', self.processor, name='regs', version='1')
        new = self.data.replace(b'X', b'W')
        (self.up / 'X.svd').write_bytes(new)
        self.entries[0].update(sha256=sha(new), size=len(new))
        ic2 = self.cache()
        a = ic2.svd_artifact('x-svd', lambda d: d[::-1], name='regs',
                             version='1')
        self.assertTrue(a.rebuilt)
        self.assertEqual(a.record['input_sha256'], sha(new))
        self.assertEqual(a.read_bytes(), new[::-1])
        self.assertEqual(a.record['artifact_type'], 'bytes')
        self.assertTrue(ic2.svd_artifact('x-svd', lambda d: b'', name='regs',
                                         version='1').rebuilt is False)

    def test_processor_errors(self):
        ic = self.cache()

        def boom(_data):
            raise RuntimeError('boom')

        with self.assertRaises(RuntimeError):
            ic.svd_artifact('x-svd', boom, name='regs', version='1')
        self.assertFalse((ic.root / 'svd').exists())
        with self.assertRaises(TypeError):
            ic.svd_artifact('x-svd', lambda d: 1, name='regs', version='1')
        with self.assertRaises(ValueError):
            ic.svd_artifact('x-svd', self.processor, name='../x',
                            version='1')
        self.add('d', 'dts', b'/dts-v1/;')
        with self.assertRaises(ProvenanceError):
            self.cache().svd_artifact('d', self.processor, name='r',
                                      version='1')


class DtsTest(Fixture):
    def setUp(self):
        super().setUp()
        self.add('inc', 'dts', b'/* inc */\n', name='inc.dtsi',
                 path='dt/inc.dtsi')
        self.add('ov', 'overlay', b'&n { status = "okay"; };\n',
                 name='b.overlay', path='b.overlay')
        self.add('board', 'dts',
                 b'/dts-v1/;\n#include "dt/inc.dtsi"\n#include "user.h"\n'
                 b'/ { n: node {}; };\n', name='board.dts',
                 path='board.dts', includes=['inc'])
        self.user_inc = self.tmp / 'user include'
        self.user_inc.mkdir()
        (self.user_inc / 'user.h').write_text('/* user */\n')
        self.tools = self.stubs('bin')

    def stubs(self, name, cpp_version='stub cpp 1', dtc_version='DTC 1.0'):
        d = self.tmp / name
        d.mkdir(exist_ok=True)
        for tool, text, version in (('cpp', STUB_CPP, cpp_version),
                                    ('dtc', STUB_DTC, dtc_version)):
            p = d / tool
            p.write_text(text.replace('{python}', sys.executable)
                         .replace('{version!r}', repr(version)))
            p.chmod(0o755)
        return cat.DtsTools(cpp=str(d / 'cpp'), dtc=str(d / 'dtc'))

    def calls(self, tools=None):
        log = Path((tools or self.tools).cpp).parent / 'calls.log'
        return log.read_text().splitlines() if log.exists() else []

    def compile(self, ic, **kw):
        kw.setdefault('include_dirs', [self.user_inc])
        kw.setdefault('tools', self.tools)
        return ic.compile_dtb('board', **kw)

    def test_compile_and_hit(self):
        ic = self.cache()
        a = self.compile(ic, defines={'A': '1', 'B': None},
                         overlays=['ov'])
        self.assertTrue(a.rebuilt)
        self.assertTrue(a.data.startswith(cat.FDT_MAGIC))
        self.assertEqual(a.read_bytes(), a.data)
        self.assertEqual(a.path, ic.root / 'dtb' / 'board' / a.key /
                         'out.dtb')
        self.assertEqual([r.entry.id for r in a.inputs],
                         ['board', 'inc', 'ov'])
        self.assertEqual([t.name for t in a.tools], ['cpp', 'dtc'])
        self.assertEqual(a.tools[0].version, 'stub cpp 1')
        self.assertEqual(a.provenance().source_id, 'board')
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertIn('-I ' + str(self.user_inc), calls[0])
        self.assertIn('-DA=1 -DB', calls[0])
        self.assertIn('-x assembler-with-cpp', calls[0])
        self.assertTrue(calls[1].startswith('dtc -@ -I dts -O dtb'))
        rec = a.record
        self.assertEqual(rec['key'], a.key)
        self.assertEqual(rec['components']['overlays'], ('b.overlay',))
        self.assertEqual([d['path'] for d in rec['dependencies']],
                         [str(self.user_inc / 'user.h')])
        self.assertEqual(rec['artifact_sha256'], sha(a.path.read_bytes()))

        b = self.compile(ic, defines=['A=1', 'B'], overlays=['ov'])
        self.assertFalse(b.rebuilt)
        self.assertEqual(b.key, a.key)
        self.assertEqual(len(self.calls()), 2)

    def assert_rebuilds(self, ic, base_key, **kw):
        n = len(self.calls())
        a = self.compile(ic, **kw)
        self.assertTrue(a.rebuilt)
        self.assertEqual(len(self.calls()), n + 2)
        if base_key is not None:
            self.assertNotEqual(a.key, base_key)
        return a

    def test_flag_changes_rebuild(self):
        ic = self.cache()
        key = self.compile(ic).key
        other = self.tmp / 'other'
        shutil.copytree(self.user_inc, other)
        self.assert_rebuilds(ic, key, include_dirs=[other])
        self.assert_rebuilds(ic, key, defines=['X'])
        self.assert_rebuilds(ic, key, cpp_flags=['-Wall'])
        self.assert_rebuilds(ic, key, dtc_flags=['-Wno-unit_address_vs_reg'])
        self.assert_rebuilds(ic, key, overlays=['ov'])
        self.assertFalse(self.compile(ic).rebuilt)
        self.assertEqual(len(list((ic.root / 'dtb' / 'board').iterdir())), 6)

    def test_dependency_change_rebuilds(self):
        ic = self.cache()
        a = self.compile(ic)
        (self.user_inc / 'user.h').write_text('/* changed */\n')
        b = self.assert_rebuilds(ic, None)
        self.assertEqual(a.key, b.key)
        self.assertNotEqual(a.record['dependencies'],
                            b.record['dependencies'])
        self.assertFalse(self.compile(ic).rebuilt)
        good = b.data
        b.path.write_bytes(b'corrupt')
        self.assertEqual(b.data, good)
        with self.assertRaises(ProvenanceError):
            b.read_bytes()
        self.assertEqual(self.assert_rebuilds(ic, None).data, good)

    def test_input_hash_change_rebuilds(self):
        ic = self.cache()
        key = self.compile(ic).key
        new = b'/dts-v1/;\n#include "dt/inc.dtsi"\n/* v2 */\n'
        (self.up / 'board.dts').write_bytes(new)
        self.entries[2].update(sha256=sha(new), size=len(new))
        a = self.assert_rebuilds(self.cache(), key)
        self.assertEqual(a.inputs[0].sha256, sha(new))
        inc = b'/* inc v2 */\n'
        (self.up / 'inc.dtsi').write_bytes(inc)
        self.entries[0].update(sha256=sha(inc), size=len(inc))
        self.assert_rebuilds(self.cache(), a.key)
        # a local copy of a pinned input that does not match is refused
        bad = self.tmp / 'board-local.dts'
        bad.write_bytes(b'/dts-v1/; /* local edit */\n')
        with self.assertRaises(ProvenanceError):
            self.compile(self.cache(), local={'board': bad})

    def test_tool_change_rebuilds(self):
        ic = self.cache()
        key = self.compile(ic).key
        t2 = self.stubs('bin2', cpp_version='stub cpp 2')
        n = len(self.calls(t2))
        a = self.compile(ic, tools=t2)
        self.assertTrue(a.rebuilt)
        self.assertEqual(len(self.calls(t2)), n + 2)
        self.assertNotEqual(a.key, key)
        self.assertNotEqual(self.compile(ic, tools=self.stubs(
            'bin3', dtc_version='DTC 2.0')).key, key)
        # same version text, other executable: identity differs
        t4 = self.stubs('bin4')
        self.assertNotEqual(self.compile(ic, tools=t4).key, key)
        # the same stub found through a search path
        t5 = cat.DtsTools(search_path=str(Path(self.tools.cpp).parent))
        b = self.compile(ic, tools=t5)
        self.assertEqual(b.key, key)
        self.assertFalse(b.rebuilt)

    def test_tool_failures(self):
        ic = self.cache()
        for name, data, text in (('cpp', b'CPP_FAIL', 'stub-cpp: error'),
                                 ('dtc', b'DTC_FAIL', 'stub-dtc: ERROR'),
                                 ('dtc', b'DTC_GARBAGE', 'magic'),
                                 ('dtc', b'DTC_NOOUT', 'no output'),
                                 ('cpp', b'NO_DEPS', 'dependency')):
            bad = b'/dts-v1/;\n' + data + b'\n'
            (self.up / 'bad.dts').write_bytes(bad)
            self.entries = [e for e in self.entries if e['id'] != 'bad']
            self.add('bad', 'dts', bad, name='bad.dts', path='bad.dts')
            with self.assertRaises(DtsCompileError) as cm:
                self.cache().compile_dtb('bad', tools=self.tools)
            self.assertIn(text, str(cm.exception), name)
        self.assertFalse((ic.root / 'dtb' / 'bad').exists())

    def test_missing_tool(self):
        ic = self.cache()
        for tools in (cat.DtsTools(cpp=str(self.tmp / 'nope'),
                                   dtc=self.tools.dtc),
                      cat.DtsTools(cpp=self.tools.cpp, dtc='no-such-dtc-x',
                                   search_path=str(self.tmp))):
            with self.assertRaises(DtsCompileError):
                self.compile(ic, tools=tools)
        broken = self.tmp / 'bin' / 'broken'
        broken.write_text('#!/bin/sh\necho no version >&2\nexit 3\n')
        broken.chmod(0o755)
        with self.assertRaises(DtsCompileError) as cm:
            self.compile(ic, tools=cat.DtsTools(cpp=str(broken),
                                                dtc=self.tools.dtc))
        self.assertIn('no version', str(cm.exception))

    def test_staging_and_kinds(self):
        self.add('clash', 'overlay', b'/* other */', name='clash',
                 path='dt/inc.dtsi')
        ic = self.cache()
        with self.assertRaises(ProvenanceError):
            self.compile(ic, overlays=['clash'])
        with self.assertRaises(ProvenanceError):
            self.compile(ic, overlays=['inc'])
        with self.assertRaises(ProvenanceError):
            ic.compile_dtb('ov', tools=self.tools)
        # a file path that is a directory of another input
        self.add('dirclash', 'overlay', b'/* d */', name='dirclash',
                 path='dt')
        with self.assertRaises(ProvenanceError) as cm:
            self.compile(self.cache(), overlays=['dirclash'])
        self.assertIn('conflicts', str(cm.exception))

    def test_unknown_local(self):
        ic = self.cache()
        f = self.tmp / 'x.dts'
        f.write_bytes(b'x')
        for key in ('nope', 'ov'):
            with self.assertRaises(ProvenanceError):
                self.compile(ic, local={key: f})
        self.assertEqual(self.calls(), [])

    @unittest.skipUnless(shutil.which('cpp'), 'no system cpp')
    def test_system_cpp(self):
        tools = cat.DtsTools(dtc=self.tools.dtc)
        ic = self.cache()
        a = self.compile(ic, tools=tools, defines=['FOO=1'])
        self.assertTrue(a.rebuilt)
        self.assertEqual([d['path'] for d in a.record['dependencies']],
                         [str(self.user_inc / 'user.h')])
        self.assertFalse(self.compile(ic, tools=tools,
                                      defines=['FOO=1']).rebuilt)


class FirmwareTest(Fixture):
    """``firmware`` archives and member extraction on synthetic tar.gz."""

    FSBL = b'STM2' + bytes(range(256)) * 3
    BIG = bytes(range(256)) * 10000 + b'tail'    # > 2 chunks

    def setUp(self):
        super().setUp()
        self.files = [('img/fsbl.stm32', self.FSBL),
                      ('img/kernel/uImage', b'uImage bytes'),
                      ('img/rootfs.ext4', self.BIG)]
        self.members = [member('fsbl', 'img/fsbl.stm32', self.FSBL),
                        member('kernel', 'img/kernel/uImage',
                               b'uImage bytes'),
                        member('rootfs', 'img/rootfs.ext4', self.BIG)]

    def archive(self, files=None, members=None, name='fw.tar.gz',
                mode='w:gz'):
        """Write the archive under upstream/ and add its catalogue entry."""
        self.entries = [e for e in self.entries if e['id'] != 'fw']
        data = make_tar(self.up / name, self.files if files is None
                        else files, mode)
        return self.add('fw', 'firmware', data, name=name,
                        members=self.members if members is None
                        else members)

    def test_extract_and_cache(self):
        self.archive()
        ic = self.cache()
        r = ic.member('fw', 'fsbl')
        self.assertEqual(r.origin, 'extracted')
        self.assertEqual(r.archive.origin, 'fetched')
        self.assertEqual(r.path, ic.root / 'inputs' / 'sha256' /
                         sha(self.FSBL) / 'fsbl.stm32')
        self.assertEqual(r.path, ic.member_path('fw', 'img/fsbl.stm32'))
        self.assertEqual(r.sha256, sha(self.FSBL))
        self.assertEqual(r.read_bytes(), self.FSBL)
        self.assertEqual([p.name for p in r.path.parent.iterdir()],
                         ['fsbl.stm32'])
        # a cached member is used without reading the archive
        ic.input_path(ic.catalogue.get('fw')).unlink()
        again = ic.member('fw', 'img/fsbl.stm32')
        self.assertEqual((again.origin, again.archive), ('cache', None))
        r2, data = ic.member_bytes('fw', 'kernel')
        self.assertEqual((r2.origin, data), ('extracted', b'uImage bytes'))
        self.assertEqual(r2.archive.origin, 'fetched')
        # a multi-chunk member streams into its slot
        big = ic.member('fw', 'rootfs')
        self.assertEqual(sha(big.path.read_bytes()), sha(self.BIG))
        with self.assertRaises(ValueError):
            ic.member_bytes('fw', 'rootfs', limit=len(self.BIG) - 1)
        self.assertEqual(ic.member_bytes('fw', 'rootfs')[1], self.BIG)
        # a tampered slot is refused, not replaced
        r.path.write_bytes(b'X' * len(self.FSBL))
        with self.assertRaises(ProvenanceError):
            ic.member('fw', 'fsbl')
        with self.assertRaises(ProvenanceError):
            r.read_bytes()
        self.assertEqual(r.path.read_bytes(), b'X' * len(self.FSBL))

    def test_local_and_seeded_archive(self):
        rec = self.archive(files=[('./img/fsbl.stm32', self.FSBL)],
                           members=self.members[:1])
        data = (self.up / 'fw.tar.gz').read_bytes()
        (self.up / 'fw.tar.gz').unlink()
        ic = self.cache(allow_fetch=False)
        with self.assertRaises(ProvenanceError) as cm:
            ic.member('fw', 'fsbl')
        self.assertIn('fetching is disabled', str(cm.exception))
        self.assertFalse((ic.root / 'inputs').exists())
        local = self.tmp / 'download' / 'fw.tar.gz'
        local.parent.mkdir()
        local.write_bytes(data)
        r = ic.member('fw', 'fsbl', local=local)
        self.assertEqual((r.archive.origin, r.archive.path),
                         ('local', local))
        self.assertEqual(r.read_bytes(), self.FSBL)
        shutil.rmtree(ic.root)
        ic2 = self.cache(allow_fetch=False, source_dirs=[local.parent])
        self.assertEqual(ic2.resolve('fw').origin, 'local')
        slot = ic.input_path(ic.catalogue.get('fw'))
        slot.parent.mkdir(parents=True)
        slot.write_bytes(data)
        r = ic.member('fw', 'fsbl')
        self.assertEqual((r.origin, r.archive.origin), ('extracted', 'cache'))
        self.assertEqual(rec['size'], len(data))

    def test_member_provenance(self):
        """A member cites its own pin (D22 U399); a tampered slot fails."""
        rec = self.archive()
        ic = self.cache()
        r = ic.member('fw', 'fsbl')
        prov = r.provenance()
        self.assertEqual(prov, Provenance('firmware', 'fw', 'img/fsbl.stm32',
                                          catalog_sha256=sha(self.FSBL)))
        self.assertNotEqual(prov.catalog_sha256, rec['sha256'])
        self.assertEqual(r.provenance('fsbl'),
                         Provenance('firmware', 'fw', 'fsbl',
                                    catalog_sha256=sha(self.FSBL)))
        # the same citation from the cached slot, archive untouched
        again = ic.member('fw', 'img/fsbl.stm32')
        self.assertEqual(again.origin, 'cache')
        self.assertEqual(again.provenance(), prov)
        # each member cites its own pin, not the archive's
        kernel, rootfs = ic.members('fw', ['kernel', 'rootfs'])
        self.assertEqual(
            [(m.provenance().location, m.provenance().catalog_sha256)
             for m in (kernel, rootfs)],
            [('img/kernel/uImage', sha(b'uImage bytes')),
             ('img/rootfs.ext4', sha(self.BIG))])
        # a cited member whose slot no longer matches its pin fails
        r.path.write_bytes(b'X' * len(self.FSBL))
        self.assertEqual(r.provenance(), prov)
        with self.assertRaises(ProvenanceError):
            r.read_bytes()
        with self.assertRaises(ProvenanceError):
            ic.member('fw', 'fsbl')

    def test_archive_mismatch(self):
        self.archive()
        ic = self.cache()
        archive = ic.resolve('fw')
        self.assertEqual(archive.origin, 'fetched')
        archive.path.write_bytes(b'\x1f\x8b tampered')
        with self.assertRaises(ProvenanceError):
            ic.member('fw', 'fsbl')
        with self.assertRaises(ProvenanceError):
            ic.resolve('fw')
        (self.up / 'fw.tar.gz').write_bytes(b'other')
        with self.assertRaises(ProvenanceError):
            self.cache('c2').resolve('fw')
        self.assertEqual(files_under(self.tmp / 'c2'), [])

    def test_member_mismatch(self):
        for pin, text in (
                (dict(self.members[0], sha256=sha(b'other')), 'sha256'),
                (dict(self.members[0], size=len(self.FSBL) + 1), 'bytes'),
                (member('fsbl', 'img/missing.bin', b'x'), 'no member')):
            self.archive(members=[pin])
            ic = self.cache()
            with self.assertRaises(ProvenanceError) as cm:
                ic.member('fw', 'fsbl')
            self.assertIn(text, str(cm.exception))
            self.assertEqual(files_under(ic.root / 'inputs' / 'sha256' /
                                         pin['sha256']), [])

    def test_non_regular_and_traversal(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.DIRTYPE,
                     tarfile.FIFOTYPE):
            self.archive(files=[('img/real', self.FSBL),
                                ('img/fsbl.stm32', kind, 'img/real')],
                         members=self.members[:1])
            with self.assertRaises(ProvenanceError) as cm:
                self.cache().member('fw', 'fsbl')
            self.assertIn('not a regular file', str(cm.exception))
        # hostile names around the pinned member are never written
        evil = self.tmp / 'evil'
        self.archive(files=[('../evil', b'up'), (str(evil), b'abs'),
                            ('img/../../evil', b'dots'),
                            ('img/fsbl.stm32', self.FSBL)],
                     members=self.members[:1])
        ic = self.cache('clean')
        self.assertEqual(ic.member('fw', 'fsbl').read_bytes(), self.FSBL)
        self.assertFalse(evil.exists())
        self.assertFalse((self.tmp / 'clean' / 'evil').exists())
        self.assertEqual(
            sorted(str(p.relative_to(ic.root)) for p in ic.root.rglob('*')
                   if p.is_file()),
            sorted([f'inputs/sha256/{sha(self.FSBL)}/fsbl.stm32',
                    'inputs/sha256/' + self.entries[-1]['sha256'] +
                    '/fw.tar.gz']))

    def test_bad_archive_and_kinds(self):
        self.add('fw', 'firmware', b'not a tar archive', name='fw.tar.gz',
                 members=self.members[:1])
        self.add('s', 'svd', b'<device/>')
        ic = self.cache()
        with self.assertRaises(ProvenanceError) as cm:
            ic.member('fw', 'fsbl')
        self.assertIn('cannot read archive', str(cm.exception))
        self.assertEqual(files_under(ic.member_path('fw', 'fsbl').parent), [])
        with self.assertRaises(ProvenanceError):
            ic.member('s', 'fsbl')
        with self.assertRaises(ProvenanceError):
            ic.member('fw', 'nope')
        with self.assertRaises(ProvenanceError):
            ic.resolve_bytes('fw')
        with self.assertRaises(ProvenanceError) as cm:
            ic.resolve('fw').provenance()
        self.assertIn('ResolvedMember.provenance', str(cm.exception))
        self.assertEqual(ic.resolve('s').provenance().source, 'svd')

    def test_batch_single_pass(self):
        self.archive()
        ic = self.cache()
        resolves = []
        real = cat.InputCache.resolve

        def counting(cache, entry, **kw):
            resolves.append(entry)
            return real(cache, entry, **kw)

        ic.member('fw', 'kernel')
        with unittest.mock.patch.object(cat.InputCache, 'resolve',
                                        counting):
            out = ic.members('fw', ['rootfs', 'fsbl', 'img/kernel/uImage',
                                    'fsbl'])
            self.assertEqual(len(resolves), 1)
            self.assertEqual([r.member.role for r in out],
                             ['rootfs', 'fsbl', 'kernel', 'fsbl'])
            self.assertEqual([r.origin for r in out],
                             ['extracted', 'extracted', 'cache', 'extracted'])
            self.assertIs(out[1], out[3])
            self.assertIs(out[0].archive, out[1].archive)
            self.assertEqual(out[0].read_bytes(), self.BIG)
            self.assertEqual(out[1].read_bytes(), self.FSBL)
            # all cached: the archive is not touched
            again = ic.members('fw', ('fsbl', 'kernel', 'rootfs'))
            self.assertEqual(len(resolves), 1)
            self.assertEqual({r.origin for r in again}, {'cache'})
        self.assertEqual(ic.members('fw', []), ())
        with self.assertRaises(TypeError):
            ic.members('fw', 'fsbl')
        with self.assertRaises(ProvenanceError):
            ic.members('fw', ['fsbl', 'nope'])
        self.add('s', 'svd', b'<device/>')
        with self.assertRaises(ProvenanceError):
            self.cache().members('s', [])

    def test_batch_missing_and_bad(self):
        self.members.append(member('gone', 'img/gone.bin', b'gone'))
        self.members.append(member('gone2', 'img/gone2.bin', b'gone2'))
        self.archive()
        ic = self.cache()
        with self.assertRaises(ProvenanceError) as cm:
            ic.members('fw', ['fsbl', 'gone', 'gone2'])
        self.assertIn('no member img/gone.bin, img/gone2.bin',
                      str(cm.exception))
        # the member found before the error stays installed and verified
        self.assertEqual(ic.member('fw', 'fsbl').origin, 'cache')
        self.members[1] = dict(self.members[1], sha256=sha(b'x'))
        self.archive()
        with self.assertRaises(ProvenanceError) as cm:
            self.cache('c2').members('fw', ['fsbl', 'kernel', 'rootfs'])
        self.assertIn('fw:kernel', str(cm.exception))

    @unittest.skipIf(os.geteuid() == 0, 'root ignores directory modes')
    def test_slot_write_error(self):
        self.archive()
        ic = self.cache()
        ic.resolve('fw')
        slot = ic.member_path('fw', 'fsbl')
        slot.parent.mkdir(parents=True)
        slot.parent.chmod(0o555)
        self.addCleanup(slot.parent.chmod, 0o755)
        with self.assertRaises(ProvenanceError) as cm:
            ic.member('fw', 'fsbl')
        self.assertIn('cannot write cache slot ' + str(slot),
                      str(cm.exception))
        self.assertNotIn('cannot read archive', str(cm.exception))

    def test_other_compression(self):
        self.archive(mode='w:xz', name='fw.tar.xz')
        self.assertEqual(self.cache().member_bytes('fw', 'kernel')[1],
                         b'uImage bytes')


def _real_openstlinux():
    """The seeded user-cache path of the real ST archive, or None."""
    path = (cat.user_state_root() / 'inputs' / 'sha256' / OSTL_SHA /
            OSTL_NAME)
    return path if path.is_file() else None


@unittest.skipUnless(os.environ.get('PYQEMU_OSTL_TEST') == '1',
                     'set PYQEMU_OSTL_TEST=1 to extract the seeded ST '
                     'OpenSTLinux archive (writes ~700 MiB to the user '
                     'cache)')
@unittest.skipUnless(_real_openstlinux(), 'the ST OpenSTLinux archive is '
                     'not seeded in the user cache')
class SeededOpenSTLinuxTest(unittest.TestCase):
    def test_extract_all_members(self):
        # the committed pin against the real, user-seeded archive: one
        # streaming pass extracts every member not cached yet; nothing
        # is fetched and nothing is written to the tree
        ic = cat.InputCache.user(allow_fetch=False)
        e = ic.catalogue.get('stm32mp1-openstlinux')
        self.assertEqual(ic.resolve(e).origin, 'cache')
        out = ic.members(e, OSTL_ROLES)
        self.assertEqual(tuple(r.member.role for r in out), OSTL_ROLES)
        for r in out:
            self.assertEqual(r.path, ic.member_path(e, r.member.role))
            self.assertFalse(r.path.is_relative_to(SRCDIR))
            self.assertEqual(r.path.stat().st_size, r.member.size)
        self.assertEqual({r.origin for r in ic.members(e, OSTL_ROLES)},
                         {'cache'})


@unittest.skipUnless(os.environ.get('PYQEMU_ONLINE_TEST') == '1',
                     'set PYQEMU_ONLINE_TEST=1 to fetch the pinned SVD')
class OnlineTest(unittest.TestCase):
    def test_fetch_stm32f405(self):
        with tempfile.TemporaryDirectory(prefix='pyqemu-online-') as tmp:
            ic = cat.InputCache.project(tmp)
            r = ic.resolve('stm32f405-svd')
            self.assertEqual(r.origin, 'fetched')
            self.assertEqual(hashlib.sha256(r.path.read_bytes())
                             .hexdigest(), STM32_SHA)
            self.assertEqual(ic.resolve('stm32f405-svd').origin, 'cache')


if __name__ == '__main__':
    unittest.main()
