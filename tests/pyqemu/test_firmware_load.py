#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Firmware loading into a view (D68, D79; qemu:U442): Machine.load and
# its View.load/Memory.load shortcuts over the pyqemu_board_load() C
# helper, which loads a raw blob or an ELF image into a view's
# AddressSpace as QEMU's ROM blobs.  A machine with a secure-only view
# (no base: nothing of the system memory shows in it) holding a RAM and
# a ROM; the test loads into it a raw blob (explicit address, byte offset
# and size; the rest of the file by default), a 32-bit ELF moved by a
# load_address_offset (into the RAM, and with another offset into the
# ROM), a 32-bit ELF moved down by a negative offset, and a 64-bit ELF
# whose entry point the loader moves from virtual to physical, a
# big-endian ELF, an ELF whose zero fill QEMU drops (it overlaps another
# segment) with an empty segment that does not count in the span, and a
# raw blob into the system memory (Memory.load, a pathlib.Path).  It
# checks the bytes, the zero fill of a segment's p_memsz, the returned
# LoadedImage, that nothing reached the system memory, that a system
# reset restores the images over guest-side writes, and every refusal:
# a view that is not one, a bad format or argument, a range outside the
# file, wrapping, outside RAM/ROM or overlapping an earlier load, a file
# that is missing, not an ELF or truncated, an ELF segment moved out of
# the address space, a program header size that is not the class's, an
# ELF that QEMU's loader fails after adding a segment (rolled back:
# nothing is ever written), and a load outside the construction hook (at the
# high level and directly at the C helper through the extension).
# Machine.load_data (qemu:U472, D89), the in-memory raw blob: a blob
# copied at the call (a later change of the caller's buffer is not
# seen), restored by a reset, and its refusals: a view that is not one,
# data that is not bytes-like or empty, a name that is not a str, empty
# or with a NUL, an address that is not an int or wraps, a range outside
# RAM/ROM or partly outside, overlapping an earlier load or blob, and a
# call outside the construction hook (high level and C helper).
#
# Machine.local() initializes QEMU in its process, once, so the machine
# scenario runs in a fresh child process that builds one machine,
# reports JSON and exits; this process never imports the extension.
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_firmware_load.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped
# and only the pure-Python check of the ELF builders runs (exit 0 if it
# passes; 77 only if no test ran).

import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

SEC = 0x1000_0000           # secure-only RAM, 64 KiB, in the view s only
SECROM = 0x2000_0000        # secure-only ROM, 4 KiB, in the view s only
PT_LOAD = 1
PF_X, PF_W, PF_R = 1, 2, 4

RAW = bytes(range(256))
SEG0 = bytes(0xa0 + i for i in range(0x20))     # text
SEG1 = bytes(0x50 + i for i in range(0x10))     # data, then zero fill
SEG64 = b'ELF64-segment!!!'


def elf32(segments, entry, big=False, phentsize=32):
    """An ELF32 executable (little-endian unless big); segments: (vaddr,
    paddr, data, memsz, flags); program headers phentsize bytes apart."""
    e = '>' if big else '<'
    phoff = 52
    data_off = phoff + phentsize * len(segments)
    ident = b'\x7fELF' + bytes([1, 2 if big else 1, 1]) + bytes(9)
    out = struct.pack(e + '16sHHIIIIIHHHHHH', ident, 2, 40, 1, entry, phoff,
                      0, 0x05000200, 52, phentsize, len(segments), 40, 0, 0)
    blobs = b''
    for vaddr, paddr, data, memsz, flags in segments:
        out += struct.pack(e + '8I', PT_LOAD, data_off + len(blobs), vaddr,
                           paddr, len(data), memsz, flags, 4)
        out += bytes(phentsize - 32)
        blobs += data
    return out + blobs


def elf64(segments, entry):
    """A little-endian ELF64 executable, as elf32."""
    phoff = 64
    data_off = phoff + 56 * len(segments)
    ident = b'\x7fELF' + bytes([2, 1, 1]) + bytes(9)
    out = struct.pack('<16sHHIQQQIHHHHHH', ident, 2, 183, 1, entry, phoff,
                      0, 0, 64, 56, len(segments), 64, 0, 0)
    blobs = b''
    for vaddr, paddr, data, memsz, flags in segments:
        out += struct.pack('<IIQQQQQQ', PT_LOAD, flags,
                           data_off + len(blobs), vaddr, paddr, len(data),
                           memsz, 8)
        blobs += data
    return out + blobs


