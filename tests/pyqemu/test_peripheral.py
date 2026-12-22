#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The MemoryRegion bridge of Python peripherals (U27): MMIORegion,
# AccessSize, Endian and the typed access errors of pyqemu.peripheral
# (re-exported by pyqemu.board), Machine.add_peripheral and the
# pyqemu-peripheral device type, and the container mapping of
# Device.mmio[n].map()/unmap(); and their qdev lifecycle (U28): realize,
# reset with ResetType, unrealize through Device.destroy and
# Machine.close, a failed realize (D26), the finalize release, the
# unmigratable vmsd (.agents/knowledge/patterns/python-peripheral-api.md
# sections 3, 4, 6 and 10); the error/GIL boundary (U29): wrapper calls
# refused inside a callback, a re-entrant and an off-BQL access refused
# without Python (U239), vm_stop() with a vCPU in a callback (U224);
# the runnable example (U30), peripheral_example.py: its registers,
# reset, destroy/teardown, second instance and error injection/clamping;
# and the IRQ outputs and link port hand-off (U217, D44): the deferred
# commit of IRQ levels after a callback (main thread, reset hold, vCPU
# with the guest's ISR), the IRQ_OUTPUTS/LINK_PORTS checks, and the BQL
# hand-off of the link port service from a thread without the BQL (a
# live and a retired device, a raising callback, _without_bql()); and
# the GPIO inputs (U300, D44): a C device's (PL061) outputs into a
# Python peripheral's gpio_input on the main and the vCPU thread, the
# link events it queues stamped with the edge's virtual time, re-entry
# from its own and another peripheral's IRQ commit, a raising callback,
# destroy refused while driven, no edge after the retirement.
#
# Machine.local() initializes QEMU in its process, once, so every
# machine scenario runs in a fresh child process that builds one
# machine, reports JSON and exits; this process never imports the
# extension.  The peripherals are in peripheral_build.py.
#
# Two ways to run it, with the build tree's pyvenv; on an ASan/UBSan
# build, preload the runtime and set the halt options as
# tests/pyqemu/meson.build does (the children inherit them):
#
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#   PYQEMU_PKGDIR=<build>/pyqemu \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_peripheral.py
#
# or without pytest, as the meson "pyqemu" suite does:
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_peripheral.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without PYQEMU_PKGDIR (or --pkgdir) the machine scenarios skip; a
# non-Arm module skips them too (exit 77 without pytest).

import argparse
import json
import os
import subprocess
import sys
import traceback

try:
    import pytest
except ImportError:  # the meson run
    pytest = None

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
if SRCROOT not in sys.path:
    sys.path.insert(0, SRCROOT)

# pylint: disable=wrong-import-position
from pyqemu import peripheral as pp  # noqa: E402  (pure Python)


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


if pytest is not None:
    machine = pytest.mark.skipif(_skip_reason() is not None,
                                 reason=str(_skip_reason()))
else:
    def machine(fn):
        fn.machine = True
        return fn

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

PREAMBLE = r'''
import json, sys, weakref
import peripheral_build as pb
from pyqemu.board import *
target = sys.argv[1]
out = {}


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return type(e).__name__
    return 'ok'


def read(m, addr, size):
    try:
        return m.memory.read(addr, size).hex()
    except MemoryError:
        raise
    except Exception as e:
        return [type(e).__name__, getattr(e, 'result', None)]


def write(m, addr, data):
    try:
        m.memory.write(addr, data)
        return 'ok'
    except Exception as e:
        return [type(e).__name__, getattr(e, 'result', None)]


def peripherals(m):
    return [d.path for d in m.sysbus.devices if d.type == 'pyqemu-peripheral']
'''


