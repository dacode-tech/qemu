#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The generic SVD-backed register block (U257): pyqemu.regblock's
# construction-time descriptor from the frozen IR, and the fork's
# pyqemu-regblock device on QEMU's Register API through
# Machine.add_register_block: reset values, read/write with the
# read-only, one-to-clear, clear-on-read and write-only masks, byte
# lanes of both endiannesses, an uncovered access warned (LOG_GUEST_ERROR
# and the per-device count) rather than faulted (D3), reset through the
# device and the machine, savevm not blocked by the device (U261) and the
# device's own descriptor checks.  Every guest access result is compared
# with pyqemu.overrides.RegisterDispatcher, the Python model of the same
# rules (.agents/knowledge/patterns/machine-definition-schema.md
# section 7).  The U259 tests check the OC2 rate-limited sink of the
# uncovered-access log: per device and format string, the window (a
# real 1.1 s wait), reset, unrealize and the QEMU exit notifier.  The
# U261 test migrates the register state (OC7-A) through QMP: a source
# machine in one child process, migrate to a file, a destination in
# another started with -incoming defer, migrate-incoming; and three
# destinations of another descriptor that must refuse the stream.
#
# Machine.local() initializes QEMU in its process, once, so the machine
# scenario runs in a fresh child process that builds one machine,
# reports JSON and exits; this process never imports the extension.
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_regblock.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped
# (exit 77 if nothing else ran).

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)

# pylint: disable=wrong-import-position
import regblock_build as rb  # noqa: E402
import hashlib  # noqa: E402
from pyqemu import regblock, svd  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    Access, AddressBlock, DeviceNode, Field, Hook, RegisterBlock,
    RegisterConflictError, RegisterSchemaError, SchemaError,
    UnsupportedHookError, WriteAction,
)
from pyqemu.overrides import RegisterDispatcher  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenario uses an Arm CPU'
    return None


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    return False


def model(block, ops):
    """The RegisterDispatcher results of ops: read values, None writes."""
    d = RegisterDispatcher(rb.machine_ir(block), block.peripheral)
    out = []
    for op in ops:
        if op[0] == 'r':
            res = d.read(op[1], op[2])
            out.append([res.value, res.diagnostic is not None])
        else:
            res = d.write(op[1], op[3], op[2])
            out.append([None, res.diagnostic is not None])
    return out, d


# --- The descriptor, in this process (pure Python) -------------------------

def test_descriptor():
    desc = regblock.descriptor(rb.LE_BLOCK, size=rb.LE_SIZE)
    assert (desc.name, desc.size, desc.endian, desc.endianness) == (
        'BLK', 0x20, 'little', 2)
    by = {r.name: r for r in desc.registers}
    assert [r.name for r in desc.registers] == ['CTRL', 'STAT', 'DATA',
                                                'KEY', 'BIG']
    assert (by['CTRL'].reset, by['CTRL'].ro) == (0x12345678, 0xff000000)
    assert by['STAT'].w1c == 0xff and by['STAT'].ro == 0
    assert (by['DATA'].ro, by['DATA'].cor) == (0xffff, 0xffff)
    assert (by['KEY'].wo, by['KEY'].width) == (0xff, 8)
    assert by['BIG'].width == 64
    assert desc.c_specs()[0] == ('CTRL', 0, 32, 0x12345678, 0xff000000, 0,
                                 0, 0)
    # the default size: the end of the furthest register
    assert regblock.descriptor(rb.LE_BLOCK).size == 0x18
    assert desc.device == 'blk'
    # a DeviceNode with the block: the device id is the log prefix
    node = DeviceNode('blk', impl='svd_stub', registers=rb.LE_BLOCK)
    assert regblock.descriptor(node, size=0x20) == desc
    node2 = DeviceNode('uart7', impl='svd_stub', registers=rb.LE_BLOCK)
    assert regblock.descriptor(node2, size=0x20).device == 'uart7'