def write_files(d):
    """The images of the scenario, in the directory d."""
    files = {
        'raw.bin': RAW,
        # text at 0x100 (linked at 0xc0000100), data + bss at 0x200
        'fw32.elf': elf32([(0xc000_0100, 0x100, SEG0, 0x20, PF_R | PF_X),
                           (0xc000_0200, 0x200, SEG1, 0x40, PF_R | PF_W)],
                          0xc000_0104),
        # linked 0x1000 above where it is loaded
        'high32.elf': elf32([(SEC + 0x6000, SEC + 0x6000, SEG1, 0x10,
                              PF_R | PF_X)], SEC + 0x6000),
        # vaddr != paddr, no offset: QEMU's entry translation
        'fw64.elf': elf64([(0xffff_0000_0000_4000, SEC + 0x4000, SEG64,
                            0x10, PF_R | PF_X)], 0xffff_0000_0000_4008),
        # its zero fill runs past 2**64
        'wrap64.elf': elf64([(0xffff_ffff_ffff_f000, 0xffff_ffff_ffff_f000,
                              SEG64, 0x2000, PF_R | PF_X)],
                            0xffff_ffff_ffff_f000),
        # big-endian, vaddr != paddr
        'be32.elf': elf32([(0x8000_0000, SEC + 0x7800, SEG1, 0x10,
                            PF_R | PF_X)], 0x8000_0004, big=True),
        # program headers 40 bytes apart: QEMU's loader would step by 32
        'phent.elf': elf32([(SEC + 0x7c00, SEC + 0x7c00, SEG1, 0x10,
                             PF_R | PF_X)], SEC + 0x7c00, phentsize=40),
        # the zero fill of the first segment overlaps the second: QEMU
        # loads 0x10 bytes of it; the empty third segment does not count
        'zerofill.elf': elf32([(0x100, 0x100, SEG1, 0x100, PF_R | PF_X),
                               (0x180, 0x180, SEG1, 0x10, PF_R | PF_W),
                               (0x10, 0x10, b'', 0, PF_R)], 0x100),
        # QEMU's loader adds the first segment, then fails on the second
        # (p_memsz 2**63 > SSIZE_MAX - 8: ELF_LOAD_TOO_BIG)
        'rollback.elf': elf64([(SEC + 0x7000, SEC + 0x7000, SEG64[:8], 8,
                                PF_R | PF_X),
                               (0x4000_0000, 0x4000_0000, b'', 1 << 63,
                                PF_R | PF_W)], SEC + 0x7000),
        'trunc.elf': elf32([(0x100, 0x100, SEG0, 0x20, PF_R | PF_X)],
                           0x100)[:80],
    }
    for name, data in files.items():
        with open(os.path.join(d, name), 'wb') as fh:
            fh.write(data)


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    return None