def child_env():
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run_child(body, timeout=180):
    proc = subprocess.run([sys.executable, '-c', PREAMBLE + body, _target()],
                          env=child_env(), cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    out = json.loads(proc.stdout.splitlines()[-1])
    out['_stderr'] = proc.stderr
    return out


def run_example_script(timeout=180):
    path = os.path.join(TESTS, 'peripheral_example.py')
    proc = subprocess.run([sys.executable, path, _target()],
                          env=child_env(), cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'example exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    out = json.loads(proc.stdout)
    out['_stderr'] = proc.stderr
    return out


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    return False


# --- Descriptors, in this process (pure Python) ----------------------------

def test_descriptors():
    r = pp.MMIORegion('regs', 0x10)
    assert (r.endian, r.valid, r.impl, r.accepts) == (
        pp.Endian.LITTLE, pp.AccessSize(1, 8, False),
        pp.AccessSize(1, 8, False), None)
    # access sizes
    assert raises(ValueError, pp.AccessSize, 3, 4)
    assert raises(ValueError, pp.AccessSize, 1, 16)
    assert raises(ValueError, pp.AccessSize, 4, 2)
    assert raises(TypeError, pp.AccessSize, True, 4)
    assert raises(TypeError, pp.AccessSize, 1, 4, 1)
    # names and sizes
    assert raises(ValueError, pp.MMIORegion, '', 0x10)
    assert raises(ValueError, pp.MMIORegion, 'a/b', 0x10)
    assert raises(ValueError, pp.MMIORegion, 'r', 0)
    assert raises(ValueError, pp.MMIORegion, 'r', (1 << 64) - 1)
    assert raises(TypeError, pp.MMIORegion, 'r', 1.0)
    # U232f: NATIVE is the legacy native endianness, refused
    assert raises(ValueError, pp.MMIORegion, 'r', 0x10,
                  endian=pp.Endian.NATIVE)
    assert raises(TypeError, pp.MMIORegion, 'r', 0x10, endian=2)
    assert pp.MMIORegion('r', 0x10, endian=pp.Endian.BIG).endian is \
        pp.Endian.BIG
    # memory_region_init_io() asserts impl.unaligned => valid.unaligned
    assert raises(ValueError, pp.MMIORegion, 'r', 0x10,
                  impl=pp.AccessSize(1, 8, True))
    pp.MMIORegion('r', 0x10, valid=pp.AccessSize(1, 8, True),
                  impl=pp.AccessSize(1, 8, True))
    # a big-endian region cannot round up (negative shift in the core)
    assert raises(ValueError, pp.MMIORegion, 'r', 0x10,
                  endian=pp.Endian.BIG, valid=pp.AccessSize(1, 4),
                  impl=pp.AccessSize(4, 4))
    # U225: accepts is deferred
    assert raises(ValueError, pp.MMIORegion, 'r', 0x10,
                  accepts=lambda *a: True)
    # the typed errors and their MemTxResult bits
    assert (pp.PeripheralBusError.result, pp.PeripheralDecodeError.result,
            pp.PeripheralAccessDenied.result,
            pp.PeripheralAccessError.result) == (1, 2, 4, 1)
    assert pp.PeripheralAccessError('x', result=6).result == 6
    assert issubclass(pp.PeripheralDecodeError, pp.PeripheralAccessError)
    # the region checks of add_peripheral, before QEMU (U231)
    assert raises(TypeError, pp._regions, object())
    assert raises(ValueError, pp._regions, NoReset())
    assert raises(ValueError, pp._regions, Many(pp.MAX_REGIONS + 1))
    assert len(pp._regions(Many(pp.MAX_REGIONS))) == 32
    dup = Many(2)
    dup.REGIONS = (pp.MMIORegion('a', 0x10), pp.MMIORegion('a', 0x10))
    assert raises(ValueError, pp._regions, dup)
    bad = Many(0)
    bad.REGIONS = ('r',)
    assert raises(TypeError, pp._regions, bad)
    # U28: the reset kinds, QEMU's ResetType values
    assert [(k.name, k.value) for k in pp.ResetType] == [
        ('COLD', 0), ('SNAPSHOT_LOAD', 1), ('WAKEUP', 2),
        ('S390_CPU_INITIAL', 3), ('S390_CPU_NORMAL', 4)]
    # realize and unrealize default to doing nothing
    assert Many(0).realize() is None and Many(0).unrealize() is None


class NoReset(pp.Peripheral):
    REGIONS = (pp.MMIORegion('n', 0x10),)


class Many(pp.Peripheral):
    def __init__(self, count):
        self.REGIONS = tuple(pp.MMIORegion(f'r{i}', 0x100)
                             for i in range(count))

    def reset(self, kind):
        pass


# --- Machine scenarios, each in a child process ----------------------------

@machine
def test_read_write_and_out_of_bounds():
    # The stored verify of U27: read and write registers through a
    # Python peripheral; an out-of-bounds access returns a typed error.
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    regs = pb.Regs(start=0x1234)
    dev = m.add_peripheral(regs, name='regs0', base=pb.BASE)
    out['dev'] = [dev.path, dev.type, len(dev.mmio), dev.peripheral is regs]
    out['mmio'] = [dev.mmio[0].mapped, dev.mmio[0].addr, dev.mmio[0].size]
    out['read0'] = read(m, pb.BASE, 4)
    out['write4'] = write(m, pb.BASE + 4, b'\x78\x56\x34\x12')
    out['regs'] = list(regs.regs)
    out['read4'] = read(m, pb.BASE + 4, 4)
    # not a register: the model's own decode error
    out['read_2'] = read(m, pb.BASE + 2, 2)
    regs.calls.clear()
    # out of bounds: the core rounds a 1-byte access at the last byte
    # up to impl.min (4) at the same offset; the shim's bounds check
    # refuses it without calling Python (MEMTX_DECODE_ERROR)
    narrow = pb.Pattern(pb.pattern('narrow', valid=(1, 4), impl=(4, 4)))
    ndev = m.add_peripheral(narrow, name='narrow0', base=pb.BASE + 0x1000)
    out['oob_round'] = read(m, pb.BASE + 0x100f, 1)
    out['in_round'] = read(m, pb.BASE + 0x100c, 1)
    out['narrow_calls'] = narrow.calls
    # straight to the region (no flat view): offsets past the end and
    # an offset whose end wraps 2**64
    wide = pb.Pattern(pb.pattern('wide', unaligned=True))
    wdev = m.add_peripheral(wide, name='wide0')
    ext = m._ext
    out['disp_ok'] = ext._peripheral_dispatch(wdev.handle, 0, 0x8, 8, False)
    out['disp_end'] = ext._peripheral_dispatch(wdev.handle, 0, 0xe, 4, False)
    out['disp_past'] = ext._peripheral_dispatch(wdev.handle, 0, 0x10, 1,
                                                True, 0xff)
    out['disp_wrap'] = ext._peripheral_dispatch(wdev.handle, 0,
                                                (1 << 64) - 4, 8, False)
    out['disp_bad'] = [outcome(ext._peripheral_dispatch, wdev.handle, 1, 0,
                               4, False),
                       outcome(ext._peripheral_dispatch, wdev.handle, 0, 0,
                               3, False)]
    out['wide_calls'] = wide.calls
    out['flags'] = ext._peripheral_flags(dev.handle)
    out['regs_calls'] = list(regs.calls)


m = Machine.local(target, build)
# after machine-ready, the same path; the machine-ready reset (U28)
# reset the registers
out['ready_read'] = read(m, pb.BASE + 4, 4)
out['ready_unmapped'] = read(m, pb.BASE + 0x10, 4)
m.close()
print(json.dumps(out))
''')
    assert out['dev'] == ['/machine/regs0', 'pyqemu-peripheral', 1, True]
    assert out['mmio'] == [True, 0x4000_0000, 0x10]
    assert out['read0'] == '34120000'
    assert out['write4'] == 'ok'
    assert out['regs'] == [0x1234, 0x12345678, 0, 0]
    assert out['read4'] == '78563412'
    assert out['read_2'] == ['MemoryAccessError', 2]
    assert out['oob_round'] == ['MemoryAccessError', 2]
    # rounded up to 4 bytes at 0xc; the low byte of the LE value
    assert out['in_round'] == '50'
    assert out['narrow_calls'] == [['r', 0, 0xc, 4]]
    assert out['disp_ok'] == [0, 0x11223344 + 8]
    assert out['disp_end'] == [2, 0]
    assert out['disp_past'] == [2, 0xff]
    assert out['disp_wrap'] == [2, 0]
    assert out['disp_bad'] == ['QEMUError', 'QEMUError']
    assert out['wide_calls'] == [['r', 0, 8, 8]]
    assert out['flags'] == {'bound': True, 'regions': True, 'ready': True,
                            'released': False}
    assert out['regs_calls'] == []
    assert out['ready_read'] == '00000000'
    assert out['ready_unmapped'] == ['MemoryAccessError', 2]


@machine
def test_vcpu_access():
    # A guest load and store reach the peripheral on the vCPU thread,
    # with the BQL held and the GIL taken by the trampoline while run()
    # released it; the guest then powers the machine off.
    out = run_child(r'''
import threading
regs = pb.Regs(start=0xcafe)


def build(m):
    m.add_cpu(pb.CPU_TYPE, **{'psci-conduit': pb.PSCI_CONDUIT_HVC})
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, pb.VCPU_PROGRAM)
    m.add_peripheral(regs, name='regs0', base=pb.BASE)


m = Machine.local(target, build)
out['status'] = m.run()
out['calls'] = regs.calls
out['regs'] = regs.regs
out['vcpu_thread'] = (len(regs.threads) == 1 and
                      threading.get_ident() not in regs.threads)
m.close()
print(json.dumps(out))
''')
    assert out['status'] == 0
    assert out['calls'] == [['r', 0, 0, 4], ['w', 0, 4, 4, 0xcafe]]
    assert out['regs'] == [0xcafe, 0xcafe, 0, 0]
    assert out['vcpu_thread'] is True


@machine
def test_split_round_and_valid_sizes():
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    # valid 1..8, impl 1..4: an 8-byte access is split into two 4-byte
    # callbacks, low half first (little-endian)
    split = pb.Pattern(pb.pattern('split', valid=(1, 8), impl=(1, 4)))
    m.add_peripheral(split, base=pb.BASE)
    out['split_read'] = read(m, pb.BASE, 8)
    out['split_write'] = write(m, pb.BASE, bytes(range(1, 9)))
    out['split_calls'] = split.calls
    # impl 4..4: a 1- or 2-byte access is rounded up to 4 bytes
    rnd = pb.Pattern(pb.pattern('round', valid=(1, 8), impl=(4, 4)))
    m.add_peripheral(rnd, base=pb.BASE + 0x1000)
    out['round_read'] = read(m, pb.BASE + 0x1000, 2)
    out['round_write'] = write(m, pb.BASE + 0x1004, b'\xab')
    out['round_calls'] = rnd.calls
    # valid 4..4: other sizes are decode errors of the core, unaligned
    # accesses too; the model is not called
    strict = pb.Pattern(pb.pattern('strict', valid=(4, 4), impl=(4, 4)))
    m.add_peripheral(strict, base=pb.BASE + 0x2000)
    out['strict_1'] = read(m, pb.BASE + 0x2000, 1)
    out['strict_unaligned'] = read(m, pb.BASE + 0x2002, 4)
    out['strict_4'] = read(m, pb.BASE + 0x2004, 4)
    out['strict_calls'] = strict.calls
    out['attrs'] = [strict.attrs[0].unspecified, strict.attrs[0].secure,
                    type(strict.attrs[0]).__name__]


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out['split_read'] == '4433221148332211'
    assert out['split_write'] == 'ok'
    assert out['split_calls'] == [['r', 0, 0, 4], ['r', 0, 4, 4],
                                  ['w', 0, 0, 4, 0x04030201],
                                  ['w', 0, 4, 4, 0x08070605]]
    assert out['round_read'] == '4433'
    assert out['round_write'] == 'ok'
    assert out['round_calls'] == [['r', 0, 0, 4], ['w', 0, 4, 4, 0xab]]
    assert out['strict_1'] == ['MemoryAccessError', 2]
    assert out['strict_unaligned'] == ['MemoryAccessError', 2]
    assert out['strict_4'] == '48332211'
    assert out['strict_calls'] == [['r', 0, 4, 4]]
    assert out['attrs'] == [True, False, 'Attrs']


@machine
def test_endianness():
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    p = pb.Pattern(pb.pattern('le', valid=(4, 4), impl=(4, 4)),
                   pb.pattern('be', endian=Endian.BIG, valid=(4, 4),
                              impl=(4, 4)),
                   pb.pattern('be2', endian=Endian.BIG, valid=(1, 8),
                              impl=(1, 2)))
    dev = m.add_peripheral(p, base=pb.BASE)
    dev.mmio[1].map(pb.BASE + 0x100)
    dev.mmio[2].map(pb.BASE + 0x200)
    out['le'] = read(m, pb.BASE, 4)
    out['be'] = read(m, pb.BASE + 0x100, 4)
    out['le_w'] = write(m, pb.BASE, b'\x01\x02\x03\x04')
    out['be_w'] = write(m, pb.BASE + 0x100, b'\x01\x02\x03\x04')
    # a big-endian 4-byte access split into 2-byte halves: the high
    # half is at the lower offset
    p.calls.clear()
    out['be_split'] = write(m, pb.BASE + 0x200, b'\x01\x02\x03\x04')
    out['calls'] = p.calls


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out['le'] == '44332211'
    assert out['be'] == '11223344'
    assert out['le_w'] == out['be_w'] == 'ok'
    assert out['be_split'] == 'ok'
    assert out['calls'] == [['w', 2, 0, 2, 0x0102], ['w', 2, 2, 2, 0x0304]]


@machine
def test_overlap_and_priority():
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    m.add_peripheral(pb.Value(0xaaaaaaaa), name='low', base=pb.BASE)
    # refused before the device exists
    before = peripherals(m)
    out['overlap_base'] = outcome(m.add_peripheral, pb.Value(1),
                                  base=pb.BASE + 8)
    out['no_new_device'] = peripherals(m) == before
    high = m.add_peripheral(pb.Value(0xbbbbbbbb), name='high')
    out['overlap_map'] = outcome(high.mmio[0].map, pb.BASE + 8)
    high.mmio[0].map(pb.BASE + 8, priority=1)
    out['low_only'] = read(m, pb.BASE, 4)
    out['high_wins'] = read(m, pb.BASE + 8, 4)
    out['high_tail'] = read(m, pb.BASE + 0x14, 4)
    under = m.add_peripheral(pb.Value(0xcccccccc), name='under')
    under.mmio[0].map(pb.BASE + 4, priority=-1)
    out['under_loses'] = read(m, pb.BASE + 4, 4)
    out['bad_priority'] = [outcome(under.mmio[0].map, 0, priority=1 << 31),
                           outcome(under.mmio[0].map, 0, priority='1'),
                           outcome(m.add_peripheral, pb.Value(1),
                                   priority=1)]
    out['peripherals'] = peripherals(m)


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out['overlap_base'] == 'ValueError'
    assert out['no_new_device'] is True
    assert out['overlap_map'] == 'ValueError'
    assert out['low_only'] == 'aaaaaaaa'
    assert out['high_wins'] == 'bbbbbbbb'
    assert out['high_tail'] == 'bbbbbbbb'
    assert out['under_loses'] == 'aaaaaaaa'
    assert out['bad_priority'] == ['ValueError', 'TypeError', 'ValueError']
    assert out['peripherals'] == ['/machine/low', '/machine/high',
                                  '/machine/under']


@machine
def test_errors_and_clamping():
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    err = pb.Raising()
    dev = m.add_peripheral(err, name='err', base=pb.BASE)
    out['reads'] = [read(m, pb.BASE + 8 * n, 4)
                    for n in range(len(pb.Raising.ACTIONS))]
    out['writes'] = [write(m, pb.BASE + 8 * n, b'\0\0\0\0')
                     for n in range(4)]
    out['binding'] = [dev._binding.errors, dev._binding.last_error]
    m.add_peripheral(pb.Split(), name='split', base=pb.BASE + 0x1000)
    out['ored'] = read(m, pb.BASE + 0x1000, 8)
    m.add_peripheral(pb.Default(), name='default', base=pb.BASE + 0x2000)
    out['default'] = [read(m, pb.BASE + 0x2000, 4),
                      write(m, pb.BASE + 0x2000, b'\0\0\0\0')]


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    err = ['MemoryAccessError', 1]
    assert out['reads'] == [
        '5a5a5a5a',                          # ok
        err,                                 # PeripheralBusError
        ['MemoryAccessError', 2],            # PeripheralDecodeError
        ['MemoryAccessError', 4],            # PeripheralAccessDenied
        err,                                 # result 0 -> MEMTX_ERROR
        ['MemoryAccessError', 6],            # result 6 kept
        err,                                 # result 99 -> MEMTX_ERROR
        err,                                 # result 'x' -> MEMTX_ERROR
        err,                                 # result True -> MEMTX_ERROR
        err,                                 # ValueError
        err,                                 # SystemExit (BaseException)
        err,                                 # 'not an int'
        err,                                 # None
        err,                                 # True (a bool is not an int)
        'ffffffff',                          # -1, masked
        '00000000',                          # 1 << 70, masked
    ]
    assert out['writes'] == ['ok', err, ['MemoryAccessError', 2],
                             ['MemoryAccessError', 4]]
    # ValueError, SystemExit and the three bad return values of read()
    assert out['binding'][0] == 5
    assert out['binding'][1] == 'read: TypeError: read() returned bool, ' \
                                'not an int'
    assert out['_stderr'].count('pyqemu: peripheral Raising read: '
                                'ValueError: model bug') == 1
    assert out['ored'] == ['MemoryAccessError', 1 | 4]
    assert out['default'] == [['MemoryAccessError', 2],
                              ['MemoryAccessError', 2]]


@machine
def test_contained_mapping():
    # U226: a mapping into a container is tracked, refused twice,
    # unmapped by its container's path, and removed by destroy().
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ram = m.add_ram('sram', 0x2000_0000, 0x1_0000)
    m.memory.write(0x2000_0100, b'\xee' * 4)
    p = pb.Value(0x12345678)
    dev = m.add_peripheral(p, name='inram', base=0x100, container=ram)
    mm = dev.mmio[0]
    out['info'] = [mm.mapped, mm.addr, mm.contained, mm.container]
    out['read'] = read(m, 0x2000_0100, 4)
    out['remap'] = [outcome(mm.map, 0x200, container=ram),
                    outcome(mm.map, pb.BASE)]
    other = m.add_peripheral(pb.Value(0x99), name='other')
    out['overlap_in'] = outcome(other.mmio[0].map, 0x108, container=ram)
    out['too_big'] = outcome(other.mmio[0].map, 0xfff8, container=ram)
    other.mmio[0].map(0x108, priority=2, container=ram)
    out['other_wins'] = read(m, 0x2000_0108, 4)
    other.mmio[0].unmap()
    out['unmapped'] = [other.mmio[0].contained, read(m, 0x2000_0108, 4),
                       outcome(other.mmio[0].unmap)]
    # the system memory as container is the sysbus path
    other.mmio[0].map(pb.BASE, container=m.memory)
    out['sysmem'] = [other.mmio[0].mapped, other.mmio[0].addr]
    other.mmio[0].unmap()
    out['sysmem_unmapped'] = other.mmio[0].contained
    # the region inside itself, and a mapping made behind the wrapper
    ext = m._ext
    own_region = other.path + '/v[0]'
    out['cycle'] = outcome(ext._mmio_map_in, other.handle, 0, own_region, 0)
    ext._mmio_map_in(other.handle, 0, ram.path, 0x400)
    out['destroy_foreign'] = outcome(other.destroy)
    ext._mmio_unmap_in(other.handle, 0, ram.path)
    # a stock sysbus device in the container
    uart = Device('pl011')
    m.attach(uart, name='uart0')
    uart.mmio[0].map(0x1000, container=ram)
    out['uart'] = [uart.mmio[0].container, read(m, 0x2000_1fe0, 4)]
    uart.destroy()
    out['uart_gone'] = read(m, 0x2000_1fe0, 4)
    # destroy unmaps the contained region and releases the peripheral
    ref = weakref.ref(p)
    del p
    binding = dev._binding
    dev.destroy()
    out['destroyed'] = [ref() is None, binding.released,
                        read(m, 0x2000_0100, 4)]


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out['info'] == [False, None, True, '/machine/sram[0]']
    assert out['read'] == '78563412'
    assert out['remap'] == ['ValueError', 'ValueError']
    assert out['overlap_in'] == 'ValueError'
    assert out['too_big'] == 'ValueError'
    assert out['other_wins'] == '99000000'
    # the peripheral at 0x100 shows through again
    assert out['unmapped'] == [False, '78563412', 'ValueError']
    assert out['sysmem'] == [True, 0x4000_0000]
    assert out['sysmem_unmapped'] is False
    assert out['cycle'] == 'ValueError'
    assert out['destroy_foreign'] == 'RuntimeError'
    # PL011 PeriphID0 is 0x11
    assert out['uart'] == ['/machine/sram[0]', '11000000']
    assert out['uart_gone'] == '00000000'
    assert out['destroyed'] == [True, True, 'eeeeeeee']


@machine
def test_add_peripheral_failure_cleanup():
    # A failed add_peripheral() leaves no device, no binding holding the
    # peripheral, and a reusable name: an alias container and a taken
    # name are refused before the device is created; a failure after
    # the bind (attach) or after the attach (map) removes the device.
    out = run_child(r'''
import gc


def gone(ref):
    gc.collect()
    return ref() is None


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    flash = Device('cfi.pflash02', name='flash', width=4, mappings=2,
                   **{'sector-length': 0x1000, 'num-blocks': 1})
    m.attach(flash, name='flash')
    alias = Region(m, flash.path + '/pflash-alias[0]')
    out['alias'] = m._ext.memory_region_info(alias.path)['alias']
    before = peripherals(m)
    # alias container: refused before the device exists
    p = pb.Value(1)
    ref = weakref.ref(p)
    out['alias_base'] = outcome(m.add_peripheral, p, name='p0', base=0,
                                container=alias)
    del p
    out['alias_clean'] = [peripherals(m) == before, gone(ref)]
    # the name is free
    p0 = m.add_peripheral(pb.Value(2), name='p0', base=pb.BASE)
    out['alias_map'] = outcome(p0.mmio[0].unmap)
    out['alias_direct'] = outcome(p0.mmio[0].map, 0, container=alias)
    # a taken name: refused before the device exists
    before = peripherals(m)
    p = pb.Value(3)
    ref = weakref.ref(p)
    out['dup_name'] = outcome(m.add_peripheral, p, name='p0')
    out['dup_prop'] = outcome(m.add_peripheral, p, name='dump-guest-core')
    del p
    out['dup_clean'] = [peripherals(m) == before, gone(ref)]
    # a failure after the bind, in attach: the never-realized device is
    # unbound, so the peripheral is released
    real_attach = Machine.attach

    def failing_attach(self, dev, bus=None, name=None):
        raise ValueError('injected attach failure')

    Machine.attach = failing_attach
    p = pb.Value(4)
    ref = weakref.ref(p)
    try:
        out['attach_fail'] = outcome(m.add_peripheral, p, name='p1')
    finally:
        Machine.attach = real_attach
    del p
    out['attach_clean'] = [peripherals(m) == before, gone(ref)]
    # a failure after the attach, in map: the device is destroyed
    real_map = MMIO.map

    def failing_map(self, *args, **kwargs):
        raise RuntimeError('injected map failure')

    MMIO.map = failing_map
    p = pb.Value(5)
    ref = weakref.ref(p)
    try:
        out['map_fail'] = outcome(m.add_peripheral, p, name='p1',
                                  base=pb.BASE + 0x1000)
    finally:
        MMIO.map = real_map
    del p
    out['map_clean'] = [peripherals(m) == before, gone(ref),
                        read(m, pb.BASE + 0x1000, 4)]
    # the name and the address are free
    p1 = m.add_peripheral(pb.Value(6), name='p1', base=pb.BASE + 0x1000)
    out['reuse'] = [p1.path, read(m, pb.BASE + 0x1000, 4)]
    out['raw_unbind'] = outcome(m._ext._peripheral_unbind, p1.handle)


m = Machine.local(target, build)
out['phase'] = m.phase
m.close()
print(json.dumps(out))
''')
    assert out['alias'] is True
    assert out['alias_base'] == 'ValueError'
    assert out['alias_clean'] == [True, True]
    assert out['alias_map'] == 'ok'
    assert out['alias_direct'] == 'ValueError'
    assert out['dup_name'] == 'ValueError'
    assert out['dup_prop'] == 'ValueError'
    assert out['dup_clean'] == [True, True]
    assert out['attach_fail'] == 'ValueError'
    assert out['attach_clean'] == [True, True]
    assert out['map_fail'] == 'RuntimeError'
    assert out['map_clean'] == [True, True, ['MemoryAccessError', 2]]
    assert out['reuse'] == ['/machine/p1', '06000000']
    # a realized peripheral is released by its unrealize, not unbound
    assert out['raw_unbind'] == 'QEMUError'
    assert out['phase'] == 'ready'


@machine
def test_region_count_and_binding_rules():
    # U231: more than 32 regions is refused before C; 32 work.  An
    # unbound pyqemu-peripheral fails its realize (D26).
    out = run_child(r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    before = peripherals(m)
    out['too_many'] = outcome(m.add_peripheral, pb.Many(33))
    out['no_reset'] = outcome(m.add_peripheral, pb.NoReset())
    out['not_peripheral'] = outcome(m.add_peripheral, object())
    out['base_no_region'] = outcome(m.add_peripheral, pb.Many(0), base=0)
    out['bad_name'] = outcome(m.add_peripheral, pb.Many(1), name='a/b')
    out['no_new_device'] = peripherals(m) == before
    dev = m.add_peripheral(pb.Many(32), name='many')
    out['many'] = [len(dev.mmio), dev.mmio[31].size]
    dev.mmio[31].map(pb.BASE)
    out['many_read'] = read(m, pb.BASE, 4)
    ext = m._ext
    out['bind_twice'] = outcome(ext._peripheral_bind, dev.handle, pb.Many(1),
                                [], PeripheralAccessError, Attrs)
    out['bind_other'] = outcome(ext._peripheral_bind, m.sysbus.handle,
                                pb.Many(1), [], PeripheralAccessError, Attrs)
    raw = Device('pyqemu-peripheral')
    out['bind_native'] = outcome(ext._peripheral_bind, raw.handle,
                                 pb.Many(1),
                                 [('r', 16, 0, 1, 8, False, 1, 8, False)],
                                 PeripheralAccessError, Attrs)
    out['bind_33'] = outcome(ext._peripheral_bind, raw.handle, pb.Many(1),
                             [('r', 16, 2, 1, 8, False, 1, 8, False)] * 33,
                             PeripheralAccessError, Attrs)
    out['bind_c_check'] = outcome(ext._peripheral_bind, raw.handle,
                                  pb.Many(1),
                                  [('r', 16, 2, 3, 8, False, 1, 8, False)],
                                  PeripheralAccessError, Attrs)
    out['raw_flags'] = ext._peripheral_flags(raw.handle)
    try:
        m.attach(raw, name='raw')
        out['unbound'] = 'ok'
    except Exception as e:
        out['unbound'] = [type(e).__name__, str(e)]


try:
    Machine.local(target, build)
    out['result'] = 'ok'
except Exception as e:
    out['result'] = [type(e).__name__, type(e.__cause__).__name__]
print(json.dumps(out))
''')
    assert out['too_many'] == 'ValueError'
    assert out['no_reset'] == 'ValueError'
    assert out['not_peripheral'] == 'TypeError'
    assert out['base_no_region'] == 'ValueError'
    assert out['bad_name'] == 'ValueError'
    assert out['no_new_device'] is True
    assert out['many'] == [32, 0x100]
    # Many.read returns the region index
    assert out['many_read'] == '1f000000'
    assert out['bind_twice'] == 'ValueError'
    assert out['bind_other'] == 'TypeError'
    assert out['bind_native'] == 'ValueError'
    assert out['bind_33'] == 'ValueError'
    assert out['bind_c_check'] == 'QEMUError'
    assert out['raw_flags'] == {'bound': False, 'regions': False,
                                'ready': False, 'released': False}
    assert out['unbound'][0] == 'RealizeError'
    assert 'no Python peripheral is bound' in out['unbound'][1]
    assert out['result'] == ['ConstructionError', 'RealizeError']