def test_descriptor_absolute_address_blocks():
    # AddressBlock.base is absolute (pyqemu.svd stores base + offset)
    regs = (rb.reg('CR', 0x0, 32, Access.RW, 0),)
    blk = RegisterBlock('USART2', 'usart2', 'little', 32, address_blocks=(
        AddressBlock(0x40004400, 0x400),), registers=regs)
    # the origin is never guessed
    assert raises(RegisterSchemaError, regblock.descriptor, blk)
    assert regblock.descriptor(blk, origin=0x40004400).size == 0x400
    assert regblock.descriptor(blk, size=0x100).size == 0x100
    # a block that starts past the origin, and one below it
    assert regblock.descriptor(blk, origin=0x40004000).size == 0x800
    assert raises(RegisterSchemaError, regblock.descriptor, blk,
                  origin=0x40004800)
    assert raises(RegisterSchemaError, regblock.descriptor, blk,
                  origin=-1)
    # an SvdPeripheral gives its base as the origin
    per = svd.SvdPeripheral('USART2', 0x40004400, blk)
    assert regblock.descriptor(per).size == 0x400 == per.extent
    # and the importer's real output (data/svd/rich.svd)
    path = os.path.join(TESTS, 'data', 'svd', 'rich.svd')
    with open(path, 'rb') as f:
        data = f.read()
    rich = svd.parse_svd(data, source_id='rich-svd',
                         catalog_sha256=hashlib.sha256(data).hexdigest(),
                         origin='rich.svd')
    uart = rich.peripheral('UART0')
    assert uart.base == 0x40001000
    assert regblock.descriptor(uart).size == uart.extent == 0x400
    # without an address block: the end of the furthest register
    assert regblock.descriptor(rb.LE_BLOCK).size == 0x18


def test_descriptor_errors():
    def block(*regs, endian='little'):
        return RegisterBlock('B', 'b', endian, 32, registers=regs)

    # a non-native action: the same rule (and error) as the dispatcher
    w1s = block(rb.reg('R', 0, 32, Access.RW, 0, fields=(
        Field('F', 0, 1, Access.RW, on_write=WriteAction.W1S),)))
    assert raises(RegisterSchemaError, regblock.descriptor, w1s)
    assert raises(RegisterSchemaError, RegisterDispatcher,
                  rb.machine_ir(w1s), 'b')
    once = block(rb.reg('R', 0, 32, Access.WRITE_ONCE, 0))
    assert raises(RegisterSchemaError, regblock.descriptor, once)
    # overlapping registers
    overlap = block(rb.reg('A', 0, 32, Access.RW, 0),
                    rb.reg('B', 2, 16, Access.RW, 0))
    assert raises(RegisterConflictError, regblock.descriptor, overlap)
    # a register outside the region, a bad size, width or endianness
    assert raises(RegisterSchemaError, regblock.descriptor, rb.LE_BLOCK,
                  size=0x10)
    assert raises(RegisterSchemaError, regblock.descriptor, rb.LE_BLOCK,
                  size=0)
    assert raises(RegisterSchemaError, regblock.descriptor,
                  block(rb.reg('R', 0, 24, Access.RW, 0)))
    assert raises(RegisterSchemaError, regblock.descriptor,
                  block(rb.reg('R', 0, 32, Access.RW, 0), endian='middle'))
    # runtime register hooks are U266
    hooked = DeviceNode('b', impl='svd_stub', registers=block(
        rb.reg('R', 0, 32, Access.RW, 0)), hooks=(Hook(
            'h', 'runtime', 'b.R', 'mod:fn', 'observe'),))
    assert raises(UnsupportedHookError, regblock.descriptor, hooked)
    # a bare RegisterBlock carries no hooks: the caller's guarantee
    assert regblock.descriptor(hooked.registers).device == 'b'
    # only an svd_stub device node
    for impl in ('qom', 'python', 'unimp', None):
        node = DeviceNode('b', impl=impl, registers=hooked.registers)
        assert raises(SchemaError, regblock.descriptor, node), impl
    assert raises(SchemaError, regblock.descriptor,
                  DeviceNode('b', impl='svd_stub'))
    assert raises(TypeError, regblock.descriptor, object())


# --- The device, in a child process ----------------------------------------