CHILD = r'''
import json, os, pathlib, sys
from pyqemu.board import *
target, d = sys.argv[1], sys.argv[2]
SEC, SECROM = %(SEC)d, %(SECROM)d
out = {}
keep = {}


def f(name):
    return os.path.join(d, name)


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return type(e).__name__
    return 'ok'


def rd(view, addr, n):
    try:
        return view.read(addr, n).hex()
    except BaseException as e:
        return type(e).__name__


def li(img):
    return list(img)


def build(m):
    ext = m._ext
    s = m.add_view('s', base=None)
    keep['s'] = s
    # QEMU's ROM check at machine creation done looks every ROM blob up
    # in the system memory (rom_check_and_register_reset()); an empty
    # system memory flatview passes bsearch() a NULL array (UBSan)
    m.add_ram('sysram', 0, 0x1000)
    secram = m.add_ram('secram', SEC, 0x1_0000, container=s)
    m.add_rom('secrom', SECROM, 0x1000, container=s)
    loads = {}
    loads['raw'] = s.load(f('raw.bin'), format='raw', address=SEC,
                          offset=0x10, size=0x20)
    loads['raw_rest'] = s.load(f('raw.bin'), format='raw',
                               address=SEC + 0x100, offset=0xf0)
    loads['elf'] = s.load(f('fw32.elf'), format='elf',
                          load_address_offset=SEC + 0x1000)
    loads['elf_rom'] = m.load(s, f('fw32.elf'), format='elf',
                              load_address_offset=SECROM)
    loads['elf_down'] = s.load(f('high32.elf'), format='elf',
                               load_address_offset=-0x1000)
    loads['elf64'] = s.load(f('fw64.elf'), format='elf')
    loads['be32'] = s.load(f('be32.elf'), format='elf')
    loads['zerofill'] = s.load(f('zerofill.elf'), format='elf',
                               load_address_offset=SEC + 0x2000)
    loads['system'] = m.memory.load(pathlib.Path(f('raw.bin')),
                                    format='raw', address=0x800,
                                    offset=0x40, size=0x10)
    # U472: Machine.load_data, a raw blob from memory; the bytes are
    # copied at the call
    buf = bytearray(b'DATA-blob-0123')
    loads['data'] = m.load_data(s, buf, address=SEC + 0xA000,
                                name='data-a')
    buf[:4] = b'XXXX'
    ld = m.load_data
    out['data_refused'] = {
        'view_str': outcome(ld, 's', b'ab', address=SEC + 0xB000,
                            name='x'),
        'view_ram': outcome(ld, secram, b'ab', address=SEC + 0xB000,
                            name='x'),
        'data_str': outcome(ld, s, 'ab', address=SEC + 0xB000, name='x'),
        'data_list': outcome(ld, s, [1, 2], address=SEC + 0xB000,
                             name='x'),
        'empty': outcome(ld, s, b'', address=SEC + 0xB000, name='x'),
        'name_type': outcome(ld, s, b'ab', address=SEC + 0xB000, name=1),
        'name_empty': outcome(ld, s, b'ab', address=SEC + 0xB000,
                              name=''),
        'name_nul': outcome(ld, s, b'ab', address=SEC + 0xB000,
                            name='a\0b'),
        'address_type': outcome(ld, s, b'ab', address=1.0, name='x'),
        'address_bool': outcome(ld, s, b'ab', address=True, name='x'),
        'address_neg': outcome(ld, s, b'ab', address=-4, name='x'),
        'wrap': outcome(ld, s, b'abcd', address=(1 << 64) - 2, name='x'),
        'unmapped': outcome(ld, s, b'ab', address=0x3000_0000, name='x'),
        'partly': outcome(ld, s, b'abcd', address=SEC + 0x1_0000 - 2,
                          name='x'),
        'system': outcome(ld, m.memory, b'ab', address=SEC, name='x'),
        'overlap_load': outcome(ld, s, b'ab', address=SEC + 0x1c,
                                name='x'),
        'overlap_blob': outcome(ld, s, b'abcd', address=SEC + 0xA00C,
                                name='x'),
    }
    out['system_path'] = [loads['system'].view == ext.system_memory_path(),
                          isinstance(loads['system'].path, str)]
    out['loads'] = {k: li(v) for k, v in loads.items()}
    # nothing is written before machine-ready
    out['in_hook'] = rd(s, SEC, 4)
    raw = f('raw.bin')
    lo = ext._board_load
    out['refused'] = {
        'view_str': outcome(m.load, 's', raw, format='raw', address=SEC),
        'view_ram': outcome(m.load, secram, raw, format='raw', address=SEC),
        'c_not_view': outcome(lo, m.handle, secram.path, raw, 'raw',
                              SEC + 0x8000),
        'c_no_region': outcome(lo, m.handle, '/nope', raw, 'raw', SEC),
        'format': outcome(s.load, raw, format='bin', address=SEC),
        'c_format': outcome(lo, m.handle, s.path, raw, 'bin', SEC),
        'no_address': outcome(s.load, raw, format='raw'),
        'raw_offset': outcome(s.load, raw, format='raw', address=SEC,
                              load_address_offset=4),
        'c_raw_offset': outcome(lo, m.handle, s.path, raw, 'raw',
                                SEC + 0x8000, 0, 0, 4),
        'elf_address': outcome(s.load, f('fw32.elf'), format='elf',
                               address=SEC),
        'c_elf_size': outcome(lo, m.handle, s.path, f('fw32.elf'), 'elf',
                              0, 0, 4),
        'offset_type': outcome(s.load, raw, format='raw', address=SEC,
                               offset=1.0),
        'past_end': outcome(s.load, raw, format='raw', address=SEC + 0x8000,
                            offset=0x101),
        'c_past_end': outcome(lo, m.handle, s.path, raw, 'raw',
                              SEC + 0x8000, 0x101),
        'size_past_end': outcome(s.load, raw, format='raw',
                                 address=SEC + 0x8000, offset=0x80,
                                 size=0x81),
        'c_size_past_end': outcome(lo, m.handle, s.path, raw, 'raw',
                                   SEC + 0x8000, 0x80, 0x81),
        'nothing': outcome(s.load, raw, format='raw', address=SEC + 0x8000,
                           offset=0x100),
        'c_nothing': outcome(lo, m.handle, s.path, raw, 'raw',
                             SEC + 0x8000, 0x100),
        'wrap': outcome(s.load, raw, format='raw', address=(1 << 64) - 8),
        'c_wrap': outcome(lo, m.handle, s.path, raw, 'raw',
                          (1 << 64) - 8),
        'unmapped': outcome(s.load, raw, format='raw', address=0x3000_0000),
        'partly': outcome(s.load, raw, format='raw',
                          address=SEC + 0x1_0000 - 8, size=16),
        'system': outcome(m.memory.load, raw, format='raw', address=SEC),
        'overlap': outcome(s.load, raw, format='raw', address=SEC + 0x1c,
                           size=8),
        'overlap_elf': outcome(s.load, f('fw32.elf'), format='elf',
                               load_address_offset=SEC + 0x1008),
        'missing': outcome(s.load, f('nope.bin'), format='raw',
                           address=SEC + 0x8000),
        'c_missing': outcome(lo, m.handle, s.path, f('nope.bin'), 'raw',
                             SEC + 0x8000),
        'not_elf': outcome(s.load, raw, format='elf'),
        'truncated': outcome(s.load, f('trunc.elf'), format='elf',
                             load_address_offset=SEC),
        'elf_wrap': outcome(s.load, f('fw32.elf'), format='elf',
                            load_address_offset=-0x1000),
        'elf_high': outcome(s.load, f('wrap64.elf'), format='elf'),
        'elf_range': outcome(s.load, f('fw32.elf'), format='elf',
                             load_address_offset=1 << 63),
        'elf_unmapped': outcome(s.load, f('fw32.elf'), format='elf'),
        'phentsize': outcome(s.load, f('phent.elf'), format='elf'),
        'rollback': outcome(s.load, f('rollback.elf'), format='elf'),
        # the arguments are checked before the file is opened
        'bad_args_missing_file': outcome(s.load, f('nope.bin'),
                                         format='raw'),
    }
    # the rollback case fails in QEMU's loader, not in the pre-scan
    try:
        s.load(f('rollback.elf'), format='elf')
    except Exception as e:
        out['rollback_msg'] = str(e)
    # the refusals added nothing: the range is still free
    out['after_refused'] = li(s.load(raw, format='raw', address=SEC + 0x8000,
                                     size=4))


m = Machine.local(target, build)
s = keep['s']


def images():
    return {
        'raw': rd(s, SEC, 0x20),
        'raw_rest': rd(s, SEC + 0x100, 0x10),
        'seg0': rd(s, SEC + 0x1100, 0x20),
        'seg1': rd(s, SEC + 0x1200, 0x40),
        'rom0': rd(s, SECROM + 0x100, 0x20),
        'rom1': rd(s, SECROM + 0x200, 0x40),
        'down': rd(s, SEC + 0x5000, 0x10),
        'elf64': rd(s, SEC + 0x4000, 0x10),
        'tail': rd(s, SEC + 0x8000, 4),
        'be32': rd(s, SEC + 0x7800, 0x10),
        'zerofill': rd(s, SEC + 0x2100, 0x10) + rd(s, SEC + 0x2180, 0x10),
        'sysram': rd(m.memory, 0x800, 0x10),
        'rollback': rd(s, SEC + 0x7000, 8),
        'data': rd(s, SEC + 0xA000, 14),
        'data_free': rd(s, SEC + 0xB000, 4),
    }


out['ready'] = images()
out['system'] = rd(m.memory, SEC, 4)
# the guest overwrites the images, including the zero fill
s.write(SEC + 0x4, b'XXXX')
s.write(SEC + 0x1100, b'YYYY')
s.write(SEC + 0x1230, b'ZZZZ')
s.write(SEC + 0x5000, b'WWWW')
s.write(SEC + 0xA000, b'QQQQ')
m.memory.write(0x800, b'VVVV')
out['rom_write'] = outcome(s.write, SECROM + 0x100, b'RRRR')
out['written'] = images()
m.reset()
out['reset'] = images()
out['late'] = outcome(s.load, f('raw.bin'), format='raw',
                      address=SEC + 0x9000)
out['c_late'] = outcome(m._ext._board_load, m.handle, s.path, f('raw.bin'),
                        'raw', SEC + 0x9000)
out['data_late'] = outcome(m.load_data, s, b'ab', address=SEC + 0xB000,
                           name='late')
out['c_data_late'] = outcome(m._ext._board_load_data, m.handle, s.path,
                             'late', b'ab', SEC + 0xB000)
out['data_late_free'] = rd(s, SEC + 0xB000, 4)
m.close()
print(json.dumps(out))
''' % {'SEC': SEC, 'SECROM': SECROM}


