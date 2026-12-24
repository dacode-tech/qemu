#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Address-space views and link-valued properties (D65), the generic
# pyqemu-board primitives, exercised on Arm's secure and non-secure
# address spaces: a machine with two views over the system memory
# (Machine.add_view), a secure-only RAM and a Python peripheral mapped
# into one of them only, and an Arm CPU with EL3 whose "memory" and
# "secure-memory" links (add_cpu link props) bind its address spaces
# to the views.  The test checks that the secure-only RAM is reachable
# through the secure view only (host accesses through View.read/write,
# and the guest: a program in Secure SVC that loads the secure RAM and
# the peripheral and stores both into shared RAM before a PSCI
# SYSTEM_OFF), the link binding (the link properties and the root of
# each CPU address space), the transaction attributes passed to the
# peripheral (attrs=Attrs(...)), a view without a base, every refusal
# (view name, base, unmap/remove of a view, an alias cycle, link
# values: a non-link property, a device's region, an unparented or
# wrongly typed device), the strong link's reference (a linked
# container cannot be removed), Device-valued and QOM-path links with
# Device.destroy() refusing a device a link points at or into (from the
# QOM tree, from a device not attached yet, through an embedded region)
# and allowing it once the link is gone (relinked, a failed Device(), a
# closed source), and the teardown: Machine.close, then the same
# scenario again in a second process.
#
# Machine.local() initializes QEMU in its process, once, so the machine
# scenario runs in a fresh child process that builds one machine,
# reports JSON and exits; this process never imports the extension.
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_secure_view.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped
# (exit 77).

import argparse
import json
import os
import subprocess
import sys
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() != 'arm':
        return 'the scenario uses an AArch32 Arm CPU with EL3'
    return None