CHILD = r'''
import json, sys, time
import regblock_build as rb
from pyqemu.board import *
target = sys.argv[1]
out = {}
keep = {}


def run(m, base, ops, order='little'):
    # the bytes of a big-endian device's value are in its order in memory
    res = []
    for op in ops:
        if op[0] == 'r':
            v = int.from_bytes(m.memory.read(base + op[1], op[2]), order)
            res.append(v)
        else:
            m.memory.write(base + op[1], op[3].to_bytes(op[2], order))
            res.append(None)
    return res


def outcome(fn, *args):
    try:
        fn(*args)
    except BaseException as e:
        return [type(e).__name__, str(e)]
    return 'ok'


def build(m):
    ext = m._ext
    m.add_cpu(rb.CPU_TYPE)
    le = m.add_register_block(rb.LE_BLOCK, name='blk', base=rb.BASE,
                              size=rb.LE_SIZE)
    be = m.add_register_block(rb.BE_BLOCK, name='beblk', base=rb.BE_BASE,
                              size=rb.BE_SIZE)
    keep['le'] = le
    out['dev'] = [le.path, le.type, len(le.mmio), le.mmio[0].addr,
                  le.mmio[0].size]
    # the reset values in the storage, from realize on
    out['peek_reset'] = [ext._regblock_peek(le.handle, i)
                         for i in range(5)]
    out['le'] = run(m, rb.BASE, rb.LE_OPS)
    out['be'] = run(m, rb.BE_BASE, rb.BE_OPS, 'big')
    out['peek_key'] = ext._regblock_peek(le.handle, 3)
    out['stats'] = ext._regblock_stats(le.handle)
    out['be_stats'] = ext._regblock_stats(be.handle)
    # a device reset restores the reset values
    le.reset()
    out['after_reset'] = run(m, rb.BASE, (('r', 0x0, 4), ('r', 0x4, 4),
                                          ('r', 0x8, 2), ('r', 0x10, 8)))
    m.memory.write(rb.BASE, (0xabcdef).to_bytes(4, 'little'))
    # the device's own descriptor checks, on a device never attached
    raw = Device('pyqemu-regblock')
    out['wide_reset'] = outcome(ext._regblock_configure, raw.handle, 'X',
                                4, 2, [('R', 0, 8, 0x1ff, 0, 0, 0, 0)], 'x')
    out['overlap'] = outcome(ext._regblock_configure, raw.handle, 'X', 8,
                             2, [('A', 0, 32, 0, 0, 0, 0, 0),
                                 ('B', 3, 8, 0, 0, 0, 0, 0)], 'x')
    out['outside'] = outcome(ext._regblock_configure, raw.handle, 'X', 4,
                             2, [('A', 2, 32, 0, 0, 0, 0, 0)], 'x')
    out['native'] = outcome(ext._regblock_configure, raw.handle, 'X', 4, 0,
                            [], 'x')
    out['no_name'] = outcome(ext._regblock_configure, raw.handle, None, 4,
                             2, [], 'x')
    out['no_prefix'] = outcome(ext._regblock_configure, raw.handle, 'X', 4,
                               2, [], '')
    out['first'] = outcome(ext._regblock_configure, raw.handle, 'X', 4, 2,
                           [], 'x')
    out['twice'] = outcome(ext._regblock_configure, raw.handle, 'X', 4, 2,
                           [], 'x')
    out['not_regblock'] = outcome(ext._regblock_stats, m.cpus[0].handle)
    raw.close()
    # destroy (prb_unrealize) and re-add under the same name and base
    tmp = m.add_register_block(rb.BE_BLOCK, name='tmp', base=rb.TMP_BASE)
    out['tmp_read'] = run(m, rb.TMP_BASE, (('r', 0, 4),), 'big')
    tmp.destroy()
    out['tmp_gone'] = [outcome(m.memory.read, rb.TMP_BASE, 4)[0],
                       'tmp' in m.props]
    again = m.add_register_block(rb.BE_BLOCK, name='tmp', base=rb.TMP_BASE)
    out['tmp_again'] = [again.path,
                        run(m, rb.TMP_BASE, (('r', 0, 4),), 'big')]
    again.destroy()
    # rollback: attach succeeds, then the map fails; the device is
    # removed and the name can be reused
    real_map = MMIO.map

    def failing_map(self, *args, **kwargs):
        raise RuntimeError('injected map failure')

    MMIO.map = failing_map
    try:
        out['map_fail'] = outcome(m.add_register_block, rb.BE_BLOCK,
                                  'rolled', rb.TMP_BASE)
    finally:
        MMIO.map = real_map
    out['map_fail_left'] = ['rolled' in m.props,
                            [d.path for d in m.sysbus.devices
                             if d.type == 'pyqemu-regblock']]
    # an attach failure before realize: the configured device is closed
    real_attach = Machine.attach

    def failing_attach(self, *args, **kwargs):
        raise RuntimeError('injected attach failure')

    Machine.attach = failing_attach
    try:
        out['attach_fail'] = outcome(m.add_register_block, rb.BE_BLOCK,
                                     'rolled')
    finally:
        Machine.attach = real_attach
    ok = m.add_register_block(rb.BE_BLOCK, name='rolled', base=rb.TMP_BASE)
    out['rolled'] = [ok.path, run(m, rb.TMP_BASE, (('r', 0, 4),), 'big')]
    # U259 (OC2): the rate-limited sink, on its own devices; the markers
    # split stderr into the phases
    hot = m.add_register_block(rb.HOT_BLOCK, name='hot', base=rb.HOT_BASE,
                               size=rb.HOT_SIZE)
    isoa = m.add_register_block(rb.ISOA_BLOCK, name='isoa',
                                base=rb.ISOA_BASE, size=rb.HOT_SIZE)
    isob = m.add_register_block(rb.ISOB_BLOCK, name='isob',
                                base=rb.ISOB_BASE, size=rb.HOT_SIZE)
    mark('U259 accesses')
    run(m, rb.HOT_BASE, rb.HOT_READS)
    run(m, rb.HOT_BASE, rb.HOT_WRITES)
    out['hot_stats'] = ext._regblock_stats(hot.handle)
    mark('U259 reset')
    hot.reset()
    mark('U259 again')
    run(m, rb.HOT_BASE, rb.HOT_READS2)
    mark('U259 window')
    time.sleep(rb.WARN_WAIT)
    run(m, rb.HOT_BASE, rb.HOT_READS3)
    out['hot_stats2'] = ext._regblock_stats(hot.handle)
    mark('U259 destroy')
    hot.destroy()
    keep['iso'] = (isoa, isob)


def mark(text):
    print(text, file=sys.stderr, flush=True)


m = Machine._local(target, build, {}, ['-d', 'guest_errors'])
# the machine-ready reset ran after build: the reset values again
out['ready'] = run(m, rb.BASE, (('r', 0x0, 4), ('r', 0x8, 2)))
out['savevm'] = m._ext._savevm_blocked()
# U259, after the machine-ready reset (which would end every group):
# two devices over their own budgets, interleaved
isoa, isob = keep['iso']
mark('U259 iso')
for op in rb.ISO_READS:
    run(m, rb.ISOA_BASE, (op,))
    run(m, rb.ISOB_BASE, (op,))
out['iso_stats'] = [m._ext._regblock_stats(d.handle) for d in keep['iso']]
mark('U259 iso reset')
isoa.reset()
mark('U259 iso again')
run(m, rb.ISOA_BASE, rb.ISO_READS2)
mark('U259 iso reset2')
isoa.reset()
mark('U259 iso pair')
run(m, rb.ISOA_BASE, rb.ISO_PAIR)
mark('U259 iso pair reset')
isoa.reset()
mark('U259 iso writes')
run(m, rb.ISOA_BASE, rb.ISO_MIXED)
out['iso_stats2'] = m._ext._regblock_stats(isoa.handle)
mark('U259 iso writes reset')
isoa.reset()
# isob's group stays open: QEMU's exit notifiers (atexit, after
# qemu_cleanup() and this process's last output) end it
mark('U259 end')
m.close()
print(json.dumps(out))
'''