@machine
def test_realize_reset_and_close():
    # U28: realize() once before any access, reset(kind) with the mapped
    # ResetType (an unknown type is COLD), a raising reset() logged and
    # dropped, hotpluggable false, savevm blocked (U227), and close()
    # calling unrealize() of every realized peripheral and releasing it
    # (U229), a raising unrealize() and a dropped Device wrapper too.
    out = run_child(r'''
import gc
log = []
refs = {}
bindings = {}
kept = []


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    out['blocked_before'] = ext._savevm_blocked()
    p1 = pb.Life(log, 1)
    refs[1] = weakref.ref(p1)
    dev = m.add_peripheral(p1, name='life1', base=pb.BASE)
    del p1
    bindings[1] = dev._binding
    # a wrapper kept past close(): it must not keep the peripheral
    kept.append(dev)
    out['after_add'] = list(log)
    out['read'] = read(m, pb.BASE, 4)
    out['hotpluggable'] = dev.props['hotpluggable']
    out['blocked'] = ext._savevm_blocked()
    out['flags'] = ext._peripheral_flags(dev.handle)
    del log[:]
    write(m, pb.BASE, b'\x05\0\0\0')
    dev.reset()
    out['after_reset'] = read(m, pb.BASE, 4)
    for n in (0, 1, 2, 3, 4, 5, 99, -1):
        ext._peripheral_reset(dev.handle, n)
    out['resets'] = list(log)
    # a second instance, whose reset() raises: written to stderr and
    # dropped; the other resets go on
    p2 = pb.Life(log, 2, fail=('reset',))
    refs[2] = weakref.ref(p2)
    dev2 = m.add_peripheral(p2, name='life2', base=pb.BASE + 0x1000)
    del p2
    bindings[2] = dev2._binding
    write(m, pb.BASE + 0x1000, b'\x07\0\0\0')
    del log[:]
    m.sysbus.reset()
    out['bus_reset'] = sorted(log)
    out['bad_reset'] = [read(m, pb.BASE + 0x1000, 4), bindings[2].errors,
                        bindings[2].last_error]
    # a third, whose unrealize() raises; its Device wrapper is dropped
    p3 = pb.Life(log, 3, fail=('unrealize',))
    refs[3] = weakref.ref(p3)
    dev3 = m.add_peripheral(p3, name='life3')
    bindings[3] = dev3._binding
    del p3, dev3
    del log[:]


m = Machine.local(target, build)
# the machine-ready reset
out['ready_log'] = sorted(log)
del log[:]
m.reset()
out['machine_reset'] = sorted(log)
del log[:]
m.close()
gc.collect()
out['close_log'] = sorted(log)
out['closed'] = [m._construction._peripherals_closed,
                 [bindings[n].released for n in (1, 2, 3)],
                 [refs[n]() is None for n in (1, 2, 3)]]
out['kept'] = [kept[0].closed, kept[0]._peripheral is None,
               kept[0]._binding is None, outcome(lambda: kept[0].peripheral)]
print(json.dumps(out))
''')
    cold = ['reset', 'COLD']
    assert out['blocked_before'] is None
    assert out['after_add'] == [[1, 'realize']]
    assert out['read'] == '01000000'
    assert out['hotpluggable'] is False
    assert out['blocked'].startswith('State blocked by non-migratable '
                                     'device')
    assert out['flags'] == {'bound': True, 'regions': True, 'ready': True,
                            'released': False}
    assert out['after_reset'] == '01000000'
    assert out['resets'] == [[1] + cold] + [
        [1, 'reset', k] for k in ('COLD', 'SNAPSHOT_LOAD', 'WAKEUP',
                                  'S390_CPU_INITIAL', 'S390_CPU_NORMAL',
                                  'COLD', 'COLD', 'COLD')]
    assert out['bus_reset'] == [[1] + cold, [2] + cold]
    # the raising reset left the written value
    assert out['bad_reset'] == ['07000000', 1,
                                'reset: ValueError: injected reset failure 2']
    assert out['ready_log'] == [[1] + cold, [2] + cold, [3] + cold]
    assert out['machine_reset'] == out['ready_log']
    assert out['close_log'] == [[1, 'unrealize'], [2, 'unrealize'],
                                [3, 'unrealize']]
    assert out['closed'] == [3, [True] * 3, [True] * 3]
    assert out['kept'] == [True, True, True, 'ValueError']
    assert ('pyqemu: peripheral Life.reset() raised ValueError: injected '
            'reset failure 2') in out['_stderr']
    assert ('pyqemu: peripheral Life.unrealize() raised KeyError: '
            "'injected unrealize failure 3'") in out['_stderr']