CHILD = r'''
import json, struct, sys
import regblock_build as rb
from pyqemu import board
from pyqemu.board import *
target = sys.argv[1]
out = {}

CPU = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_SMC = 1
SEC = 0x1000_0000          # secure-only RAM, in the view s only
PER = 0x1000_1000          # a Python peripheral, in the view s only
RESULT = 0x100             # in the shared RAM at 0


def movw(rd, imm):
    return 0xe3000000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


# Secure SVC after reset (has_el3, MMU off): the accesses are secure,
# so the CPU's secure address space (the view s) takes them.
PROGRAM = struct.pack('<15I',
    movw(1, SEC & 0xffff), movt(1, SEC >> 16),
    0xe5912000,                         # ldr r2, [r1]
    movw(3, RESULT), movt(3, 0),
    0xe5832000,                         # str r2, [r3]
    movw(1, PER & 0xffff), movt(1, PER >> 16),
    0xe5912000,                         # ldr r2, [r1]
    0xe5832004,                         # str r2, [r3, #4]
    movw(0, 0x0008), movt(0, 0x8400),   # r0 = PSCI SYSTEM_OFF
    0xe1600070,                         # smc #0
    0xeafffffe,                         # b .
    0)


class SecureProbe(Peripheral):
    """One register: reads 0x5ec0 | attrs.secure, records the attrs."""

    REGIONS = (MMIORegion('regs', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.seen = []

    def realize(self):
        pass

    def reset(self, kind):
        pass

    def unrealize(self):
        pass

    def read(self, region, offset, size, attrs):
        self.seen.append([bool(attrs.secure), bool(attrs.unspecified)])
        return 0x5ec0 | int(bool(attrs.secure))

    def write(self, region, offset, value, size, attrs):
        pass


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return [type(e).__name__, str(e)]
    return 'ok'


def rd(view, addr, n=4, **kw):
    try:
        return view.read(addr, n, **kw).hex()
    except BaseException as e:
        return type(e).__name__


keep = {}


def build(m):
    ext = m._ext
    s = m.add_view('s')
    ns = m.add_view('ns', base='system')
    iso = m.add_view('iso', base=None)
    keep.update(s=s, ns=ns, iso=iso)
    out['views'] = [[v.path, v.size, v.container, v.mapped,
                     ext.memory_region_info(v.path)['machine_lifetime']]
                    for v in (s, ns, iso)]
    out['view_refused'] = {
        'dup': outcome(m.add_view, 's'),
        'name': outcome(m.add_view, 'a b'),
        'base': outcome(m.add_view, 'x', base='secure'),
        'no_priority': outcome(m.add_view, 'x', base_priority=-2),
        'c_dup': outcome(ext._board_add_view, m.handle, 'ns', False),
        'unmap': outcome(s.unmap),
        'remove': outcome(s.remove),
        'c_remove': outcome(ext._board_remove_region, m.handle, s.path),
        'c_unmap': outcome(ext._board_unmap_region, m.handle, s.path),
        # the view shows the system memory: an alias of it there loops
        'cycle': outcome(m.add_alias, 'loop', 0x6000_0000, s,
                         size=0x1000),
    }
    # the shared RAM, in the system memory; the program at 0
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, PROGRAM)
    # the secure-only RAM and the probe, in the view s; the view's base
    # (the system memory at -1) is no overlap
    secram = m.add_ram('secram', SEC, 0x1000, container=s)
    probe = SecureProbe()
    keep['probe'] = probe
    m.add_peripheral(probe, name='probe', base=PER, container=s)
    out['secram'] = [secram.container == s.path, secram.addr]
    # a view without a base: only what is mapped into it
    m.add_ram('isoram', 0x2000, 0x1000, container=iso)
    iso.write(0x2000, b'ISO!')
    s.write(SEC, b'SEC!')
    m.memory.write(0x200, b'SHRD')
    out['host'] = {
        's_sec': rd(s, SEC), 'ns_sec': rd(ns, SEC),
        'sys_sec': rd(m.memory, SEC),
        's_shared': rd(s, 0x200), 'ns_shared': rd(ns, 0x200),
        'iso_shared': rd(iso, 0x200), 'iso_own': rd(iso, 0x2000),
        'sys_iso': rd(m.memory, 0x2000),
        'ns_probe': rd(ns, PER),
    }
    # transaction attributes reach the device
    out['attrs'] = [rd(s, PER, attrs=Attrs(secure=True)),
                    rd(s, PER, attrs=Attrs()),
                    rd(s, PER),
                    rd(m.memory, 0x200, attrs=Attrs(secure=True)),
                    outcome(s.read, PER, 4, attrs={'secure': True})[0],
                    outcome(s.read, PER, 4, attrs=Attrs(space=4))[0],
                    outcome(m.memory.write, 0x200, b'x',
                            attrs=Attrs(pid=256))[0]]
    out['attrs_seen'] = list(probe.seen)
    # link values refused before QEMU (or by QEMU's link type check)
    container = m.add_container('linked', 0x7000_0000, 0x1000)
    unparented = Device('pl080')
    dma0 = Device('pl080', downstream=s)
    m.attach(dma0, name='dma0')
    dma1 = Device('pl080', downstream=container)
    m.attach(dma1, name='dma1')
    dev_region = Region(m, dma0.path + '/pl080[0]')
    out['link_refused'] = {
        'not_link': outcome(m.add_cpu, CPU, has_el3=s),
        'dev_region': outcome(Device, 'pl080', downstream=dev_region),
        'unparented': outcome(Device, 'pl080', downstream=unparented),
        'wrong_type': outcome(Device, 'pl080', downstream=dma1),
        'other': outcome(Device, 'pl080', downstream=1.5),
        'not_link_dev': outcome(Device, 'max78000-uart', chardev=s),
        'after_realize': outcome(dma0.props.__setitem__, 'downstream', ns),
    }
    unparented.close()
    # the strong link holds the container: it cannot be removed
    out['strong'] = [dma0.props['downstream'], dma1.props['downstream'],
                     outcome(container.unmap),
                     outcome(container.remove)[0]]
    # Device-valued and QOM-path links, and Device.destroy() of what a
    # link points at or into, found in QEMU: a wrapper link, a path link,
    # the link of a device outside the QOM tree (never attached, and
    # relinked before realize), a failed Device() (its finalize drops
    # the link), and a link to a region embedded in a register block
    us = []
    for i in range(5):
        u = Device('max78000-uart')
        m.attach(u, name=f'u{i}')
        us.append(u)
    gcr = Device('max78000-gcr', sram=s, uart0=us[0], uart1='/machine/u1')
    m.attach(gcr, name='gcr')
    loose = Device('max78000-gcr', uart0=us[2])
    loose.props['uart0'] = us[3]
    failed = outcome(Device, 'max78000-gcr', uart0=us[4], nope=1)
    blk = m.add_register_block(rb.BE_BLOCK, name='lblk')
    dma2 = Device('pl080', downstream=blk.path + '/BEBLK[0]')
    m.attach(dma2, name='dma2')
    dl = out['dev_link'] = {
        'read': [gcr.props['uart0'], gcr.props['uart1'],
                 gcr.props['uart2'], loose.props['uart0'],
                 dma2.props['downstream']],
        'wrapper': outcome(us[0].destroy),
        'path': outcome(us[1].destroy),
        'loose': outcome(us[3].destroy),
        'relinked': outcome(us[2].destroy),
        'failed': [failed[0], outcome(us[4].destroy)],
        'embedded': outcome(blk.destroy),
    }
    loose.close()
    dl['loose_closed'] = outcome(us[3].destroy)
    dl['after'] = [us[0].closed, us[1].closed, blk.closed,
                   gcr.props['uart0']]
    # the CPU's address spaces over the views; ns is the "memory" link
    cpu = m.add_cpu(CPU, has_el3=True,
                    **{'psci-conduit': PSCI_CONDUIT_SMC,
                       'memory': ns, 'secure-memory': s})
    keep['cpu'] = cpu
    out['cpu'] = [board._get_prop(ext, cpu.handle, 'memory'),
                  board._get_prop(ext, cpu.handle, 'secure-memory'),
                  ext._cpu_address_space_root(cpu.handle,
                                              Attrs(secure=True)),
                  ext._cpu_address_space_root(cpu.handle,
                                              Attrs(secure=False))]


m = Machine.local(target, build)
s, ns = keep['s'], keep['ns']
probe = keep['probe']
probe.seen.clear()
# the contents survive the machine-ready reset; views stay usable
out['ready'] = [rd(s, SEC), rd(ns, SEC), outcome(m.add_view, 'late')[0]]
out['status'] = m.run()
out['guest'] = [rd(m.memory, RESULT, 8), list(probe.seen)]
m.close()
out['after_close'] = [outcome(s.read, SEC, 4)[0], s.closed,
                      keep['cpu'].closed]
print(json.dumps(out))
'''