def run_child(timeout=180):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, _target()],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    out = json.loads(proc.stdout.splitlines()[-1])
    out['_stderr'] = proc.stderr
    return out


_CHILD = []


def child():
    """The child's result, run once for every machine test."""
    if not _CHILD:
        _CHILD.append(run_child())
    return _CHILD[0]


def test_device():
    """The stored verify of U257: map, reset value, read/write, warning."""
    le_model, le_disp = model(rb.LE_BLOCK, rb.LE_OPS)
    be_model, _ = model(rb.BE_BLOCK, rb.BE_OPS)
    out = child()
    assert out['dev'] == ['/machine/blk', 'pyqemu-regblock', 1, rb.BASE,
                          rb.LE_SIZE], out['dev']
    assert out['peek_reset'] == [0x12345678, 0xff, 0xbeef, 0x5a,
                                 0x1122334455667788]
    # the device and the Python model agree access by access
    assert out['le'] == [v for v, _ in le_model], (out['le'], le_model)
    assert out['be'] == [v for v, _ in be_model], (out['be'], be_model)
    # and explicitly
    le = out['le']
    assert le[0] == 0x12345678                  # reset value
    assert le[2] == 0x12ffffff                  # RO ID field kept
    assert le[4] == 0x12ff00ff and le[5] == 0x12  # byte lane write/read
    assert le[6] == 0xff and le[8] == 0xf0      # W1C
    assert le[9:11] == [0xbeef, 0]              # clear on read
    assert le[11] == 0 and le[13] == 0          # write-only reads 0
    assert out['peek_key'] == 0xa5 == le_disp.peek('KEY')
    assert le[14] == 0x1122334455667788
    assert le[15] == 0x11223344
    assert le[17] == 0xcafef00d55667788
    assert le[18] == 0 and le[20] == 0          # uncovered: 0, no fault
    assert [d for _, d in le_model][18:] == [True, True, True]
    assert out['be'] == [0x11223344, 0x11, 0x44, None, 0x11aa3344]
    # warned, not faulted (D3): counted and logged as a guest error
    assert out['stats'] == {'uncovered_reads': 2, 'uncovered_writes': 1}
    assert out['be_stats'] == {'uncovered_reads': 0, 'uncovered_writes': 0}
    # the log prefix is the device id, as RegisterDispatcher's 'at'
    err = out['_stderr']
    assert 'blk: read of 4 bytes at 0x18 hits no register' in err, err
    assert 'blk: write of 4 bytes at 0x18 hits no register ' \
        '(value 0x1234)' in err, err
    assert 'blk: read of 4 bytes at 0x2 hits no register' in err, err
    assert le_model[18][1] and le_disp.read(0x18, 4).diagnostic.at == \
        'blk+0x18'
    # reset
    assert out['after_reset'] == [0x12345678, 0xff, 0xbeef,
                                  0x1122334455667788]
    assert out['ready'] == [0x12345678, 0xbeef]
    # migratable (U261): no register block blocks savevm or migration
    assert out['savevm'] is None, out['savevm']
    # the device's own checks
    assert out['wide_reset'][0] == 'QEMUError' and \
        'wider than 8 bits' in out['wide_reset'][1]
    assert out['overlap'][0] == 'QEMUError' and \
        'overlaps' in out['overlap'][1]
    assert out['outside'][0] == 'QEMUError' and \
        'outside the block' in out['outside'][1]
    assert out['native'][0] == 'QEMUError'
    assert out['no_name'][0] == 'TypeError'
    assert out['no_prefix'][0] == 'ValueError'
    assert out['first'] == 'ok'
    assert out['twice'][0] == 'QEMUError'
    assert out['not_regblock'][0] == 'QEMUError'
    # destroy, re-add, rollback
    assert out['tmp_read'] == [0x11223344]
    assert out['tmp_gone'] == ['MemoryAccessError', False]
    assert out['tmp_again'] == ['/machine/tmp', [0x11223344]]
    assert out['map_fail'] == ['RuntimeError', 'injected map failure']
    assert out['map_fail_left'] == [False, ['/machine/blk',
                                            '/machine/beblk']], \
        out['map_fail_left']
    assert out['attach_fail'] == ['RuntimeError', 'injected attach failure']
    assert out['rolled'] == ['/machine/rolled', [0x11223344]]