@machine
def test_destroy_rerealize_and_second_instance():
    # U28: Device.destroy() calls unrealize() once and releases the
    # peripheral; the regions no longer reach Python; a realize after an
    # unrealize is refused (U232c); unbinding an unrealized device is
    # not an error (U238); a second instance takes the name and address.
    out = run_child(r'''
import gc
log = []


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    p = pb.Life(log, 1)
    ref = weakref.ref(p)
    dev = m.add_peripheral(p, name='life', base=pb.BASE)
    del p
    binding = dev._binding
    handle = ext.object_ref(dev.handle)
    dev.destroy()
    gc.collect()
    out['destroyed'] = [list(log), binding.released, ref() is None,
                        read(m, pb.BASE, 4), ext._peripheral_flags(handle),
                        ext._savevm_blocked()]
    out['dispatch'] = ext._peripheral_dispatch(handle, 0, 0, 4, False)
    out['unbind'] = outcome(ext._peripheral_unbind, handle)
    try:
        ext.object_property_set_bool(handle, 'realized', True)
        out['rerealize'] = 'ok'
    except Exception as e:
        out['rerealize'] = [type(e).__name__, str(e)]
    out['log_after'] = list(log)
    ext.object_unref(handle)
    # a second instance, same name and address
    del log[:]
    dev2 = m.add_peripheral(pb.Life(log, 2), name='life', base=pb.BASE)
    out['second'] = [dev2.path, read(m, pb.BASE, 4)]
    # unrealize -> realize of the second, through QOM
    ext.qdev_unrealize(dev2.handle)
    out['unrealized'] = [list(log), dev2._binding.released,
                         read(m, pb.BASE, 4), dev2.mmio[0].mapped]
    try:
        ext.object_property_set_bool(dev2.handle, 'realized', True)
        out['rerealize2'] = 'ok'
    except Exception as e:
        out['rerealize2'] = [type(e).__name__, str(e)]
    dev2.destroy()
    out['log2'] = list(log)
    # unrealize() re-entering the release (an unbind from inside it):
    # a no-op, the device's release still runs exactly once
    del log[:]
    holder = []
    p3 = pb.Life(log, 3, on_unrealize=lambda: holder.append(
        outcome(ext._peripheral_unbind, holder[0])))
    ref3 = weakref.ref(p3)
    dev3 = m.add_peripheral(p3, name='life3')
    del p3
    binding3 = dev3._binding
    holder.append(ext.object_ref(dev3.handle))
    dev3.destroy()
    gc.collect()
    out['reentrant'] = [holder[1:], list(log), binding3.released,
                        ref3() is None, binding3.errors]
    ext.object_unref(holder[0])
    out['peripherals'] = peripherals(m)


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out['destroyed'] == [[[1, 'realize'], [1, 'unrealize']], True, True,
                                ['MemoryAccessError', 2],
                                {'bound': True, 'regions': True,
                                 'ready': False, 'released': True}, None]
    # straight to the region: a decode error, Python is not called
    assert out['dispatch'] == [2, 0]
    assert out['unbind'] == 'ok'
    assert out['rerealize'][0] == 'QEMUError'
    assert 'was released' in out['rerealize'][1]
    assert out['log_after'] == [[1, 'realize'], [1, 'unrealize']]
    assert out['second'] == ['/machine/life', '02000000']
    assert out['unrealized'] == [[[2, 'realize'], [2, 'unrealize']], True,
                                 ['MemoryAccessError', 2], False]
    assert out['rerealize2'][0] == 'QEMUError'
    assert 'was released' in out['rerealize2'][1]
    assert out['log2'] == [[2, 'realize'], [2, 'unrealize']]
    assert out['reentrant'] == [['ok'], [[3, 'realize'], [3, 'unrealize']],
                                True, True, 0]
    assert out['peripherals'] == []


@machine
def test_failed_realize():
    # U28/D26: a raising realize() fails the device's realize: RealizeError
    # at add_peripheral() naming the exception, no device left, the
    # binding released, no unrealize(); Machine.local raises
    # ConstructionError and never runs.  A raw binding whose realize
    # failed is not realized again (regions initialized, U232c), and its
    # finalize, on the RCU thread, releases it (U228).
    out = run_child(r'''
import gc
log = []


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    before = peripherals(m)
    flags = []
    real_unbind = ext._peripheral_unbind

    def spy_unbind(h):
        real_unbind(h)
        flags.append(ext._peripheral_flags(h))

    ext._peripheral_unbind = spy_unbind
    try:
        m.add_peripheral(pb.Life(log, 1, fail=('realize',)), name='bad',
                         base=pb.BASE)
        out['add'] = 'ok'
    except Exception as e:
        out['add'] = [type(e).__name__, str(e), e.typename, e.path]
    finally:
        ext._peripheral_unbind = real_unbind
    out['clean'] = [peripherals(m) == before, flags, list(log),
                    read(m, pb.BASE, 4), 'bad' in m.props, m.phase]
    # a raw binding
    del log[:]
    p = pb.Life(log, 2, fail=('realize',))
    ref = weakref.ref(p)
    raw = Device('pyqemu-peripheral')
    binding = ext._peripheral_bind(raw.handle, p, pb.life_specs(),
                                   PeripheralAccessError, Attrs,
                                   reset_type=ResetType)
    del p
    out['raw_attach'] = outcome(m.attach, raw)
    out['raw_flags'] = ext._peripheral_flags(raw.handle)
    try:
        ext.object_property_set_bool(raw.handle, 'realized', True)
        out['raw_again'] = 'ok'
    except Exception as e:
        out['raw_again'] = [type(e).__name__, str(e)]
    out['raw_log'] = list(log)
    # the last reference is the bus's, dropped through call_rcu(): the
    # finalize runs on the RCU thread and releases the binding there
    raw.close()
    gc.collect()
    out['before_rcu'] = [binding.released, ref() is None]
    ext._drain_call_rcu()
    gc.collect()
    out['after_rcu'] = [binding.released, ref() is None]


try:
    m = Machine.local(target, build)
    out['result'] = 'ok'
    m.run()
    out['ran'] = True
except Exception as e:
    out['result'] = [type(e).__name__, type(e.__cause__).__name__,
                     str(e.__cause__)]
print(json.dumps(out))
''')
    msg = 'Life.realize() raised RuntimeError: injected realize failure 1'
    assert out['add'][0] == 'RealizeError'
    assert msg in out['add'][1]
    assert out['add'][2:] == ['pyqemu-peripheral', '/machine/bad']
    assert out['clean'] == [True,
                            [{'bound': True, 'regions': True, 'ready': False,
                              'released': True}],
                            [[1, 'realize']], ['MemoryAccessError', 2], False,
                            'hook']
    assert out['raw_attach'] == 'RealizeError'
    assert out['raw_flags'] == {'bound': True, 'regions': True,
                                'ready': False, 'released': False}
    assert out['raw_again'][0] == 'QEMUError'
    assert 'initialized already' in out['raw_again'][1]
    assert out['raw_log'] == [[2, 'realize']]
    assert out['before_rcu'] == [False, False]
    assert out['after_rcu'] == [True, True]
    assert out['result'][:2] == ['ConstructionError', 'RealizeError']
    assert msg in out['result'][2]
    assert 'ran' not in out
    assert 'pyqemu: peripheral ' + msg in out['_stderr']


@machine
def test_failed_construction_close():
    # U229 on a failed construction (D26): a peripheral realized before
    # the failure stays in the QOM tree; the teardown of Machine.local
    # (close) calls its unrealize() and releases it; the one whose
    # realize failed gets no unrealize().
    out = run_child(r'''
import gc
log = []
refs = {}
bindings = {}


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    p1 = pb.Life(log, 1)
    refs[1] = weakref.ref(p1)
    dev = m.add_peripheral(p1, name='life1', base=pb.BASE)
    bindings[1] = dev._binding
    del p1, dev
    p2 = pb.Life(log, 2, fail=('realize',))
    refs[2] = weakref.ref(p2)
    out['add2'] = outcome(m.add_peripheral, p2, name='life2')
    del p2
    out['in_hook'] = list(log)
    # build returns normally: the poison alone fails the construction


try:
    Machine.local(target, build)
    out['result'] = 'ok'
except Exception as e:
    out['result'] = [type(e).__name__, type(e.__cause__).__name__]
    del e
gc.collect()
out['after'] = [list(log), bindings[1].released, refs[1]() is None]
print(json.dumps(out))
''')
    assert out['add2'] == 'RealizeError'
    assert out['in_hook'] == [[1, 'realize'], [2, 'realize']]
    assert out['result'] == ['ConstructionError', 'RealizeError']
    # the machine still reaches machine-ready after a failed hook (the
    # hook's error is taken afterwards, D28), so its reset reaches the
    # realized peripheral (not 2, whose realize failed); then one
    # unrealize() for it at close, none for 2
    assert out['after'] == [[[1, 'realize'], [2, 'realize'],
                             [1, 'reset', 'COLD'], [1, 'unrealize']],
                            True, True]


@machine
def test_discard_cleanup_error():
    # U237: a failed cleanup after an add_peripheral() error is written
    # to stderr and noted on that error, which is raised unchanged; the
    # device's finalize still releases the peripheral.
    out = run_child(r'''
import gc


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    before = peripherals(m)
    real_attach = Machine.attach
    real_unbind = ext._peripheral_unbind

    def failing_attach(self, dev, bus=None, name=None):
        raise ValueError('injected attach failure')

    def failing_unbind(handle):
        raise RuntimeError('injected unbind failure')

    Machine.attach = failing_attach
    ext._peripheral_unbind = failing_unbind
    p = pb.Value(1)
    ref = weakref.ref(p)
    try:
        m.add_peripheral(p, name='p1')
        out['error'] = 'ok'
    except ValueError as e:
        out['error'] = [str(e), list(getattr(e, '__notes__', []))]
    finally:
        Machine.attach = real_attach
        ext._peripheral_unbind = real_unbind
    del p
    gc.collect()
    out['clean'] = [peripherals(m) == before, ref() is None]
    out['reuse'] = m.add_peripheral(pb.Value(2), name='p1').path


m = Machine.local(target, build)
out['phase'] = m.phase
m.close()
print(json.dumps(out))
''')
    note = ('pyqemu: add_peripheral() cleanup after ValueError failed: '
            'unbind: RuntimeError: injected unbind failure')
    assert out['error'] == ['injected attach failure', [note]]
    assert note in out['_stderr']
    assert out['clean'] == [True, True]
    assert out['reuse'] == '/machine/p1'
    assert out['phase'] == 'ready'


CALLBACK_GUARD = r'''
MSG = 'a Python peripheral callback'


def err(fn, *args):
    try:
        fn(*args)
    except BaseException as e:
        return [type(e).__name__, MSG in str(e)]
    return 'ok'
'''


@machine
def test_reentrant_access_and_callback_guard():
    # U239/U29: inside a Python read, a second access to the same device
    # (straight to its region, or through the flat view) is refused by
    # QEMU's per-device re-entrancy guard with MEMTX_ACCESS_ERROR and
    # never reaches Python; another device's callback does run, nested.
    # Every pyqemu.board call that would reach QEMU raises RuntimeError
    # before it does, in read, reset and unrealize; pure Python stays
    # usable; the mark is cleared on every return, a raise included.
    out = run_child(CALLBACK_GUARD + r'''
seen = {}
holder = {}


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    other = pb.Probe()
    odev = m.add_peripheral(other, name='other', base=pb.BASE + 0x1000)

    def on_read(p, offset):
        if offset == 0xc:
            raise ValueError('a model bug')
        if offset != 0:
            return None
        dev = holder['dev']
        h = dev.handle
        seen['marked'] = ext._in_peripheral_callback()
        seen['same'] = [list(ext._peripheral_dispatch(h, 0, 4, 4, False)),
                        list(ext._peripheral_dispatch(h, 0, 8, 4, True, 7)),
                        ext.address_space_read(pb.BASE + 4, 4)[0]]
        seen['other'] = list(ext._peripheral_dispatch(odev.handle, 0, 4, 4,
                                                      False))
        seen['wrappers'] = [err(lambda: m.memory.read(pb.BASE + 4, 4)),
                            err(lambda: m.memory),
                            err(lambda: m.sysbus),
                            err(lambda: dev.path),
                            err(lambda: dev.mmio[0].mapped),
                            err(dev.reset),
                            err(Device, 'pl011'),
                            err(Region, m, '/machine/other'),
                            err(m.add_ram, 'r', 0x5000_0000, 0x1000),
                            err(lambda: other_dev_type(odev))]
        seen['nobql'] = err(ext._peripheral_dispatch_without_bql, h, 0, 0,
                            4, False)
        seen['pure'] = [m.phase, dev.closed, dev.peripheral is p,
                        MMIORegion('x', 4).size, ResetType(0).name]
        return 0x1234

    def other_dev_type(d):
        return d.type

    p = pb.Probe({'read': on_read,
                  'reset': lambda p: m.memory.read(pb.BASE, 4),
                  'unrealize': lambda p: holder['dev'].path})
    dev = m.add_peripheral(p, name='probe', base=pb.BASE)
    holder['dev'] = dev
    del p.calls[:], other.calls[:]
    out['outside'] = ext._in_peripheral_callback()
    out['read'] = read(m, pb.BASE, 4)
    out['seen'] = seen
    out['calls'] = [list(p.calls), list(other.calls)]
    # the mark is gone: the wrappers work again, also after a raise
    out['after'] = [ext._in_peripheral_callback(), read(m, pb.BASE + 4, 4)]
    out['raised'] = read(m, pb.BASE + 0xc, 4)
    out['after_raise'] = [ext._in_peripheral_callback(),
                          read(m, pb.BASE + 8, 4)]
    # reset and unrealize: the refused call is logged and dropped, the
    # reset and the teardown go on
    binding = dev._binding
    del p.calls[:]
    dev.reset()
    dev.destroy()
    out['lifecycle'] = [list(p.calls), binding.errors, binding.released,
                        read(m, pb.BASE, 4), ext._in_peripheral_callback()]


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    refused = ['RuntimeError', True]
    assert out['outside'] is False
    assert out['read'] == '34120000'
    seen = out['seen']
    assert seen['marked'] is True
    # MEMTX_ACCESS_ERROR, nothing read; the write is not stored either
    assert seen['same'] == [[4, 0], [4, 7], 4]
    assert seen['other'] == [0, 0x600d0004]
    assert seen['wrappers'] == [refused] * 10
    # the private test helper refuses a callback's call itself
    assert seen['nobql'] == refused
    assert seen['pure'] == ['hook', False, True, 4, 'COLD']
    # Python saw the outer read only; the other device its nested read
    assert out['calls'] == [[['read', 0]], [['read', 4]]]
    assert out['after'] == [False, '04000d60']
    assert out['raised'] == ['MemoryAccessError', 1]
    assert out['after_raise'] == [False, '08000d60']
    assert out['lifecycle'] == [[['reset'], ['unrealize']], 3, True,
                                ['MemoryAccessError', 2], False]
    assert 'Blocked re-entrant IO on MemoryRegion: probe' in out['_stderr']
    assert ('pyqemu: peripheral Probe.reset() raised RuntimeError: a '
            'Python peripheral callback') in out['_stderr']
    assert ('pyqemu: peripheral Probe.unrealize() raised RuntimeError: a '
            'Python peripheral callback') in out['_stderr']


@machine
def test_off_bql_access_and_realize_guard():
    # U239: an access made without the BQL is refused by the shim with
    # MEMTX_ACCESS_ERROR and never reaches Python; the BQL is back
    # afterwards.  U29: a realize() that calls a wrapper fails the
    # device's realize with a QEMU error naming the RuntimeError
    # (RealizeError, then ConstructionError, D26), not a crash.
    out = run_child(CALLBACK_GUARD + r'''
def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    p = pb.Probe()
    dev = m.add_peripheral(p, name='probe', base=pb.BASE)
    del p.calls[:]
    out['nobql'] = [
        list(ext._peripheral_dispatch_without_bql(dev.handle, 0, 0, 4,
                                                  False)),
        list(ext._peripheral_dispatch_without_bql(dev.handle, 0, 4, 4, True,
                                                  0x55))]
    out['nobql_calls'] = list(p.calls)
    out['nobql_bad'] = outcome(ext._peripheral_dispatch_without_bql,
                               dev.handle, 1, 0, 4, False)
    # the BQL is held again (the helper asserts it)
    out['locked'] = list(ext._peripheral_dispatch(dev.handle, 0, 0, 4,
                                                  False))
    out['calls'] = list(p.calls)
    bad = pb.Probe({'realize': lambda p: m.memory.read(pb.BASE, 4)})
    try:
        m.add_peripheral(bad, name='bad')
        out['realize'] = 'ok'
    except Exception as e:
        out['realize'] = [type(e).__name__, str(e)]
    out['after'] = [ext._in_peripheral_callback(), read(m, pb.BASE, 4)]


try:
    Machine.local(target, build)
    out['result'] = 'ok'
except Exception as e:
    out['result'] = [type(e).__name__, type(e.__cause__).__name__]
print(json.dumps(out))
''')
    assert out['nobql'] == [[4, 0], [4, 0x55]]
    assert out['nobql_calls'] == []
    assert out['nobql_bad'] == 'QEMUError'
    assert out['locked'] == [0, 0x600d0000]
    assert out['calls'] == [['read', 0]]
    assert out['realize'][0] == 'RealizeError'
    assert ('Probe.realize() raised RuntimeError: a Python peripheral '
            'callback') in out['realize'][1]
    assert out['after'] == [False, '00000d60']
    assert out['result'] == ['ConstructionError', 'RealizeError']


@machine
def test_vm_stop_with_vcpu_in_callback():
    # U224: the guest reads the peripheral in a tight loop, so its vCPU
    # holds the BQL and takes the GIL all the time; a shutdown request
    # (QEMU's SIGTERM handler) ends the main loop with the vCPU running,
    # and vm_stop() must pause it: with the GIL held there it waits for
    # the vCPU while the vCPU waits for the GIL.  Inside the vCPU's read
    # the wrappers are refused too; another thread is never marked.
    out = run_child(CALLBACK_GUARD + r'''
import os
import signal
import threading
import time
probe = {}


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, pb.SPIN_PROGRAM)
    m.add_peripheral(count, name='count0', base=pb.BASE)


count = pb.Count(probe=lambda c: probe.update(
    marked=m._ext_module._in_peripheral_callback(),
    memory=err(lambda: m.memory.read(0, 4))))
m = Machine.local(target, build)
ext = m._ext
marks = []


def stop():
    # the mark is sampled before the count is looked at, so there is
    # one sample even if the guest got there before this thread ran
    deadline = time.monotonic() + 30
    while True:
        marks.append(ext._in_peripheral_callback())
        if count.reads >= 1000 or time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    os.kill(os.getpid(), signal.SIGTERM)


threading.Thread(target=stop, daemon=True).start()
out['status'] = m.run()
out['reads'] = count.reads >= 1000
out['vcpu'] = (len(count.threads) == 1 and
               threading.get_ident() not in count.threads)
out['probe'] = probe
out['marks'] = [bool(marks), any(marks)]
out['phase'] = [m.phase, ext.runstate_is_running()]
m.close()
print(json.dumps(out))
''', timeout=90)
    assert out['status'] == 0
    assert out['reads'] is True
    assert out['vcpu'] is True
    assert out['probe'] == {'marked': True, 'memory': ['RuntimeError', True]}
    assert out['marks'] == [True, False]
    assert out['phase'] == ['ready', False]
    assert 'terminating on signal 15' in out['_stderr']


@machine
def test_refused_calls_change_nothing():
    # U29: inside a callback, run(), close() (also through the context
    # manager), _teardown() and the wrappers' close() raise RuntimeError
    # before they change anything: afterwards the machine is still
    # ready, not marked as run and still the live one, every wrapper
    # keeps its handle and its reference; the machine then runs and
    # closes normally.
    out = run_child(CALLBACK_GUARD + r'''
import pyqemu.board as board
armed = []
tried = {}


def build(m):
    m.add_cpu(pb.CPU_TYPE, **{'psci-conduit': pb.PSCI_CONDUIT_HVC})
    holder['ram'] = m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, pb.VCPU_PROGRAM)
    holder['dev'] = m.add_peripheral(probe, name='probe', base=pb.BASE)


def on_read(p, offset):
    if not armed:
        return 0xcafe
    bus, ram, dev = holder['bus'], holder['ram'], holder['dev']
    tried['calls'] = [err(m.run), err(m.close),
                      err(m.__exit__, None, None, None), err(m._teardown),
                      err(bus.close), err(ram.close), err(dev.close),
                      err(bus.__exit__, None, None, None), err(m.reset)]
    return 0


holder = {}
probe = pb.Probe({'read': on_read})
m = Machine.local(target, build)
ext = m._ext
holder['bus'] = m.sysbus
bus, ram, dev = holder['bus'], holder['ram'], holder['dev']
refs = [ext._refcount(bus.handle), ext._refcount(dev.handle)]
wrappers = len([w for w in m._wrappers if w() is not None])
armed.append(True)
out['read'] = read(m, pb.BASE, 4)
del armed[:]
out['tried'] = tried
out['state'] = [m.phase, m._ran, board._live() is m, m.handle.released,
                len([w for w in m._wrappers if w() is not None]) == wrappers,
                [bus.closed, ram.closed, dev.closed],
                [ext._refcount(bus.handle), ext._refcount(dev.handle)] ==
                refs,
                dev.peripheral is probe, dev._binding.released,
                ram.path, bus.name]
del probe.calls[:]
out['status'] = m.run()
out['guest'] = list(probe.calls)
m.close()
out['closed'] = [m.phase, bus.closed, dev.closed, ram.closed]
print(json.dumps(out))
''', timeout=90)
    refused = ['RuntimeError', True]
    assert out['read'] == '00000000'
    assert out['tried'] == {'calls': [refused] * 9}
    assert out['state'] == ['ready', False, True, False, True,
                            [False, False, False], True, True, False,
                            '/machine/sram[0]', 'main-system-bus']
    # the guest's load and store reach the peripheral
    assert out['status'] == 0
    assert out['guest'] == [['read', 0], ['write', 4, 0xcafe]]
    assert out['closed'] == ['closed', True, True, True]


@machine
def test_rcu_finalize_with_gil_held():
    # U240: a binding still held at finalize is released on the RCU
    # thread, which holds the BQL.  Here the thread that built the
    # machine keeps the GIL while it drops the BQL and waits for that
    # thread (_drain_call_rcu(_hold_gil=True)), as it does in QEMU calls
    # that drop the BQL (qemu_init_vcpu()): the release must not wait
    # for the GIL there, it is a pending call run afterwards.
    out = run_child(r'''
import gc
log = []


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    ext = m._ext
    p = pb.Life(log, 1, fail=('realize',))
    ref = weakref.ref(p)
    raw = Device('pyqemu-peripheral')
    binding = ext._peripheral_bind(raw.handle, p, pb.life_specs(),
                                   PeripheralAccessError, Attrs,
                                   reset_type=ResetType)
    del p
    out['attach'] = outcome(m.attach, raw)
    # the last reference is the bus's, dropped through call_rcu()
    raw.close()
    gc.collect()
    out['before'] = [binding.released, ref() is None]
    ext._drain_call_rcu(True)
    gc.collect()
    out['after'] = [binding.released, ref() is None, list(log)]


try:
    Machine.local(target, build)
    out['result'] = 'ok'
except Exception as e:
    out['result'] = [type(e).__name__, type(e.__cause__).__name__]
print(json.dumps(out))
''', timeout=90)
    assert out['attach'] == 'RealizeError'
    assert out['before'] == [False, False]
    assert out['after'] == [True, True, [[1, 'realize']]]
    assert out['result'] == ['ConstructionError', 'RealizeError']


@machine
def test_example_peripheral():
    # U30: exercise the example Counter in a fresh child: registers,
    # reset, destroy and close teardown, a second instance reusing the
    # name and address, and error injection/clamping of the same machine.
    out = run_child(r'''
import peripheral_example as pe

held = {}


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    main = pe.Counter(start=0x10, step=2)
    held['main'] = main
    m.add_peripheral(main, name='counter0', base=pb.BASE)
    temp = pe.Counter(start=0x20)
    tdev = m.add_peripheral(temp, name='temp0', base=pb.BASE + 0x1000)
    out['temp_before'] = [read(m, pb.BASE + 0x1000, 4), list(temp.events)]
    tdev.destroy()
    out['temp_after'] = [tdev.closed, list(temp.events),
                         read(m, pb.BASE + 0x1000, 4)]
    repl = pe.Counter(start=0x30, step=4)
    held['repl'] = repl
    rdev = m.add_peripheral(repl, name='temp0', base=pb.BASE + 0x1000)
    out['repl_path'] = [rdev.path, read(m, pb.BASE + 0x1000, 4)]
    m.add_peripheral(pb.Raising(), name='err', base=pb.BASE + 0x2000)


m = Machine.local(target, build)
main, repl = held['main'], held['repl']
out['ready'] = [m.phase, list(main.events), list(repl.events),
                read(m, pb.BASE, 4), read(m, pb.BASE + 4, 4)]
out['write'] = [write(m, pb.BASE, b'\x2a\0\0\0'),
                write(m, pb.BASE + 4, b'\x05\0\0\0')]
out['written'] = [read(m, pb.BASE, 4), read(m, pb.BASE + 4, 4)]
out['tick'] = write(m, pb.BASE + 8, b'\0\0\0\0')
out['after_tick'] = read(m, pb.BASE, 4)
out['mask'] = [write(m, pb.BASE, b'\xff\xff\xff\xff'),
               read(m, pb.BASE, 4)]
out['decode'] = [read(m, pb.BASE + 0xc, 4),
                 write(m, pb.BASE + 0xc, b'\0\0\0\0')]
out['errors'] = [read(m, pb.BASE + 0x2000 + 8 * n, 4)
                 for n in (0, 1, 2, 4, 5, 6)]
out['errors_w'] = [write(m, pb.BASE + 0x2000 + 8 * n, b'\0\0\0\0')
                   for n in (1, 2)]
out['repl_write'] = [write(m, pb.BASE + 0x1000, b'\x99\0\0\0'),
                     read(m, pb.BASE + 0x1000, 4)]
out['independent'] = read(m, pb.BASE, 4)
m.reset()
out['reset'] = [read(m, pb.BASE, 4), read(m, pb.BASE + 4, 4),
                read(m, pb.BASE + 0x1000, 4)]
out['after_reset'] = [list(main.events), list(repl.events)]
out['before_close'] = m.phase
m.close()
out['after_close'] = [m.phase, list(main.events), list(repl.events)]
print(json.dumps(out))
''')
    assert out['temp_before'] == ['20000000', ['realize']]
    assert out['temp_after'] == [True, ['realize', 'unrealize'],
                                 ['MemoryAccessError', 2]]
    assert out['repl_path'] == ['/machine/temp0', '30000000']
    assert out['ready'] == ['ready', ['realize', 'reset COLD'],
                            ['realize', 'reset COLD'], '10000000',
                            '02000000']
    assert out['write'] == ['ok', 'ok']
    assert out['written'] == ['2a000000', '05000000']
    assert out['tick'] == 'ok'
    assert out['after_tick'] == '2f000000'
    assert out['mask'] == ['ok', 'ffffffff']
    assert out['decode'] == [['MemoryAccessError', 2],
                             ['MemoryAccessError', 2]]
    err = ['MemoryAccessError', 1]
    assert out['errors'] == ['5a5a5a5a', err,
                             ['MemoryAccessError', 2], err,
                             ['MemoryAccessError', 6], err]
    assert out['errors_w'] == [err, ['MemoryAccessError', 2]]
    assert out['repl_write'] == ['ok', '99000000']
    assert out['independent'] == 'ffffffff'
    assert out['reset'] == ['10000000', '02000000', '30000000']
    assert out['after_reset'] == [
        ['realize', 'reset COLD', 'reset COLD'],
        ['realize', 'reset COLD', 'reset COLD']]
    assert out['before_close'] == 'ready'
    assert out['after_close'] == [
        'closed',
        ['realize', 'reset COLD', 'reset COLD', 'unrealize'],
        ['realize', 'reset COLD', 'reset COLD', 'unrealize']]


@machine
def test_example_script():
    # U30: the example script itself runs in a fresh child and prints the
    # register, reset, destroy/teardown and second-instance state.
    out = run_example_script()
    assert out['machine'] == ['/machine', 'ready']
    assert out['closed_phase'] == 'closed'
    assert out['device'] == ['/machine/counter0', 'pyqemu-peripheral', 1]
    assert out['temp_read'] == 0x20
    assert out['temp_destroyed'] == [True, ['realize', 'unrealize']]
    assert out['replacement_path'] == '/machine/temp0'
    assert out['initial'] == {'count': 7, 'step': 3}
    assert out['after_write'] == {'count': 42, 'step': 5}
    assert out['tick_write'] == 'ok'
    assert out['after_tick'] == 47
    assert out['after_mask'] == 0xffffffff
    assert out['decode_error'] == ['MemoryAccessError', 2]
    assert out['replacement_written'] == 0x99
    assert out['counter_independent'] == 0xffffffff
    assert out['after_reset'] == {'count': 7, 'step': 3,
                                  'replacement_count': 0x30}
    assert out['events_before_close'] == {
        'counter': ['realize', 'reset COLD', 'reset COLD'],
        'temp': ['realize', 'unrealize'],
        'replacement': ['realize', 'reset COLD', 'reset COLD']}
    assert out['events_after_close'] == {
        'counter': ['realize', 'reset COLD', 'reset COLD', 'unrealize'],
        'temp': ['realize', 'unrealize'],
        'replacement': ['realize', 'reset COLD', 'reset COLD',
                        'unrealize']}


# --- IRQ outputs and the link port hand-off (U217, D44) --------------------

@machine
def test_irq_output_commit():
    # D44 (amending U230 option B): IRQ_OUTPUTS are sysbus IRQs of the
    # device; a callback sets pure-Python levels that the trampoline
    # commits under the BQL when it returns.  Before realize nothing is
    # committed; a write callback on the main thread commits; the reset
    # hold lowers the line (commit after reset); the guest's own write
    # raises the CPU's IRQ on the vCPU thread, its ISR acks over MMIO.
    # Inside the callback the wrappers stay refused, the handle works.
    out = run_child(CALLBACK_GUARD + r'''
import link_build as lb
probe = {}


def on_write(p, offset, value):
    if offset == 0 and not probe:
        probe['memory'] = err(lambda: m.memory.read(0, 4))
        probe['handle'] = p.handle.irq(0)


ir = lb.IrqRegs(probe=on_write)
probe_dev = []


def build(m):
    cpu = m.add_cpu(lb.CPU_TYPE, **{'psci-conduit': lb.PSCI_CONDUIT_HVC})
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, lb.IRQ_SELF)
    out['handle_before'] = ir.handle is None
    d = m.add_peripheral(ir, name='irq0', base=lb.BASE)
    probe_dev.append(d)
    out['irq_out'] = len(d.irq_out)
    out['level_built'] = m._ext._peripheral_irq_level(d.handle, 0)
    d.irq_out[0].connect(cpu._gpio_in(0))
    # set outside a callback: committed after the next one
    ir.handle.set_irq(1, True)
    out['level1_set'] = m._ext._peripheral_irq_level(d.handle, 1)
    out['bad_index'] = m._ext._peripheral_irq_level(d.handle, 2)


m = Machine.local(target, build)
dev = probe_dev[0]
ext = m._ext
# the machine-ready reset (hold phase) committed both lines low
out['after_ready'] = [ext._peripheral_irq_level(dev.handle, 0),
                      ext._peripheral_irq_level(dev.handle, 1)]
out['raise'] = write(m, lb.BASE + 4, bytes([1, 0, 0, 0]))
out['level1_raised'] = ext._peripheral_irq_level(dev.handle, 1)
m.reset()
out['after_reset'] = ext._peripheral_irq_level(dev.handle, 1)
out['hand_off_bql'] = err(ext._peripheral_link_call, dev.handle,
                          dev._binding, print, ())
out['status'] = m.run()
out['isr'] = m.memory.read(lb.RESULT, 4).hex()
out['acks'] = ir.acks
out['level0'] = ext._peripheral_irq_level(dev.handle, 0)
out['probe'] = probe
out['resets'] = ir.resets
out['errors'] = dev._binding.errors
m.close()
print(json.dumps(out))
''', timeout=120)
    assert out['handle_before'] is True
    assert out['irq_out'] == 2
    assert out['level_built'] is False
    assert out['level1_set'] is False and out['bad_index'] is None
    assert out['after_ready'] == [False, False]
    assert out['raise'] == 'ok' and out['level1_raised'] is True
    assert out['after_reset'] is False
    assert out['hand_off_bql'][0] == 'RuntimeError'
    assert out['status'] == 0
    assert out['isr'] == '01000000' and out['acks'] == 1
    assert out['level0'] is False
    assert out['probe'] == {'memory': ['RuntimeError', True],
                            'handle': False}
    assert out['resets'] == ['COLD', 'COLD']
    assert out['errors'] == 0


@machine
def test_irq_output_and_link_port_checks():
    # every check before QEMU: IRQ_OUTPUTS and LINK_PORTS, link ports
    # without a name; destroy of a peripheral with IRQ outputs and a
    # second binding of the same instance on the same name, which gets
    # a new handle
    out = run_child(r'''
class Many(pb.Regs):
    IRQ_OUTPUTS = MAX_IRQ_OUTPUTS + 1


class Floaty(pb.Regs):
    IRQ_OUTPUTS = 1.5


class BadRegion(pb.Regs):
    LINK_PORTS = (LinkPort('r', 'mmio', 'in', region='nope'),)


class Ported(pb.Regs):
    IRQ_OUTPUTS = 3
    LINK_PORTS = (LinkPort('r', 'mmio', 'in', region='regs'),
                  LinkPort('l', 'gpio', 'out', 2))


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    before = peripherals(m)
    out['many'] = outcome(m.add_peripheral, Many(), name='x')
    out['floaty'] = outcome(m.add_peripheral, Floaty(), name='x')
    out['region'] = outcome(m.add_peripheral, BadRegion(), name='x')
    out['noname'] = outcome(m.add_peripheral, Ported())
    out['unchanged'] = peripherals(m) == before
    p = Ported()
    d = m.add_peripheral(p, name='ported', base=pb.BASE)
    first = p.handle
    out['ported'] = [len(d.irq_out), [x.name for x in first.link_ports],
                     first.linked, first.name]
    d.destroy()
    d2 = m.add_peripheral(p, name='ported', base=pb.BASE)
    out['linked'] = [e[0] for e in m._linked]
    out['rebound'] = [p.handle is not first, len(d2.irq_out),
                      m._ext._peripheral_irq_level(d2.handle, 2)]


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out['many'] == 'ValueError'
    assert out['floaty'] == 'TypeError'
    assert out['region'] == 'ValueError'
    assert out['noname'] == 'ValueError'
    assert out['unchanged'] is True
    assert out['ported'] == [3, ['r', 'l'], False, 'ported']
    assert out['linked'] == ['ported']
    assert out['rebound'] == [True, 3, False]


@machine
def test_link_hand_off():
    # D44: the hand-off of the link port service, called from a thread
    # that holds neither lock while the machine runs: an mmio dispatch
    # into the live region (and a failing one), a link callback whose
    # IRQ level is committed under the BQL (the guest's ISR runs and
    # acks), a raising callback, and a retired device (destroyed in the
    # hook, an extra reference held): "closed", without Python.  With
    # the BQL held (the machine's thread) both are refused, and
    # _without_bql() lets this thread join a thread that waits for the
    # BQL in a hand-off.
    out = run_child(r'''
import os
import signal
import threading
import time
import link_build as lb
ir = lb.IrqRegs()
gone = lb.IrqRegs()
state = {}


def build(m):
    cpu = m.add_cpu(lb.CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, lb.TARGET)
    d = m.add_peripheral(ir, name='irq0', base=lb.BASE)
    state['dev'] = d
    d.irq_out[0].connect(cpu._gpio_in(0))
    g = m.add_peripheral(gone, name='gone', base=lb.BASE + 0x1000)
    state['extra'] = m._ext.object_ref(g.handle)
    state['gone_binding'] = g._binding
    g.destroy()


m = Machine.local(target, build)
ext = m._ext
dev = state['dev']
binding = dev._binding
out['bql_refused'] = outcome(ext._peripheral_link_dispatch, dev.handle, 0,
                             0x10, 4, False)


def boom(*_args):
    raise ValueError('injected')


def work():
    try:
        out['read'] = list(ext._peripheral_link_dispatch(dev.handle, 0, 0xc,
                                                         4, False))
        out['bad'] = list(ext._peripheral_link_dispatch(dev.handle, 0, 0x14,
                                                        4, False))
        out['call'] = ext._peripheral_link_call(
            dev.handle, binding, ir.handle.set_irq, (0, True))
        deadline = time.monotonic() + 60
        while ir.acks < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        out['raised'] = ext._peripheral_link_call(dev.handle, binding,
                                                  boom, ())
        # U301 (D46): the event hand-off appends the application time
        # it read under the BQL and returns it
        seen = []
        out['event'] = list(ext._peripheral_link_event(
            dev.handle, binding, lambda *a: seen.append(list(a)),
            ('p', 0)))
        out['event_args'] = seen
        # a link_event that raises: recorded like the others; the
        # extension still reports the time it passed
        out['event_raised'] = list(ext._peripheral_link_event(
            dev.handle, binding, boom, ()))
        out['gone'] = [
            list(ext._peripheral_link_dispatch(state['extra'], 0, 0xc, 4,
                                               False)),
            ext._peripheral_link_call(state['extra'], state['gone_binding'],
                                      boom, ()),
            list(ext._peripheral_link_event(state['extra'],
                                            state['gone_binding'], boom,
                                            ()))]
        out['without'] = outcome(ext._without_bql, lambda: None)
    except BaseException as e:
        out['thread_error'] = repr(e)
    finally:
        os.kill(os.getpid(), signal.SIGTERM)


# started with the BQL held: its first hand-off waits for the main loop
t = threading.Thread(target=work)
t.start()
out['status'] = m.run()
t.join(30)
out['joined'] = not t.is_alive()
out['isr'] = m.memory.read(lb.RESULT, 4).hex()
out['acks'] = ir.acks
out['level'] = ext._peripheral_irq_level(dev.handle, 0)
out['errors'] = [binding.errors, binding.last_error]


def waiter():
    out['late'] = ext._peripheral_link_dispatch(dev.handle, 0, 0xc, 4,
                                                False)[:2]


t2 = threading.Thread(target=waiter)
t2.start()
time.sleep(0.2)
out['waiting'] = t2.is_alive()
ext._without_bql(lambda: t2.join(30))
out['late_joined'] = not t2.is_alive()
ext.object_unref(state['extra'])
m.close()
print(json.dumps(out))
''', timeout=120)
    assert 'thread_error' not in out, out['thread_error']
    assert out['bql_refused'] == 'RuntimeError'
    assert out['read'] == ['ok', 0, 0]                  # ACKS before
    assert out['bad'][:2] == ['ok', pp.MEMTX_DECODE_ERROR]
    assert out['call'] == 'ok'
    assert out['raised'] == 'raised'
    assert out['event'][0] == 'ok' and out['event'][1] > 0, out['event']
    assert out['event_args'] == [['p', 0, out['event'][1]]]
    assert out['event_raised'][0] == 'raised'
    assert out['event_raised'][1] >= out['event'][1]
    assert out['gone'] == [['closed', 0, 0], 'closed', ['closed', None]]
    assert out['without'] == 'RuntimeError'
    assert out['status'] == 0 and out['joined'] is True
    assert out['isr'] == '01000000' and out['acks'] == 1
    assert out['level'] is False
    # boom() raised twice: through _peripheral_link_call and (U301)
    # _peripheral_link_event
    assert out['errors'][0] == 2 and 'injected' in out['errors'][1], \
        out['errors']
    assert out['waiting'] is True and out['late_joined'] is True
    assert out['late'] == ['ok', 0]
    assert 'link callback() raised ValueError: injected' in out['_stderr']


# --- GPIO inputs: a C device's output into Python (U300, D44) -------------

def test_gpio_input_declarations():
    # GPIO_INPUTS is checked in Python before QEMU; the handle's input
    # levels are pure Python, set by the extension only
    class P(pp.Peripheral):
        def reset(self, kind):
            pass

    p = P()
    assert pp._gpio_inputs(p) == 0  # pylint: disable=protected-access
    for value, exc in ((pp.MAX_GPIO_INPUTS + 1, ValueError),
                       (-1, ValueError), (1.5, TypeError),
                       (True, TypeError)):
        p.GPIO_INPUTS = value
        assert raises(exc, pp._gpio_inputs, p), value  # pylint: disable=W0212
    p.GPIO_INPUTS = pp.MAX_GPIO_INPUTS
    assert pp._gpio_inputs(p) == 64  # pylint: disable=protected-access
    h = pp.PeripheralHandle('t', 0, (), gpio_inputs=2)
    assert (h.gpio_inputs, h.input_level(1)) == (2, False)
    assert raises(ValueError, h.input_level, 2)
    assert raises(TypeError, h.input_level, True)
    assert pp.PeripheralHandle('t', 0, ()).gpio_inputs == 0
    # the default callback does nothing
    assert P().gpio_input(0, True) is None


@machine
def test_gpio_input_from_c_device():
    # U300's verify, on one local machine: a C device's GPIO output (a
    # PL061's) drives a Python peripheral's GPIO input; each edge enters
    # Python as a callback (gpio_input, BQL and GIL, the thread marked,
    # wrappers refused) on the thread that drove it: the main thread
    # (a write to the PL061 from here) and the vCPU (the guest's
    # writes).  The handle's input levels and the shim's follow; a link
    # level event the callback queues is stamped by the trampoline's
    # commit (U217's mechanism), not by the service clock.  Limit: the
    # test cannot single out the edge's instant: outside run() the
    # virtual clock is stopped (the stamp equals it, and the service
    # clock's -1 is not used), and in run() the stamps are only shown
    # to lie in [start, end], non-decreasing.  That the commit runs
    # inside the driver's qemu_set_irq() is by construction.
    # Re-entry: the Tap mirrors input 0 on its own IRQ output, wired
    # back to its input 2 (re-entered from its own commit), and a Python
    # IrqRegs' output drives input 3 (a callback reached from another
    # peripheral's commit).  A raising
    # gpio_input is recorded and the machine goes on.  Teardown: a
    # peripheral whose input a C output still drives is not destroyed;
    # once disconnected it is, and the C output reaches nothing; at
    # close the retired Tap's unrealize() toggles its looped output and
    # the edge never reaches gpio_input.
    out = run_child(CALLBACK_GUARD + r'''
import threading
import link_build as lb
holder = {}
seen = []
guard = {}


def probe(p, line, level):
    m = holder['m']
    seen.append([line, level,
                 threading.current_thread() is threading.main_thread(),
                 bool(holder['ext']._in_peripheral_callback()),
                 p.handle.input_level(line)])
    if 'memory' not in guard:
        guard['memory'] = err(lambda: m.memory.read(0, 4))
    if line == 3 and not level:
        raise ValueError('injected')


class Svc:
    """The link service as the handle sees it: what it posts is kept."""

    def __init__(self, ext):
        self.ext = ext
        self.items = []

    def in_callback(self):
        return bool(self.ext._in_peripheral_callback())

    def post(self, handle, item):
        self.items.append(list(item))
        return True

    def clock(self):
        return -1


class TooMany(lb.Tap):
    GPIO_INPUTS = MAX_GPIO_INPUTS + 1


tap = lb.Tap(probe=probe, mirror=True, loop_on_unrealize=True)
lonely = lb.Tap()
src = lb.IrqRegs()
devs = {}


def build(m):
    holder['m'] = m
    holder['ext'] = m._ext      # m._ext itself is refused in a callback
    m.add_cpu(lb.CPU_TYPE, **{'psci-conduit': lb.PSCI_CONDUIT_HVC})
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, lb.GPIO_TOGGLE)
    before = peripherals(m)
    out['too_many'] = outcome(m.add_peripheral, TooMany(), name='x')
    out['unchanged'] = peripherals(m) == before
    gpio = lb.pl061(m)
    s = m.add_peripheral(src, name='src', base=lb.BASE)
    t = devs['tap'] = m.add_peripheral(tap, name='tap', base=lb.TAP_BASE)
    out['built'] = [m._ext._peripheral_gpio_in_level(t.handle, n)
                    for n in range(5)]
    gpio._connect_gpio_out(0, None, t.gpio_in(0))
    gpio._connect_gpio_out(1, None, t.gpio_in(1))
    t.irq_out[0].connect(t.gpio_in(2))
    s.irq_out[0].connect(t.gpio_in(3))
    # teardown: an input a C output drives keeps its device
    t2 = m.add_peripheral(lonely, name='lonely', base=lb.TAP_BASE + 0x100)
    gpio._connect_gpio_out(2, None, t2.gpio_in(0))
    out['destroy_connected'] = outcome(t2.destroy)
    gpio._connect_gpio_out(2, None, None)
    out['destroy'] = outcome(t2.destroy)
    out['lonely_handle'] = lonely.handle is None


m = Machine.local(target, build)
ext = m._ext
dev = devs.pop('tap')
svc = Svc(ext)
tap.handle._service = svc
g = lb.PL061_BASE


def levels():
    return [ext._peripheral_gpio_in_level(dev.handle, n) for n in range(4)]


# the main thread drives the PL061: out0 rises
now = ext._virtual_clock_now()
out['dir'] = write(m, g + 0x400, bytes([7, 0, 0, 0]))
out['rise'] = write(m, g + 0x3fc, bytes([1, 0, 0, 0]))
out['main_items'] = [it[:4] + [it[4] == now] for it in svc.items]
out['main_levels'] = levels()
out['main_handle'] = [tap.handle.input_level(n) for n in range(4)]
out['main_irq'] = ext._peripheral_irq_level(dev.handle, 0)
# the same level again: no edge
n_seen = len(seen)
out['again'] = write(m, g + 0x3fc, bytes([1, 0, 0, 0]))
out['again_seen'] = len(seen) - n_seen
# the disconnected output 2 of the destroyed Tap reaches nothing
out['line2'] = [write(m, g + 0x10, bytes([4, 0, 0, 0])),
                write(m, g + 0x10, bytes([0, 0, 0, 0]))]
out['lonely_edges'] = lonely.edges
# a Python peripheral's commit drives input 3; the lowering raises
out['src_up'] = write(m, lb.BASE, bytes([1, 0, 0, 0]))
out['src_down'] = write(m, lb.BASE, bytes([0, 0, 0, 0]))
out['src_levels'] = [levels()[3], tap.handle.input_level(3)]
out['errors'] = [dev._binding.errors, dev._binding.last_error]
# out0 falls again before the guest runs
write(m, g + 0x3fc, bytes([0, 0, 0, 0]))
out['main_seen'] = list(seen)
del seen[:]
svc.items.clear()
start = ext._virtual_clock_now()
# the guest: out0 rises, out0 falls and out1 rises, out1 falls
out['status'] = m.run()
end = ext._virtual_clock_now()
out['result'] = m.memory.read(lb.RESULT, 4).hex()
out['vcpu_seen'] = list(seen)
out['vcpu_items'] = [it[:4] for it in svc.items]
stamps = [it[4] for it in svc.items]
out['stamps'] = [start <= stamps[0], stamps == sorted(stamps),
                 stamps[-1] <= end, start < end]
out['vcpu_levels'] = levels()
out['guard'] = guard
edges = len(tap.edges)
m.close()
out['close'] = [tap.unrealized, tap.after_unrealize, len(tap.edges) - edges,
                tap.handle is None, dev._binding is None or
                dev._binding.released]
print(json.dumps(out))
''', timeout=120)
    assert out['too_many'] == 'ValueError' and out['unchanged'] is True
    assert out['built'] == [False, False, False, False, None]
    assert out['destroy_connected'] == 'RuntimeError'
    assert out['destroy'] == 'ok' and out['lonely_handle'] is True
    assert out['dir'] == 'ok' and out['rise'] == 'ok'
    # one event, stamped by the commit with the (stopped) virtual clock,
    # not with the service clock (-1)
    assert out['main_items'] == [['level', 'lines', 0, True, True]]
    # input 0 high, mirrored on the IRQ output, which drove input 2
    assert out['main_levels'] == [True, False, True, False]
    assert out['main_handle'] == [True, False, True, False]
    assert out['main_irq'] is True
    assert out['again'] == 'ok' and out['again_seen'] == 0
    assert out['line2'] == ['ok', 'ok'] and out['lonely_edges'] == []
    assert out['src_up'] == 'ok' and out['src_down'] == 'ok'
    assert out['src_levels'] == [False, False]
    assert out['errors'][0] == 1
    assert 'gpio_input: ValueError: injected' in out['errors'][1]
    assert 'gpio_input() raised ValueError: injected' in out['_stderr']
    # [line, level, main thread, marked, handle level inside]: input 2
    # re-entered from the Tap's own commit, input 3 from IrqRegs'
    assert out['main_seen'] == [
        [0, True, True, True, True], [2, True, True, True, True],
        [3, True, True, True, True], [3, False, True, True, False],
        [0, False, True, True, False], [2, False, True, True, False]]
    assert out['status'] == 0 and out['result'] == '0ed00d60'
    assert out['vcpu_seen'] == [
        [0, True, False, True, True], [2, True, False, True, True],
        [0, False, False, True, False], [2, False, False, True, False],
        [1, True, False, True, True], [1, False, False, True, False]]
    assert out['vcpu_items'] == [['level', 'lines', 0, True],
                                 ['level', 'lines', 0, False],
                                 ['level', 'lines', 1, True],
                                 ['level', 'lines', 1, False]]
    assert out['stamps'] == [True, True, True, True]
    assert out['vcpu_levels'] == [False, False, False, False]
    assert out['guard'] == {'memory': ['RuntimeError', True]}
    # retired at close: the looped edge of unrealize() reached nothing
    assert out['close'] == [True, 0, 0, True, True]


@machine
def test_gpio_input_nested_commit():
    # U300 review: the IRQ commit is re-entrant.  A GPIO edge driven by
    # a peripheral's commit runs a callback that changes the very line
    # being committed: a self-wired req/ack (output 0 -> own input 0,
    # gpio_input lowers output 0) and a cross-peripheral loop (A.out ->
    # B.in, B.out -> A.in; B follows A, A lowers its request on B's
    # ack).  The nested commit must not be lost: the Python level, the
    # shim's committed level and the input levels agree (all low), and
    # a second request is delivered as a new edge.
    out = run_child(r'''
class Loop(Peripheral):
    REGIONS = (MMIORegion('r', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    IRQ_OUTPUTS = 1
    GPIO_INPUTS = 1

    def __init__(self, ack):
        self.ack = ack
        self.edges = []

    def reset(self, kind):
        self.handle.set_irq(0, False)

    def write(self, region, offset, value, size, attrs):
        self.handle.set_irq(0, value & 1)

    def gpio_input(self, line, level):
        self.edges.append(level)
        if self.ack == 'lower':
            if level:
                self.handle.set_irq(0, False)
        else:
            self.handle.set_irq(0, level)


me = Loop('lower')
a = Loop('lower')
b = Loop('follow')
devs = {}


def build(m):
    m.add_cpu(pb.CPU_TYPE)
    for name, p, base in (('self', me, pb.BASE), ('a', a, pb.BASE + 0x100),
                          ('b', b, pb.BASE + 0x200)):
        devs[name] = m.add_peripheral(p, name=name, base=base)
    s = devs['self']
    s.irq_out[0].connect(s.gpio_in(0))
    devs['a'].irq_out[0].connect(devs['b'].gpio_in(0))
    devs['b'].irq_out[0].connect(devs['a'].gpio_in(0))


m = Machine.local(target, build)
ext = m._ext


def state(name, p):
    h = devs[name].handle
    return [p.handle.irq(0), ext._peripheral_irq_level(h, 0),
            ext._peripheral_gpio_in_level(h, 0), list(p.edges)]


for rnd in ('first', 'second'):
    out[rnd] = {
        'self': [write(m, pb.BASE, bytes([1, 0, 0, 0])),
                 state('self', me)],
        'cross': [write(m, pb.BASE + 0x100, bytes([1, 0, 0, 0])),
                  state('a', a), state('b', b)]}
out['errors'] = [devs[n]._binding.errors for n in ('self', 'a', 'b')]
m.close()
print(json.dumps(out))
''')
    low1 = [False, False, False, [True, False]]
    assert out['first'] == {
        'self': ['ok', low1],
        'cross': ['ok', low1, low1]}, out['first']
    low2 = [False, False, False, [True, False, True, False]]
    assert out['second'] == {
        'self': ['ok', low2],
        'cross': ['ok', low2, low2]}, out['second']
    assert out['errors'] == [0, 0, 0]


# --- Without pytest (the meson suite) --------------------------------------

def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn)]
    failed = 0
    ran = 0
    for name, fn in tests:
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
    return 77 if reason else 0


if __name__ == '__main__':
    sys.exit(main())