def run_child(timeout=180, script=None):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script or CHILD, _target()],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def check(out):
    full = (1 << 64) - 1
    assert out['views'] == [['/machine/s[0]', full, None, False, True],
                            ['/machine/ns[0]', full, None, False, True],
                            ['/machine/iso[0]', full, None, False, True]], \
        out['views']
    ref = out['view_refused']
    for key, kind, text in (
            ('dup', 'QEMUError', 'a view s exists'),
            ('name', 'ValueError', 'invalid view name'),
            ('base', 'ValueError', 'base must be'),
            ('no_priority', 'TypeError', 'base_priority'),
            ('c_dup', 'QEMUError', 'a view ns exists'),
            ('unmap', 'ValueError', 'never mapped'),
            ('remove', 'ValueError', 'not removed'),
            ('c_remove', 'QEMUError', 'not one the machine created'),
            ('c_unmap', 'QEMUError', 'not one the machine created'),
            ('cycle', 'QEMUError', 'contains the container')):
        assert ref[key][0] == kind and text in ref[key][1], (key, ref[key])
    assert out['secram'] == [True, 0x1000_0000], out['secram']
    # secure-only RAM through the secure view only; both views over
    # the shared system memory; a view without base sees its own only
    assert out['host'] == {
        's_sec': '53454321', 'ns_sec': 'MemoryAccessError',
        'sys_sec': 'MemoryAccessError',
        's_shared': '53485244', 'ns_shared': '53485244',
        'iso_shared': 'MemoryAccessError', 'iso_own': '49534f21',
        'sys_iso': '00000000',
        'ns_probe': 'MemoryAccessError',
    }, out['host']
    assert out['attrs'] == ['c15e0000', 'c05e0000', 'c05e0000', '53485244',
                            'TypeError', 'ValueError', 'ValueError'], \
        out['attrs']
    assert out['attrs_seen'] == [[True, False], [False, False],
                                 [False, True]], out['attrs_seen']
    lr = out['link_refused']
    for key, kind, text in (
            ('not_link', 'TypeError', 'is not a link'),
            ('dev_region', 'ValueError', "a device's region"),
            ('unparented', 'ValueError', 'not in the QOM tree'),
            ('wrong_type', 'QEMUError', ''),
            ('other', 'TypeError', 'value must be a str'),
            ('not_link_dev', 'TypeError', 'is not a link'),
            ('after_realize', 'ValueError', 'before the device is realized')):
        assert lr[key][0] == kind and text in lr[key][1], (key, lr[key])
    dl = out['dev_link']
    assert dl['read'] == ['/machine/u0', '/machine/u1', None, '/machine/u3',
                          '/machine/lblk/BEBLK[0]'], dl['read']
    for key, holder, prop in (('wrapper', '/machine/gcr', 'uart0'),
                              ('path', '/machine/gcr', 'uart1'),
                              ('loose', 'an unparented object', 'uart0'),
                              ('embedded', '/machine/dma2', 'downstream')):
        assert dl[key][0] == 'RuntimeError' and \
            f'the link property {prop} of {holder} points at' in \
            dl[key][1], (key, dl[key])
    assert dl['relinked'] == 'ok', dl['relinked']
    assert dl['failed'] == ['UnknownPropertyError', 'ok'], dl['failed']
    assert dl['loose_closed'] == 'ok', dl['loose_closed']
    assert dl['after'] == [False, False, False, '/machine/u0'], dl['after']
    assert out['strong'] == ['/machine/s[0]', '/machine/linked[0]', 'ok',
                             'QEMUError'], out['strong']
    # the links, and where the CPU's secure and non-secure accesses go
    assert out['cpu'] == ['/machine/ns[0]', '/machine/s[0]',
                          '/machine/s[0]', '/machine/ns[0]'], out['cpu']
    assert out['ready'] == ['53454321', 'MemoryAccessError', 'RuntimeError'], \
        out['ready']
    assert out['status'] == 0, out['status']
    # the guest in Secure SVC loaded the secure RAM and the probe (a
    # secure access) through its secure address space
    assert out['guest'] == ['53454321c15e0000', [[True, False]]], \
        out['guest']
    assert out['after_close'] == ['ValueError', True, True], \
        out['after_close']


def test_secure_view():
    """D65: views and link props over Arm's S/NS address spaces."""
    check(run_child())


test_secure_view.machine = True


def test_second_process():
    """The same machine again, in a process of its own."""
    check(run_child())


test_second_process.machine = True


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