test_device.machine = True


PHASES = ('U259 accesses', 'U259 reset', 'U259 again', 'U259 window',
          'U259 destroy', 'U259 iso', 'U259 iso reset', 'U259 iso again',
          'U259 iso reset2', 'U259 iso pair', 'U259 iso pair reset',
          'U259 iso writes', 'U259 iso writes reset', 'U259 end')


def _phases(err, prefix):
    """The log lines of device prefix in each U259 phase of the child."""
    lines = err.splitlines()
    pos = [lines.index(n) for n in PHASES] + [len(lines)]
    return {n: [ln for ln in lines[a + 1:b] if ln.startswith(prefix + ': ')]
            for n, a, b in zip(PHASES, pos, pos[1:])}


def _read_line(dev, op):
    return f'{dev}: read of {op[2]} bytes at {op[1]:#x} hits no register'


def _notice(dev):
    return f'{dev}: more than {rb.WARN_BURST} similar messages per ' \
        'second; suppressing'


def _write_line(dev, op):
    return f'{dev}: write of {op[2]} bytes at {op[1]:#x} hits no ' \
        f'register (value {op[3]:#x})'


def _summary(dev, group, total):
    return f'{dev}: {group - 2} similar messages suppressed ({group} in ' \
        f'the group, {total} in total)'