def run_child(timeout=180):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    with tempfile.TemporaryDirectory(prefix='pyqemu-load-') as d:
        write_files(d)
        proc = subprocess.run([sys.executable, '-c', CHILD, _target(), d],
                              env=env, cwd=PKGDIR, check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1]), proc.stderr


def expected_images():
    seg1 = (SEG1 + bytes(0x30)).hex()
    return {
        'raw': RAW[0x10:0x30].hex(),
        'raw_rest': RAW[0xf0:].hex(),
        'seg0': SEG0.hex(),
        'seg1': seg1,
        'rom0': SEG0.hex(),
        'rom1': seg1,
        'down': SEG1.hex(),
        'elf64': SEG64.hex(),
        'tail': RAW[:4].hex(),
        'be32': SEG1.hex(),
        'zerofill': SEG1.hex() + SEG1.hex(),
        'sysram': RAW[0x40:0x50].hex(),
        'rollback': bytes(8).hex(),
        'data': b'DATA-blob-0123'.hex(),
        'data_free': bytes(4).hex(),
    }


def check(out):
    d = '<dir>'
    loads = {k: [v[0], os.path.basename(v[1]), v[2]] + v[3:]
             for k, v in out['loads'].items()}
    view = loads['raw'][2]
    assert view == '/machine/s[0]', loads
    assert loads == {
        'raw': ['raw', 'raw.bin', view, SEC, SEC + 0x20, 0x20, None],
        'raw_rest': ['raw', 'raw.bin', view, SEC + 0x100, SEC + 0x110,
                     0x10, None],
        # the ELF entry is translated by the offset; e_entry 0xc0000104
        # is in the executable segment linked at 0xc0000100, loaded at
        # p_paddr 0x100
        'elf': ['elf', 'fw32.elf', view, SEC + 0x1100, SEC + 0x1240,
                0x60, SEC + 0x1104],
        'elf_rom': ['elf', 'fw32.elf', view, SECROM + 0x100,
                    SECROM + 0x240, 0x60, SECROM + 0x104],
        'elf_down': ['elf', 'high32.elf', view, SEC + 0x5000,
                     SEC + 0x5010, 0x10, SEC + 0x5000],
        'elf64': ['elf', 'fw64.elf', view, SEC + 0x4000, SEC + 0x4010,
                  0x10, SEC + 0x4008],
        'be32': ['elf', 'be32.elf', view, SEC + 0x7800, SEC + 0x7810,
                 0x10, SEC + 0x7804],
        # the first segment's zero fill is dropped; the empty segment at
        # 0x10 is not in the span
        'zerofill': ['elf', 'zerofill.elf', view, SEC + 0x2100,
                     SEC + 0x2190, 0x20, SEC + 0x2100],
        'system': ['raw', 'raw.bin', loads['system'][2], 0x800, 0x810,
                   0x10, None],
        # U472: the blob's name is its LoadedImage path
        'data': ['raw', 'data-a', view, SEC + 0xA000, SEC + 0xA00E, 14,
                 None],
    }, (d, loads)
    # U472: every Machine.load_data refusal, before anything is loaded
    assert out['data_refused'] == {
        'view_str': 'TypeError',
        'view_ram': 'TypeError',
        'data_str': 'TypeError',
        'data_list': 'TypeError',
        'empty': 'ValueError',
        'name_type': 'TypeError',
        'name_empty': 'ValueError',
        'name_nul': 'ValueError',
        'address_type': 'TypeError',
        'address_bool': 'TypeError',
        'address_neg': 'ValueError',
        'wrap': 'ValueError',
        'unmapped': 'QEMUError',
        'partly': 'QEMUError',
        'system': 'QEMUError',
        'overlap_load': 'QEMUError',
        'overlap_blob': 'QEMUError',
    }, out['data_refused']
    assert out['system_path'] == [True, True], out['system_path']
    assert out['rollback_msg'].endswith(
        'The image segments are too big to load'), out['rollback_msg']
    assert out['in_hook'] == '00000000', out['in_hook']
    assert out['after_refused'][3:6] == [SEC + 0x8000, SEC + 0x8004, 4], \
        out['after_refused']
    assert out['refused'] == {
        'view_str': 'TypeError',
        'view_ram': 'TypeError',
        'c_not_view': 'QEMUError',
        'c_no_region': 'KeyError',
        'format': 'ValueError',
        'c_format': 'ValueError',
        'no_address': 'ValueError',
        'raw_offset': 'ValueError',
        'c_raw_offset': 'QEMUError',
        'elf_address': 'ValueError',
        'c_elf_size': 'QEMUError',
        'offset_type': 'TypeError',
        'past_end': 'ValueError',
        'c_past_end': 'QEMUError',
        'size_past_end': 'ValueError',
        'c_size_past_end': 'QEMUError',
        'nothing': 'ValueError',
        'c_nothing': 'QEMUError',
        'wrap': 'ValueError',
        'c_wrap': 'QEMUError',
        'unmapped': 'QEMUError',
        'partly': 'QEMUError',
        'system': 'QEMUError',
        'overlap': 'QEMUError',
        'overlap_elf': 'QEMUError',
        'missing': 'FileNotFoundError',
        'c_missing': 'QEMUError',
        'not_elf': 'QEMUError',
        'truncated': 'QEMUError',
        'elf_wrap': 'QEMUError',
        'elf_high': 'QEMUError',
        'elf_range': 'ValueError',
        'elf_unmapped': 'QEMUError',
        'phentsize': 'QEMUError',
        'rollback': 'QEMUError',
        'bad_args_missing_file': 'ValueError',
    }, out['refused']
    want = expected_images()
    assert out['ready'] == want, out['ready']
    # the secure-only view shows nothing of the system memory, and the
    # system memory has nothing at SEC
    assert out['system'] != want['raw'][:8], out['system']
    assert out['rom_write'] == 'MemoryAccessError', out['rom_write']
    written = out['written']
    assert written['raw'] != want['raw'], written
    assert written['data'] != want['data'], written
    assert written['seg0'] != want['seg0'], written
    assert written['seg1'] != want['seg1'], written
    assert written['down'] != want['down'], written
    assert written['sysram'] != want['sysram'], written
    assert written['rom0'] == want['rom0'], written
    assert out['reset'] == want, out['reset']
    assert out['late'] == 'RuntimeError', out['late']
    assert out['c_late'] == 'QEMUError', out['c_late']
    assert [out['data_late'], out['c_data_late'], out['data_late_free']] \
        == ['RuntimeError', 'QEMUError', bytes(4).hex()], out


def test_firmware_load():
    """D68: raw and ELF images into a secure-only view, reset reload."""
    out, _ = run_child()
    check(out)


test_firmware_load.machine = True


def test_elf_builders():
    """The ELF images of the scenario are what the scenario assumes."""
    with tempfile.TemporaryDirectory() as d:
        write_files(d)
        with open(os.path.join(d, 'fw32.elf'), 'rb') as fh:
            data = fh.read()
    assert data[:4] == b'\x7fELF' and data[4] == 1
    phoff, = struct.unpack_from('<I', data, 28)
    assert phoff == 52
    off, = struct.unpack_from('<I', data, phoff + 4)
    assert data[off:off + 0x20] == SEG0


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if getattr(fn, 'machine', False) and reason:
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