def test_rate_limit():
    """The stored verify of U259: the OC2 format-string-keyed sink."""
    out = child()
    burst = rb.WARN_BURST
    hot = _phases(out['_stderr'], 'hot')
    reads, reads2, reads3 = rb.HOT_READS, rb.HOT_READS2, rb.HOT_READS3
    # 40 reads at 40 addresses, one format string: the budget in full,
    # then the first message of the group and the notice; the 3 writes
    # (the other format string) stay under the budget: logged in full
    assert hot['U259 accesses'] == [
        _read_line('hot', op) for op in reads[:burst + 1]] + [
        _notice('hot')] + [
        f'hot: write of 4 bytes at {op[1]:#x} hits no register '
        f'(value {op[3]:#x})' for op in rb.HOT_WRITES], hot['U259 accesses']
    # the device reset ends the group: its last message and the counts
    group = len(reads) - burst
    assert hot['U259 reset'] == [
        _read_line('hot', reads[-1]),
        _summary('hot', group, len(reads))], hot['U259 reset']
    # suppression leaves the totals alone
    assert out['hot_stats'] == {'uncovered_reads': len(reads),
                                'uncovered_writes': len(rb.HOT_WRITES)}
    # reset also restarts the window: the budget in full again
    assert hot['U259 again'] == [
        _read_line('hot', op) for op in reads2[:burst + 1]] + [
        _notice('hot')], hot['U259 again']
    # past the window, the next message of the format ends the group
    # (the total excludes it) and opens a new window, logged in full
    group = len(reads2) - burst
    total = len(reads) + len(reads2)
    assert hot['U259 window'] == [
        _read_line('hot', reads2[-1]), _summary('hot', group, total)] + [
        _read_line('hot', op) for op in reads3[:burst + 1]] + [
        _notice('hot')], hot['U259 window']
    # unrealize ends the third group; nothing after it
    group = len(reads3) - burst
    total += len(reads3)
    assert hot['U259 destroy'] == [
        _read_line('hot', reads3[-1]), _summary('hot', group, total)], \
        hot['U259 destroy']
    assert not any(hot[n] for n in PHASES[5:]), hot
    assert out['hot_stats2'] == {'uncovered_reads': total,
                                 'uncovered_writes': len(rb.HOT_WRITES)}


test_rate_limit.machine = True


def test_rate_limit_devices():
    """U259: per-device groups (D1), groups of one and two, writes over
    the budget beside reads under it, the exit notifier."""
    out = child()
    burst, iso = rb.WARN_BURST, rb.ISO_READS
    a = _phases(out['_stderr'], 'isoa')
    b = _phases(out['_stderr'], 'isob')
    # interleaved, each device has its own budget and group
    for dev, ph in (('isoa', a), ('isob', b)):
        assert ph['U259 iso'] == [
            _read_line(dev, op) for op in iso[:burst + 1]] + [
            _notice(dev)], ph['U259 iso']
    group = len(iso) - burst
    assert out['iso_stats'] == [{'uncovered_reads': len(iso),
                                 'uncovered_writes': 0}] * 2
    # isoa's reset ends its group only
    assert a['U259 iso reset'] == [_read_line('isoa', iso[-1]),
                                   _summary('isoa', group, len(iso))]
    assert b['U259 iso reset'] == []
    # one message over the budget: the first message and the notice,
    # and at its end (reset) neither a last message nor counts
    assert a['U259 iso again'] == [
        _read_line('isoa', op) for op in rb.ISO_READS2] + [_notice('isoa')]
    assert a['U259 iso reset2'] == [] and a['U259 end'] == []
    # a group of two: its last message at the end, but no counts
    pair = rb.ISO_PAIR
    assert a['U259 iso pair'] == [
        _read_line('isoa', op) for op in pair[:burst + 1]] + [
        _notice('isoa')], a['U259 iso pair']
    assert a['U259 iso pair reset'] == [_read_line('isoa', pair[-1])], \
        a['U259 iso pair reset']
    # the write format over its budget; the reads between the writes
    # (the read format, under its budget) are logged in full
    writes, expect = rb.ISO_WRITES, []
    for op in rb.ISO_MIXED:
        if op[0] == 'r':
            expect.append(_read_line('isoa', op))
        elif writes.index(op) <= burst:
            expect.append(_write_line('isoa', op))
            if writes.index(op) == burst:
                expect.append(_notice('isoa'))
    assert a['U259 iso writes'] == expect, a['U259 iso writes']
    total = len(writes)
    assert a['U259 iso writes reset'] == [
        _write_line('isoa', writes[-1]),
        _summary('isoa', total - burst, total)], a['U259 iso writes reset']
    reads = len(iso) + len(rb.ISO_READS2) + len(pair) + 3
    assert out['iso_stats2'] == {'uncovered_reads': reads,
                                 'uncovered_writes': total}
    # isob's open group is ended by the exit notifier, once
    assert not any(b[n] for n in PHASES[6:-1]), b
    assert b['U259 end'] == [_read_line('isob', iso[-1]),
                             _summary('isob', group, len(iso))], \
        b['U259 end']


test_rate_limit_devices.machine = True


# --- U261: the migration roundtrip, over QMP --------------------------------

MIG_CHILD = r'''
import json, sys
import regblock_build as rb
from pyqemu.board import *
target, variant, qmp = sys.argv[1:4]
devs = []


def build(m):
    # a CPU that never runs guest code: nothing but the blocks changes
    m.add_cpu(rb.CPU_TYPE, **{'start-powered-off': True})
    for name, blk in rb.mig_blocks(variant):
        devs.append((name, len(blk.registers), m.add_register_block(
            blk, name=name, base=rb.MIG_BASES[name], size=rb.MIG_SIZE)))


def peek(m):
    # the stored values, without a read side effect (EVT is COR)
    return {name: [m._ext._regblock_peek(d.handle, i) for i in range(n)]
            for name, n, d in devs}


def report(**kw):
    print(json.dumps(kw), flush=True)


args = ['-qmp', f'unix:{qmp},server=on,wait=off']
if variant != 'source':
    args += ['-incoming', 'defer']
m = Machine._local(target, build, {}, args)
if variant == 'source':
    for name, off, size, value in rb.MIG_WRITES:
        order = 'big' if name.startswith('migbe') else 'little'
        m.memory.write(rb.MIG_BASES[name] + off, value.to_bytes(size, order))
report(phase='ready', peek=peek(m), savevm=m._ext._savevm_blocked())
# the main loop serves QMP: migrate (source) or migrate-incoming, quit
status = m.run()
after = peek(m)
# guest reads after the migration: CTRL, then EVT twice (clear on read)
base = rb.MIG_BASES['mig']
reads = [int.from_bytes(m.memory.read(base + off, size), 'little')
         for off, size in ((0x0, 4), (0x8, 2), (0x8, 2))]
m.close()
report(phase='done', status=status, peek=after, reads=reads)
'''


class QMP:
    """A minimal QMP client over a unix socket (no extra dependency)."""

    def __init__(self, path, timeout=120):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.settimeout(timeout)
                self.sock.connect(path)
                break
            except OSError:
                self.sock.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.f = self.sock.makefile('rw')
        assert 'QMP' in json.loads(self.f.readline())
        self.cmd('qmp_capabilities')

    def cmd(self, name, **args):
        self.f.write(json.dumps({'execute': name, 'arguments': args}) +
                     '\n')
        self.f.flush()
        while True:
            line = self.f.readline()
            if not line:
                raise EOFError(f'QMP closed during {name}')
            msg = json.loads(line)
            if 'return' in msg:
                return msg['return']
            if 'error' in msg:
                raise RuntimeError(f"{name}: {msg['error']['desc']}")

    def wait_migration(self, timeout=120):
        deadline = time.monotonic() + timeout
        while True:
            info = self.cmd('query-migrate')
            if info.get('status') in ('completed', 'failed'):
                return info
            assert time.monotonic() < deadline, info
            time.sleep(0.05)

    def quit(self):
        try:
            self.cmd('quit')
        except (EOFError, OSError):
            pass
        self.sock.close()


class MigChild:
    """
    One machine of the migration test in a child process.  Its stdout
    and stderr go to files in tmp, not pipes, so a long stderr (a
    sanitizer report) cannot block it; it is added to children before
    any wait, so the caller's cleanup kills it even if the start fails.
    """

    def __init__(self, variant, tmp, children, timeout=120):
        self.qmp = None
        self.qmp_path = os.path.join(tmp, f'{variant}.qmp')
        self.out_path = os.path.join(tmp, f'{variant}.out')
        self.err_path = os.path.join(tmp, f'{variant}.err')
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        with open(self.out_path, 'w', encoding='utf-8') as out, \
                open(self.err_path, 'w', encoding='utf-8') as err:
            # pylint: disable-next=consider-using-with
            self.proc = subprocess.Popen(
                [sys.executable, '-c', MIG_CHILD, _target(), variant,
                 self.qmp_path], env=env, cwd=PKGDIR,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        children.append(self)
        self.ready = json.loads(self._first_line(timeout))
        self.qmp = QMP(self.qmp_path, timeout)

    def _first_line(self, timeout):
        """The child's first report line, once complete (bounded)."""
        deadline = time.monotonic() + timeout
        while True:
            with open(self.out_path, encoding='utf-8') as f:
                text = f.read()
            if '\n' in text:
                return text.split('\n', 1)[0]
            if self.proc.poll() is not None:
                raise AssertionError(
                    f'child exited with {self.proc.returncode} before its '
                    f'ready report:\n{self._stderr()}')
            assert time.monotonic() < deadline, 'no ready report'
            time.sleep(0.05)

    def _stderr(self):
        with open(self.err_path, encoding='utf-8') as f:
            return f.read()

    def finish(self, timeout=120):
        """Quit (if connected), reap, check; the 'done' report."""
        if self.qmp is not None:
            qmp, self.qmp = self.qmp, None
            qmp.quit()
        self.proc.wait(timeout=timeout)
        err = self._stderr()
        assert self.proc.returncode == 0, (
            f'child exited with {self.proc.returncode}:\n{err}')
        assert not any(r in err for r in SANITIZER_REPORTS), (
            f'a sanitizer reported an error:\n{err}')
        with open(self.out_path, encoding='utf-8') as f:
            return json.loads(f.read().splitlines()[-1])

    def kill(self):
        """Cleanup: close QMP and kill the child if it still runs."""
        if self.qmp is not None:
            self.qmp.sock.close()
            self.qmp = None
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def test_migration():
    """The stored verify of U261: a QMP migration roundtrip keeps the
    register state; a destination of another descriptor refuses it."""
    tmp = tempfile.mkdtemp(prefix='pyqemu-u261-')
    stream = os.path.join(tmp, 'state.mig')
    children = []
    try:
        src = MigChild('source', tmp, children)
        # the guest's writes are in the storage, none a reset value
        assert src.ready['peek'] == rb.MIG_EXPECT, src.ready
        assert src.ready['savevm'] is None, src.ready
        src.qmp.cmd('migrate', uri=f'file:{stream}')
        info = src.qmp.wait_migration()
        assert info['status'] == 'completed', info
        src_done = src.finish()
        # saving read the storage, not the registers: EVT (clear on
        # read) is still set on the source
        assert src_done['peek'] == rb.MIG_EXPECT, src_done

        dst = MigChild('same', tmp, children)
        assert dst.ready['peek'] == rb.MIG_RESET, dst.ready
        dst.qmp.cmd('migrate-incoming', uri=f'file:{stream}',
                    **{'exit-on-error': False})
        info = dst.qmp.wait_migration()
        assert info['status'] == 'completed', info
        # -S: the incoming migration leaves the VM paused
        assert dst.qmp.cmd('query-status')['status'] == 'paused'
        done = dst.finish()
        assert done['peek'] == rb.MIG_EXPECT, done
        # and the guest sees it: CTRL, then EVT's value once (COR)
        assert done['reads'] == [0x12abcdef, 0x5aa5, 0], done

        # another reset value, one more register, the same layout under
        # the other name: refused at that block, which keeps its reset
        for variant, dev in (('reset', 'mig'), ('extra', 'mig'),
                             ('swap', 'migbe2')):
            bad = MigChild(variant, tmp, children)
            bad.qmp.cmd('migrate-incoming', uri=f'file:{stream}',
                        **{'exit-on-error': False})
            info = bad.qmp.wait_migration()
            assert info['status'] == 'failed', (variant, info)
            desc = info.get('error-desc', '')
            assert f'pyqemu-regblock {dev} ' in desc and \
                'another descriptor' in desc, (variant, desc)
            done = bad.finish()
            reset = list(rb.MIG_RESET[dev])
            if variant == 'reset':
                reset[0] = 0x12345679
            elif variant == 'extra':
                reset.append(0)
            assert done['peek'][dev] == reset, (variant, done)
    finally:
        for c in children:
            c.kill()
        shutil.rmtree(tmp, ignore_errors=True)


test_migration.machine = True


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
