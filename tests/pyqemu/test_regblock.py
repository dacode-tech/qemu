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
# The U266 tests run per-register/field Python hooks (OC6-B) on the C
# block in their own child: every access (value and MemTxResult) and
# every hook's state compared with RegisterDispatcher over the same
# hooks, the before/replace/after/observe modes on registers and
# fields, the no-hook fast path proved from the device's own tables and
# hook-call counter, the error boundary (exceptions, bad results, a
# wrapper call from a hook), reset and destroy; test_hook_cost runs the
# callback-cost measurement of regblock_bench.py with small counts
# (guest loops on the vCPU thread and main-thread reads).  U274/U276:
# Machine.close() releases every hook binding once; in two more
# children, the state the release leaves (hooked access refused without
# a hook, reset without a hook) and a Python finalizer that runs inside
# the close loop and tears down a block the loop has still to reach.
# U279 (D40 B): a register whose rule has no Register API mask is left
# out of the descriptor with a per-register/field diagnostic, and the
# model answers it as the C block answers an uncovered access.
# U280 (D41 C): the hooks' declared state migrates with a hooked block:
# the declaration, capture and restore rules in this process, and a QMP
# migration roundtrip of a hooked block (registers and declared hook
# state restored, the hooks dispatching on), with the failure paths
# (another declaration, a malformed, oversized or foreign hook state, a
# raising restore, a bad capture, a released binding).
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
import regblock_bench  # noqa: E402
import hashlib  # noqa: E402
from pyqemu import regblock, svd  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    Access, AddressBlock, DeviceNode, Field, Hook, RegisterBlock,
    RegisterConflictError, RegisterSchemaError, SchemaError,
    UnknownReferenceError, UnsupportedHookError, WriteAction,
)
from pyqemu.overrides import RegisterDispatcher  # noqa: E402
from pyqemu.peripheral import (  # noqa: E402
    MEMTX_ACCESS_ERROR, MEMTX_DECODE_ERROR, MEMTX_ERROR, MEMTX_OK,
)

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
                                 0, 0, 0)
    assert desc.hooks == () and not any(r.flags for r in desc.registers)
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


def test_descriptor_mixed():
    # D40 B: one unmodelled register among good ones.  The C block gets
    # the descriptor of the block without it, so it answers the
    # register as an uncovered access; the model answers it the same.
    bad = rb.reg('ONCE', 0x8, 32, Access.RW_ONCE, 0x77)
    flags = rb.reg('FLG', 0x14, 32, Access.RW, 0, fields=(
        Field('A', 0, 1, Access.RW),
        Field('S', 1, 1, Access.RW, on_write=WriteAction.W1S)))
    regs = rb.LE_BLOCK.registers
    mixed = RegisterBlock('BLK', 'blk', 'little', 32,
                          registers=regs[:2] + (bad,) + regs[3:4] +
                          (flags,))
    good = RegisterBlock('BLK', 'blk', 'little', 32,
                         registers=regs[:2] + regs[3:4])
    desc = regblock.descriptor(mixed, size=0x20)
    ref = regblock.descriptor(good, size=0x20)
    assert desc.registers == ref.registers
    assert [r.name for r in desc.registers] == ['CTRL', 'STAT', 'KEY']
    assert [(d.severity, d.code, d.at) for d in desc.diagnostics] == [
        ('warning', 'REG-UNMODELLED', 'blk.registers.ONCE'),
        ('warning', 'REG-UNMODELLED', 'blk.FLG.S')]
    assert 'rw_once' in desc.diagnostics[0].message
    assert desc.c_specs() == ref.c_specs()
    # the model: same values and warnings as the block without them
    ops = (('r', 0x0, 4), ('w', 0x0, 4, 0xffffffff), ('r', 0x0, 4),
           ('r', 0x4, 4), ('w', 0x4, 4, 0x0f), ('r', 0x4, 4),
           ('r', 0x8, 4), ('w', 0x8, 4, 0x1), ('r', 0x8, 4),
           ('r', 0xc, 1), ('w', 0x14, 4, 3), ('r', 0x14, 4))
    got, d = model(mixed, ops)
    want, _ = model(good, ops)
    assert got == want, (got, want)
    assert d.read(0x8, 4).diagnostic.code == 'REG-UNMODELLED'
    assert d.diagnostics == desc.diagnostics
    # hooks: indices follow the modelled registers; the unmodelled
    # register's hooks are left out with a REG-HOOK-UNBOUND warning
    node = DeviceNode('blk', impl='svd_stub', registers=mixed, hooks=(
        Hook('k', 'runtime', 'blk.KEY', 'mod:fn', 'before'),
        Hook('o', 'runtime', 'blk.ONCE', 'mod:fn', 'observe'),
        Hook('s', 'runtime', 'blk.FLG.A', 'mod:fn', 'after')))
    desc = regblock.descriptor(node, size=0x20)
    assert [(h.hook.id, h.index) for h in desc.hooks] == [('k', 2)]
    assert [r.flags for r in desc.registers] == [
        0, 0, regblock.REG_HOOKED | regblock.REG_HOOK_BEFORE]
    assert [(d.code, d.at) for d in desc.diagnostics] == [
        ('REG-UNMODELLED', 'blk.registers.ONCE'),
        ('REG-UNMODELLED', 'blk.FLG.S'),
        ('REG-HOOK-UNBOUND', 'blk.registers.ONCE'),
        ('REG-HOOK-UNBOUND', 'blk.FLG.A')]
    # a replace hook on S models FLG again
    node = DeviceNode('blk', impl='svd_stub', registers=mixed, hooks=(
        Hook('s', 'runtime', 'blk.FLG.S', 'mod:fn', 'replace'),))
    desc = regblock.descriptor(node, size=0x20)
    assert [r.name for r in desc.registers] == ['CTRL', 'STAT', 'KEY',
                                                'FLG']
    assert [(d.code, d.at) for d in desc.diagnostics] == [
        ('REG-UNMODELLED', 'blk.registers.ONCE')]
    assert [(h.hook.id, h.index) for h in desc.hooks] == [('s', 3)]


def test_descriptor_errors():
    def block(*regs, endian='little'):
        return RegisterBlock('B', 'b', endian, 32, registers=regs)

    # a non-native action (D40 B): the register is left out with a
    # per-field diagnostic, the same rule as the dispatcher
    w1s = block(rb.reg('R', 0, 32, Access.RW, 0, fields=(
        Field('F', 0, 1, Access.RW, on_write=WriteAction.W1S),)))
    desc = regblock.descriptor(w1s)
    assert desc.registers == () and desc.size == 4
    assert [(d.code, d.at) for d in desc.diagnostics] == [
        ('REG-UNMODELLED', 'b.R.F')]
    assert RegisterDispatcher(rb.machine_ir(w1s),
                              'b').diagnostics == desc.diagnostics
    once = block(rb.reg('R', 0, 32, Access.WRITE_ONCE, 0))
    desc = regblock.descriptor(once)
    assert desc.registers == () and desc.c_specs() == []
    assert [(d.code, d.at) for d in desc.diagnostics] == [
        ('REG-UNMODELLED', 'b.registers.R')]
    # an unmodelled register must still lie inside the region
    assert raises(RegisterSchemaError, regblock.descriptor, once, size=2)
    # overlapping registers: the whole block, native or not
    overlap = block(rb.reg('A', 0, 32, Access.RW, 0),
                    rb.reg('B', 2, 16, Access.RW, 0))
    assert raises(RegisterConflictError, regblock.descriptor, overlap)
    overlap = block(rb.reg('A', 0, 32, Access.RW, 0),
                    rb.reg('B', 2, 16, Access.RW_ONCE, 0))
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
    # runtime register hooks (U266): validated, in the descriptor
    hooked = DeviceNode('b', impl='svd_stub', registers=block(
        rb.reg('R', 0, 32, Access.RW, 0)), hooks=(Hook(
            'h', 'runtime', 'b.R', 'mod:fn', 'observe'),))
    desc = regblock.descriptor(hooked)
    assert [r.flags for r in desc.registers] == [
        regblock.REG_HOOKED | regblock.REG_HOOK_AFTER]
    assert [(h.hook.id, h.index) for h in desc.hooks] == [('h', 0)]
    # a bare RegisterBlock carries no hooks: the caller's guarantee
    plain = regblock.descriptor(hooked.registers)
    assert plain.device == 'b' and plain.hooks == ()
    assert plain.registers[0].flags == 0

    def node(*hooks, regs=(rb.reg('R', 0, 32, Access.RW, 0),)):
        return DeviceNode('b', impl='svd_stub', registers=block(*regs),
                          hooks=hooks)

    def hook(hid, target, mode, phase='runtime'):
        return Hook(hid, phase, target, 'mod:fn', mode)

    # a device-level runtime hook needs impl="python"
    assert raises(UnsupportedHookError, regblock.descriptor,
                  node(hook('d', 'b', 'observe')))
    # a target outside the device, an unknown register
    assert raises(UnknownReferenceError, regblock.descriptor,
                  node(hook('x', 'c.R', 'observe')))
    assert raises(UnknownReferenceError, regblock.descriptor,
                  node(hook('x', 'b.NOPE', 'observe')))
    # two replace hooks on one target; merge is construction-only
    assert raises(UnsupportedHookError, regblock.descriptor,
                  node(hook('r1', 'b.R', 'replace'),
                       hook('r2', 'b.R', 'replace')))
    assert raises(UnsupportedHookError, regblock.descriptor,
                  node(hook('m', 'b.R', 'merge')))
    # a non-native rule needs a replace hook on its bits (as the model);
    # without one the register and its hooks are left out (D40 B)
    w1s = (rb.reg('R', 0, 32, Access.RW, 0, fields=(
        Field('F', 0, 1, Access.RW, on_write=WriteAction.W1S),)),)
    desc = regblock.descriptor(node(hook('o', 'b.R', 'observe'), regs=w1s))
    assert desc.registers == () and desc.hooks == ()
    assert [(d.code, d.at) for d in desc.diagnostics] == [
        ('REG-UNMODELLED', 'b.R.F'),
        ('REG-HOOK-UNBOUND', 'b.registers.R')]
    desc = regblock.descriptor(node(hook('f', 'b.R.F', 'replace'),
                                    regs=w1s))
    assert desc.registers[0].flags == (regblock.REG_HOOKED |
                                       regblock.REG_HOOK_REPLACE)
    assert desc.hooks[0].field.name == 'F'
    assert desc.diagnostics == ()
    # construction hooks alone leave the block unhooked
    desc = regblock.descriptor(node(hook('c', 'b', 'construct', 'construct')))
    assert desc.hooks == () and desc.registers[0].flags == 0
    # the hooks' callables are imported by RegisterHooks, not before
    assert raises(UnsupportedHookError, regblock.RegisterHooks,
                  regblock.descriptor(hooked))
    assert raises(ValueError, regblock.RegisterHooks, plain)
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
    # U280: a hook-state declaration needs a hooked register; a bad
    # hook_state argument is refused before the device
    out['state_unhooked'] = outcome(ext._regblock_configure, raw.handle,
                                    'X', 4, 2,
                                    [('A', 0, 32, 0, 0, 0, 0, 0)], 'x',
                                    '{"h":{"n":"int"}}')
    out['state_empty'] = outcome(ext._regblock_configure, raw.handle, 'X',
                                 4, 2, [], 'x', '')
    out['state_type'] = outcome(ext._regblock_configure, raw.handle, 'X',
                                4, 2, [], 'x', b'x')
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
# U274: no hooked block, no hook binding released at the close
out['regblocks_closed'] = m._construction._regblocks_closed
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
    assert out['state_unhooked'][0] == 'QEMUError' and \
        'needs a hooked register' in out['state_unhooked'][1], out
    assert out['state_empty'][0] == 'ValueError', out
    assert out['state_type'][0] == 'TypeError', out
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


# --- U266: per-register/field hooks on the C block --------------------------

HOOK_CHILD = r'''
import gc, json, sys, weakref
import regblock_build as rb
from pyqemu.board import *
target = sys.argv[1]
out = {}
keep = {}


def access(m, base, ops, order='little'):
    # (MemTxResult, value read or None) of each guest access
    res = []
    for op in ops:
        try:
            if op[0] == 'r':
                v = int.from_bytes(m.memory.read(base + op[1], op[2]), order)
                res.append([0, v])
            else:
                m.memory.write(base + op[1], op[3].to_bytes(op[2], order))
                res.append([0, None])
        except m._ext.MemoryAccessError as e:
            res.append([e.result, None])
    return res


def info(m, dev):
    return m._ext._regblock_hook_info(dev.handle)


def states(dev, ids):
    # a copy: the hooks keep changing their state
    return json.loads(json.dumps(
        {i: dev.register_hooks.hook_state(i) for i in ids}))


def build(m):
    m.add_cpu(rb.CPU_TYPE)
    keep['hk'] = m.add_register_block(rb.HK_NODE, name='hk',
                                      base=rb.HK_BASE, size=rb.HK_SIZE)
    keep['hkbe'] = m.add_register_block(rb.HKBE_NODE, name='hkbe',
                                        base=rb.HKBE_BASE)
    keep['hkb'] = m.add_register_block(rb.HKB_NODE, name='hkb',
                                       base=rb.HKB_BASE)
    # U274: unrealized (in the QOM tree) before Machine.close()
    keep['hkun'] = m.add_register_block(rb.HKB_NODE, name='hkun')
    # the no-hook fast path: the U257 block, and a hooked node's block
    # passed bare (its hooks left out)
    keep['blk'] = m.add_register_block(rb.LE_BLOCK, name='blk',
                                       base=rb.BASE, size=rb.LE_SIZE)
    keep['bare'] = m.add_register_block(rb.HKBE_NODE.registers, name='bare',
                                        base=rb.TMP_BASE)
    # the bind refusals, on devices never attached
    raw = Device('pyqemu-regblock')
    ext = m._ext
    # an unconfigured device: no callbacks, not the hooked ops
    out['info_raw'] = ext._regblock_hook_info(raw.handle)
    for name, flags in (('phase_only', 2), ('hooked_only', 1),
                        ('unknown', 0x10 | 1 | 2)):
        out['flags_' + name] = None
        try:
            ext._regblock_configure(raw.handle, 'X', 4, 2,
                                    [('R', 0, 32, 0, 0, 0, 0, 0, flags)], 'x')
        except ext.QEMUError as e:
            out['flags_' + name] = str(e)
    ext._regblock_configure(raw.handle, 'X', 4, 2,
                            [('R', 0, 32, 0, 0, 0, 0, 0, 0)], 'x')
    try:
        ext._regblock_bind_hooks(raw.handle, keep['hk'].register_hooks)
        out['bind_unhooked'] = 'ok'
    except ext.QEMUError as e:
        out['bind_unhooked'] = str(e)
    raw.close()
    # destroy (unrealize) releases the binding; the runner stays readable
    tmp = m.add_register_block(rb.HKBE_NODE, name='hktmp',
                               base=rb.TMP_BASE + 0x100)
    m.memory.read(rb.TMP_BASE + 0x100, 4)
    binding, hooks = tmp._binding, tmp.register_hooks
    released = binding.released
    tmp.destroy()
    out['destroyed'] = [released, binding.released,
                        len(hooks.hook_state('be_obs')['log'])]
    try:
        ext._regblock_bind_hooks(keep['hk'].handle, keep['hk'].register_hooks)
        out['bind_realized'] = 'ok'
    except ext.QEMUError as e:
        out['bind_realized'] = str(e)


m = Machine._local(target, build, {}, [])
rb.MACHINE.append(m)
hk, hkbe, blk, bare = keep['hk'], keep['hkbe'], keep['blk'], keep['bare']
hkb = keep['hkb']
out['register_hooks'] = [d.register_hooks is not None
                         for d in (hk, hkbe, blk, bare)]
out['info_start'] = {k: info(m, d) for k, d in keep.items()}
# the machine-ready reset ran after build(): fresh hook state
out['hk'] = access(m, rb.HK_BASE, rb.HK_OPS)
out['hk_peek'] = [m._ext._regblock_peek(hk.handle, i) for i in range(7)]
out['hk_state'] = states(hk, rb.HK_HOOK_IDS)
out['hk_failures'] = [hk.register_hooks.failures,
                      list(hk.register_hooks.last_failure.__dict__.values())
                      if hk.register_hooks.last_failure else None]
out['binding'] = [hk._binding.errors, hk._binding.released]
out['hkbe'] = access(m, rb.HKBE_BASE, rb.HKBE_OPS, 'big')
out['hkbe_state'] = states(hkbe, ('be_obs', 'be_after'))
# a before hook that succeeds: the default access proceeds
out['hkb'] = access(m, rb.HKB_BASE, rb.HKB_OPS)
out['hkb_state'] = states(hkb, ('b_before',))
out['hkb_peek'] = m._ext._regblock_peek(hkb.handle, 0)
# the binding's own boundary: a runner that returns a bad result (the
# runner itself never does; its access() is replaced on the instance)
runner, binding = hkbe.register_hooks, hkbe._binding
stored = m._ext._regblock_peek(hkbe.handle, 0)
runner.access = lambda *args: ('bad', 0)
out['bad_type'] = access(m, rb.HKBE_BASE, (('r', 0x0, 4),), 'big')
# an out-of-range result on POST_WRITE: its value is not stored
runner.access = lambda *args: (9, 0xdead)
out['bad_range'] = access(m, rb.HKBE_BASE, (('w', 0x0, 4, 0x01020304),),
                          'big')
del runner.access
out['bad_peek'] = [stored, m._ext._regblock_peek(hkbe.handle, 0)]
out['bad_binding'] = [binding.errors, binding.last_error]
out['bad_after'] = access(m, rb.HKBE_BASE, (('r', 0x0, 4),), 'big')
# a register without hooks in the hooked block: no hook phase runs
before = info(m, hk)['hook_calls']
out['plain'] = access(m, rb.HK_BASE, rb.HK_PLAIN_OPS)
out['plain_calls'] = info(m, hk)['hook_calls'] - before
# the same accesses on the no-hook blocks
out['blk'] = access(m, rb.BASE, rb.LE_OPS)
out['bare'] = access(m, rb.TMP_BASE, rb.HKBE_OPS, 'big')
out['info_end'] = {k: info(m, d) for k, d in keep.items()}
# reset: the registers and the hooks' state; no hook runs on reset
calls = info(m, hk)['hook_calls']
hk.reset()
out['reset_calls'] = info(m, hk)['hook_calls'] - calls
out['reset_state'] = states(hk, rb.HK_HOOK_IDS)
out['reset_peek'] = [m._ext._regblock_peek(hk.handle, i) for i in range(7)]
out['after_reset'] = access(m, rb.HK_BASE, (('r', 0x4, 4), ('r', 0x0, 4)))
# U274: Machine.close() releases every hooked block's binding (and with
# it the runner), once; a block unrealized before, still in the QOM
# tree (its unrealize released it), is not released again
un = keep['hkun']
un_binding = un._binding
m._ext.object_property_set_bool(un.handle, 'realized', False)
un.close()
del un, runner
un_ref = weakref.ref(un_binding)
bindings = [d._binding for d in (hk, hkbe, hkb)]
runners = [weakref.ref(d.register_hooks) for d in (hk, hkbe, hkb)]
out['close_before'] = [[b.released for b in bindings], un_binding.released]
m.close()
gc.collect()
# hkun's binding: still alive while this child holds it (a second drop
# of the device's reference would have freed it under the strong
# reference held here, and cleared the weak one), freed once it is let
# go (the device holds no reference any more)
alive = un_ref() is un_binding
released = un_binding.released
del un_binding
gc.collect()
out['close_after'] = [m._construction._regblocks_closed,
                      [b.released for b in bindings],
                      [r() is None for r in runners],
                      released, alive, un_ref() is None]
print(json.dumps(out))
'''


def run_hook_child(timeout=180, script=HOOK_CHILD):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script, _target()],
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


_HOOK_CHILD = []


def hook_child():
    """The hook child's result, run once for every U266 machine test."""
    if not _HOOK_CHILD:
        _HOOK_CHILD.append(run_hook_child())
    return _HOOK_CHILD[0]


def hook_model(node, ops, n=0):
    """
    RegisterDispatcher over node's hooks: ([MemTxResult, value read or
    None] per access, the dispatcher).
    """
    d = RegisterDispatcher(rb.hooked_ir(node), node.id)
    out = []
    for op in ops:
        if op[0] == 'r':
            r = d.read(op[1], op[2])
            out.append([r.result, r.value if r.result == MEMTX_OK
                        else None])
        else:
            r = d.write(op[1], op[3], op[2])
            out.append([r.result, None])
    return out, d


def _json(v):
    return json.loads(json.dumps(v))


def test_hooks():
    """The stored verify of U266 (1): Python hooks on the C block, every
    mode on registers and fields, under guest MMIO, against the model."""
    out = hook_child()
    hk_model, disp = hook_model(rb.HK_NODE, rb.HK_OPS)
    # the device and the model agree access by access (result, value)
    assert out['hk'] == hk_model, (out['hk'], hk_model)
    # and every hook saw the same contexts and kept the same state
    # (but re: its wrapper call has no machine in the model, so the
    # model's error is IndexError; test_hook_errors checks the device's)
    for hid in rb.HK_HOOK_IDS:
        if hid == 're':
            continue
        assert out['hk_state'][hid] == _json(disp.hook_state(hid)), (
            hid, out['hk_state'][hid], disp.hook_state(hid))
    assert out['hk_peek'] == [disp.peek(n) for n in (
        'CTRL', 'CNT', 'SET', 'ERR', 'RE', 'PLAIN', 'EVT')]
    hk = [v for _, v in out['hk']]
    # explicitly: before/after/observe on CTRL (after sets bit 8 on a
    # write; the RO ID field kept), a byte-lane write
    assert hk[0] == 0x11 and hk[2] == 0x00ffffff
    assert hk[4] == 0 and hk[5] == 0x01ff
    log = out['hk_state']['ctrl_before']['log']
    assert log[1] == ['log', 'CTRL', None, True, 0, 4, 0xffffffff, 0x11]
    # the field before hook sees the written field bits
    assert out['hk_state']['cfg_before']['log'][1][6] == 0xffffff
    # register replace: a read counter, a write of the low byte only
    assert hk[6:8] == [1, 2] and hk[9] == 3 and out['hk_peek'][1] == 0x34
    # field replace: write-one-to-set S; T plain; C clear-on-read
    assert hk[12:14] == [0x00ffff07, 0x0000ff07]
    # a big-endian hooked register: the same model, its own lanes
    be_model, be_disp = hook_model(rb.HKBE_NODE, rb.HKBE_OPS)
    assert out['hkbe'] == be_model, (out['hkbe'], be_model)
    assert out['hkbe_state']['be_obs'] == _json(
        be_disp.hook_state('be_obs'))
    assert out['hkbe'][3] == [0, 0x11223300 | 0x100]
    # a before hook alone that succeeds: the default access proceeds
    # (RO kept, the clear-on-read field cleared by the read) and the
    # hook saw each access before it
    hkb_model, hkb_disp = hook_model(rb.HKB_NODE, rb.HKB_OPS)
    assert out['hkb'] == hkb_model, (out['hkb'], hkb_model)
    assert out['hkb_state']['b_before'] == _json(
        hkb_disp.hook_state('b_before'))
    assert out['hkb_peek'] == hkb_disp.peek('R') == 0x1234
    assert [v for _, v in out['hkb']] == [5, None, 0x00ab1234,
                                          0x00001234, None, 0x0007]
    assert len(out['hkb_state']['b_before']['log']) == len(rb.HKB_OPS)


test_hooks.machine = True


def test_hook_fast_path():
    """U266 (2): a block without hooks keeps the plain C path; so does a
    register without hooks in a hooked block."""
    out = hook_child()
    start, end = out['info_start'], out['info_end']
    # from the device's own tables: no callback, the plain read/write ops
    for k in ('blk', 'bare'):
        assert start[k] == end[k] == {'hooked_regs': 0, 'hook_ops': False,
                                      'hook_calls': 0}, (k, start, end)
    # the hooked block: callbacks on the six hooked registers only
    assert start['hk'] == {'hooked_regs': 6, 'hook_ops': True,
                           'hook_calls': 0}, start['hk']
    assert start['hkbe']['hooked_regs'] == 1
    assert out['register_hooks'] == [True, True, False, False]
    # the hooked ops pass a register without hooks to the plain path:
    # no hook phase, the model's results
    assert out['plain_calls'] == 0
    plain_model, _ = hook_model(rb.HK_NODE, rb.HK_PLAIN_OPS)
    assert out['plain'] == plain_model
    assert out['plain'][-1] == [0, 0x7fbc]
    bare_model, _ = model(rb.HKBE_BLOCK, rb.HKBE_OPS)
    assert [v for _, v in out['bare']] == [v for v, _ in bare_model]
    assert all(r == 0 for r, _ in out['bare'])
    # the U257 block's results are unchanged (test_device's values)
    le_model, _ = model(rb.LE_BLOCK, rb.LE_OPS)
    assert [v for _, v in out['blk']] == [v for v, _ in le_model]
    # the C checks of the flags
    assert 'needs a hook phase' in out['flags_phase_only']
    assert 'needs a hook phase' in out['flags_hooked_only']
    assert 'unknown flags' in out['flags_unknown']
    assert out['info_raw'] == {'hooked_regs': 0, 'hook_ops': False,
                               'hook_calls': 0}, out['info_raw']
    assert 'no hooked register' in out['bind_unhooked']
    assert 'realized already' in out['bind_realized']


test_hook_fast_path.machine = True


def test_hook_errors():
    """U266 (3): the callback error boundary: a hook exception or bad
    result fails the access with a MemTxResult; nothing crosses C."""
    out = hook_child()
    hk = out['hk']
    ops = rb.HK_OPS
    at = {i: (op, hk[i]) for i, op in enumerate(ops)}
    # before raised: MEMTX_ERROR, the write not committed
    assert at[15] == (ops[15], [MEMTX_ERROR, None]) and hk[16] == [0, 0]
    # after returned a str: MEMTX_ERROR, the write committed
    assert hk[17] == [MEMTX_ERROR, None] and hk[18] == [0, 0x7e57]
    # observe raised PeripheralAccessError(result=MEMTX_DECODE_ERROR)
    assert hk[19] == [0, None]
    assert hk[20] == hk[21] == [MEMTX_DECODE_ERROR, None]
    # a wrapper call from a hook is refused (RuntimeError): MEMTX_ERROR
    assert hk[22] == hk[23] == [MEMTX_ERROR, None]
    assert out['hk_state']['re'] == {'error': 'RuntimeError'}
    # 6 failed accesses, recorded by the runner; the binding's own
    # boundary never fired; the first failure on stderr
    assert out['hk_failures'][0] == 6, out['hk_failures']
    assert out['hk_failures'][1][:2] == ['re', 'before']
    assert out['binding'] == [0, False]
    err = out['_stderr']
    assert 'pyqemu: hk: register hook err_before (before) failed the ' \
        'access: RuntimeError: refused 0xbad' in err, err
    # the binding's own boundary: a bad runner result is MEMTX_ERROR,
    # counted in .errors, the first on stderr; an out-of-range result
    # does not change the stored value (POST_WRITE)
    assert out['bad_type'] == [[MEMTX_ERROR, None]]
    assert out['bad_range'] == [[MEMTX_ERROR, None]]
    assert out['bad_peek'][1] == 0x01020304 != 0xdead
    assert out['bad_binding'][0] == 2, out['bad_binding']
    assert 'not a MemTxResult' in out['bad_binding'][1]
    assert 'pyqemu: register hooks: TypeError: the hook runner returned ' \
        '(str, int), not two ints (MEMTX_ERROR' in err, err
    assert out['bad_after'] == [[0, 0x01020304]]
    # reset: no hook phase, fresh state, reset values
    assert out['reset_calls'] == 0
    assert all(v == {} for v in out['reset_state'].values()), \
        out['reset_state']
    assert out['reset_peek'] == [0x11, 0, 0, 0, 0, 0x600d, 0]
    assert out['after_reset'] == [[0, 1], [0, 0x11]]
    # destroy released the binding; the runner keeps its state
    assert out['destroyed'] == [False, True, 1]


test_hook_errors.machine = True


def test_hook_close():
    """U274: Machine.close() releases the hook binding of every hooked
    register block, and with it the runner, exactly once; nothing for
    a block released already or a machine without hooked blocks."""
    out = hook_child()
    # held by the devices until the close
    assert out['close_before'] == [[False] * 3, True], out['close_before']
    # hk, hkbe and hkb released by the close and their runners freed;
    # hkun (unrealized before) not counted and not released again: its
    # binding outlived the close under the child's own reference (no
    # second drop of the device's reference) and was freed when the
    # child dropped that (no reference leaked); weak references, not
    # reference-count arithmetic, so no interpreter detail is assumed
    assert out['close_after'] == [3, [True] * 3, [True] * 3, True, True,
                                  True], out['close_after']
    assert child()['regblocks_closed'] == 0


test_hook_close.machine = True


# U276: the state pyqemu_regblock_close_all() leaves.  Machine.close()
# runs qemu_cleanup() right after it, so nothing can be accessed there;
# the test helper _regblock_close_all() runs the same release on a
# machine that stays usable.
POST_CLOSE_CHILD = r"""
import json, sys
import regblock_build as rb
from pyqemu.board import *
target = sys.argv[1]
out = {}
keep = {}


def access(m, ops):
    res = []
    for op in ops:
        try:
            if op[0] == 'r':
                v = int.from_bytes(m.memory.read(rb.HK_BASE + op[1], op[2]),
                                   'little')
                res.append([0, v])
            else:
                m.memory.write(rb.HK_BASE + op[1],
                               op[3].to_bytes(op[2], 'little'))
                res.append([0, None])
        except m._ext.MemoryAccessError as e:
            res.append([e.result, None])
    return res


def build(m):
    m.add_cpu(rb.CPU_TYPE)
    keep['hk'] = m.add_register_block(rb.HK_NODE, name='hk',
                                      base=rb.HK_BASE, size=rb.HK_SIZE)


m = Machine._local(target, build, {}, [])
ext = m._ext
hk = keep['hk']
runner, binding = hk.register_hooks, hk._binding


def calls():
    return ext._regblock_hook_info(hk.handle)['hook_calls']


def peek():
    return [ext._regblock_peek(hk.handle, i) for i in range(7)]


def states():
    return json.loads(json.dumps({i: runner.hook_state(i)
                                  for i in rb.HK_HOOK_IDS}))


# hooked accesses while bound: the hooks keep some state
out['open'] = access(m, (('w', 0x0, 4, 0x22), ('r', 0x0, 4), ('r', 0x4, 4),
                         ('w', 0x8, 4, 0x0300)))
state, stored, before = states(), peek(), calls()
out['state_kept'] = bool(state['ctrl_before']) and bool(state['cnt'])
# the release; a second one releases nothing
out['closed'] = [ext._regblock_close_all(), ext._regblock_close_all(),
                 binding.released]
# every hooked register refuses (CTRL, CNT, SET, EVT), nothing stored;
# the register without hooks (PLAIN, 0x14) still works
out['access'] = access(m, (('r', 0x0, 4), ('w', 0x0, 4, 0x33), ('r', 0x4, 4),
                           ('w', 0x8, 4, 0x1), ('r', 0x18, 2), ('r', 0x14, 4),
                           ('w', 0x14, 4, 0x5a5), ('r', 0x14, 4)))
out['access_calls'] = calls() - before
out['access_peek'] = [stored, peek()]
# device and machine reset: the registers reset, no hook phase, and the
# runner's state kept (its reset() is not called any more)
hk.reset()
out['dev_reset'] = [calls() - before, peek(), states() == state]
access(m, (('w', 0x14, 4, 0x1),))
m.reset()
out['machine_reset'] = [calls() - before, peek(), states() == state]
out['errors'] = [runner.failures, binding.errors]
del runner, binding
m.close()
out['close'] = m._construction._regblocks_closed
print(json.dumps(out))
"""


def test_hook_post_close():
    """U276: after the close release, a hooked access is
    MEMTX_ACCESS_ERROR without a hook, a reset calls no hook, a register
    without hooks still works, and Machine.close() releases nothing
    again."""
    out = run_hook_child(script=POST_CLOSE_CHILD)
    assert all(r == 0 for r, _ in out['open']), out['open']
    assert out['state_kept'] is True
    assert out['closed'] == [1, 0, True], out['closed']
    acc = MEMTX_ACCESS_ERROR
    assert out['access'] == [[acc, None]] * 5 + [
        [0, 0x600d], [0, None], [0, 0x5a5]], out['access']
    assert out['access_calls'] == 0
    stored, after = out['access_peek']
    assert after == stored[:5] + [0x5a5] + stored[6:], out['access_peek']
    reset = [0x11, 0, 0, 0, 0, 0x600d, 0]
    assert stored != reset
    assert out['dev_reset'] == [0, reset, True], out['dev_reset']
    assert out['machine_reset'] == [0, reset, True], out['machine_reset']
    assert out['errors'] == [0, 0], out['errors']
    assert out['close'] == 0


test_hook_post_close.machine = True


# U276: a finalizer that runs inside pyqemu_regblock_close_all(), from
# the release of a binding (its runner, then the runner's hook state, is
# freed there), while the loop still has blocks to release.  Each of fa
# and fb holds, in a hook's state, a Fin aimed at the other: the first
# Fin to run tears the other block down (unparent, which unrealizes it
# and so releases its binding, nested, running the other Fin), then
# waits for the RCU callbacks (the bus drops its reference to a device
# that left it through call_rcu()) and drops its own reference, so only
# the close loop's snapshot reference keeps that block alive until the
# loop reaches it.  The blocks are not mapped: no flat view holds a
# reference to them.
FIN_CHILD = r"""
import gc, json, sys, weakref
import regblock_build as rb
from pyqemu.board import *
target = sys.argv[1]
out = {}
keep = {}
log = []
NAMES = ('fa', 'fb', 'fc')


def build(m):
    m.add_cpu(rb.CPU_TYPE)
    for name in NAMES:
        keep[name] = m.add_register_block(rb.HKB_NODE, name=name)


class Fin:
    def __init__(self, name, other, handle):
        self.name, self.other, self.handle = name, other, handle

    def __del__(self):
        rec = {'name': self.name, 'other': self.other,
               'state': m._construction.state,
               'released': {n: bindings[n].released for n in NAMES}}
        try:
            if not bindings[self.other].released:
                ext.object_unparent(self.handle)
                rec['other_released'] = bindings[self.other].released
                # the bus drops its reference through call_rcu()
                ext._drain_call_rcu()
                rec['refcount'] = ext._refcount(self.handle)
            ext.object_unref(self.handle)
        except BaseException as e:
            rec['error'] = f'{type(e).__name__}: {e}'
        log.append(rec)


m = Machine._local(target, build, {}, [])
ext = m._ext
bindings = {n: keep[n]._binding for n in NAMES}
runners = {n: weakref.ref(keep[n].register_hooks) for n in NAMES}
for name, other in (('fa', 'fb'), ('fb', 'fa')):
    keep[name].register_hooks.hook_state('b_before')['fin'] = Fin(
        name, other, ext.object_ref(keep[other].handle))
del name, other
m.close()
gc.collect()
out['closed'] = m._construction._regblocks_closed
out['released'] = [bindings[n].released for n in NAMES]
out['runners'] = [runners[n]() is None for n in NAMES]
out['log'] = log
print(json.dumps(out))
"""


def test_hook_close_finalizer():
    """U276: a Python finalizer run by a binding's release inside the
    close loop may tear down a block the loop has still to reach: the
    loop's snapshot reference keeps it alive, it is released once (by
    its unrealize, so not counted again) and every runner is freed."""
    out = run_hook_child(script=FIN_CHILD)
    # fc and the first of fa/fb counted; the other released from the Fin
    assert out['closed'] == 2, out
    assert out['released'] == [True] * 3, out
    assert out['runners'] == [True] * 3, out
    log = out['log']
    assert len(log) == 2 and not any('error' in r for r in log), log
    # the nested (passive) Fin ends first, inside the active one
    passive, active = log
    assert {passive['name'], active['name']} == {'fa', 'fb'}, log
    assert passive['name'] == active['other'], log
    assert 'refcount' not in passive, log
    # both inside Machine.close(), after the construction was closed
    assert passive['state'] == active['state'] == 'closed', log
    # the active Fin ran while its own binding was released and the
    # other's was not; its unparent released that one (nested)
    assert active['released'][active['name']] is True, log
    assert active['released'][active['other']] is False, log
    assert active['other_released'] is True, log
    # the Fin's own handle and the close loop's snapshot reference
    assert active['refcount'] == 2, log
    assert 'Exception ignored' not in out['_stderr'], out['_stderr']


test_hook_close_finalizer.machine = True


def test_hook_cost():
    """U266 (4): the callback-cost measurement (regblock_bench.py) with
    small counts: correctness checked by the children, timings
    reported, never asserted."""
    counts = [int(x) for x in os.environ.get(
        'PYQEMU_REGBLOCK_COST_COUNTS', '500,2500').split(',')]
    lines = []
    try:
        result = regblock_bench.measure(PKGDIR, _target(), counts, 1,
                                        raw=lines.append)
    except SystemExit as e:
        # a child's check failed: this test fails, the others still run
        raise AssertionError(str(e)) from None
    for line in lines:
        print(line)
    print('COST ' + json.dumps(result['median'], sort_keys=True))


test_hook_cost.machine = True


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


def fingerprint(desc, schema=None):
    """
    The descriptor fingerprint of pyqemu-regblock.c (prb_fingerprint(),
    U261), with the U280 hook-state suffix when schema is set: SHA-256
    over 64-bit big-endian integers and length-prefixed strings.
    """
    h = hashlib.sha256()

    def u64(v):
        h.update(v.to_bytes(8, 'big'))

    def text(t):
        b = t.encode()
        u64(len(b))
        h.update(b)
    text('pyqemu-regblock descriptor v1')
    text(desc.name)
    text(desc.device)
    u64(desc.size)
    u64(1 if desc.endian == 'big' else 0)
    u64(len(desc.registers))
    for r in sorted(desc.registers, key=lambda r: r.offset):
        text(r.name)
        for v in (r.offset, r.width, r.reset, r.ro, r.wo, r.w1c, r.cor,
                  r.flags):
            u64(v)
    if schema:
        text('pyqemu-regblock hook-state v1')
        text(schema)
    return h.digest()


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
        # U280: blocks without a hook-state declaration keep the U261
        # fingerprint and send no hook-state subsection
        with open(stream, 'rb') as f:
            data = f.read()
        for _, blk in rb.mig_blocks('source'):
            fp = fingerprint(regblock.descriptor(blk, size=rb.MIG_SIZE))
            assert data.count(fp) == 1, blk.peripheral
        assert b'hook-state' not in data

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


# --- U280 (D41 C): hook-state migration of a hooked block ------------------

HMIG_CHILD = r"""
import json, sys
import regblock_build as rb
from pyqemu.board import *
target, variant, qmp = sys.argv[1:4]
devs = []


def build(m):
    m.add_cpu(rb.CPU_TYPE, **{'start-powered-off': True})
    for base, size, node in rb.hm_nodes(variant):
        devs.append((node.id, len(node.registers.registers),
                     m.add_register_block(node, name=node.id, base=base,
                                          size=size)))


def peek(m):
    return {name: [m._ext._regblock_peek(d.handle, i) for i in range(n)]
            for name, n, d in devs}


def plain(v):
    return v.hex() if isinstance(v, bytes) else v


def states():
    out = {}
    for name, n, d in devs:
        hooks = d.register_hooks
        for hid in hooks._state:
            st = hooks.hook_state(hid)
            out[hid] = {k: plain(v) for k, v in st.items()
                        if k not in ('thread', 'log')}
            if 'log' in st:
                out[hid]['log'] = len(st['log'])
    return out


def report(**kw):
    print(json.dumps(kw), flush=True)


def access(m, block, op, off, value=None):
    base = rb.HM_BASE if block == 'hm' else rb.HMU_BASE
    if op == 'r':
        return int.from_bytes(m.memory.read(base + off, 4), 'little')
    m.memory.write(base + off, value.to_bytes(4, 'little'))
    return None


args = ['-qmp', f'unix:{qmp},server=on,wait=off']
if not variant.startswith('hsrc'):
    args += ['-incoming', 'defer']
m = Machine._local(target, build, {}, args)
hm = devs[0][2].register_hooks
reads = []
if variant.startswith('hsrc'):
    for op in rb.HM_OPS:
        reads.append(access(m, *op))
if variant == 'hsrc-badvalue':
    access(m, 'hm', 'w', 0xc, 0xf10a)
elif variant == 'hsrc-badtype':
    hm.capture_state = lambda: 'not bytes'
elif variant == 'hsrc-raise':
    def capture():
        raise KeyboardInterrupt('capture interrupted')
    hm.capture_state = capture
elif variant == 'hsrc-closed':
    m._ext._regblock_close_all()
elif variant == 'hraise':
    def restore(data):
        raise KeyboardInterrupt('restore interrupted')
    hm.restore_state = restore
report(phase='ready', peek=peek(m), states=states(), reads=reads,
       schema=[d.register_hooks.state_schema for _, _, d in devs])
status = m.run()
after = peek(m)
after_states = states()
calls = m._ext._regblock_hook_info(devs[0][2].handle)['hook_calls']
post = []
if variant != 'hsrc-closed':
    # the hooks still dispatch after the load: CNT counts on from the
    # restored n, SH appends to the restored raw
    post = [access(m, 'hm', 'r', 0x0), access(m, 'hm', 'w', 0x4, 0x01),
            access(m, 'hm', 'r', 0x10)]
final = states()
binding = devs[0][2]._binding
m.close()
report(phase='done', status=status, peek=after, states=after_states,
       post=post, final=final, calls=calls, errors=binding.errors,
       state_errors=binding.state_errors, last_error=binding.last_error)
"""


class HMigChild(MigChild):
    """A machine of the hook-state migration test (HMIG_CHILD)."""

    # pylint: disable-next=super-init-not-called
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
                [sys.executable, '-c', HMIG_CHILD, _target(), variant,
                 self.qmp_path], env=env, cwd=PKGDIR,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        children.append(self)
        self.ready = json.loads(self._first_line(timeout))
        self.qmp = QMP(self.qmp_path, timeout)


def _fresh_states():
    return {hid: {} for hid in rb.HM_HOOK_IDS + ('hmu_obs',)}


def test_hook_state_migration():
    """
    The stored verify of U280 (D41 C): a QMP migration roundtrip of a
    hooked block restores its registers and its hooks' declared state,
    the hooks dispatch on from it; undeclared state is fresh; another
    declaration, a malformed or oversized hook state, a raising restore,
    a bad capture and a released binding each fail cleanly.
    """
    tmp = tempfile.mkdtemp(prefix='pyqemu-u280-')
    stream = os.path.join(tmp, 'state.mig')
    schema = regblock.RegisterHooks(
        regblock.descriptor(rb.HM_NODE, size=rb.HM_SIZE)).state_schema
    children = []

    def incoming(variant, path, status):
        dst = HMigChild(variant, tmp, children)
        assert dst.ready['peek'] == rb.HM_RESET, dst.ready
        assert dst.ready['states'] == _fresh_states(), dst.ready
        dst.qmp.cmd('migrate-incoming', uri=f'file:{path}',
                    **{'exit-on-error': False})
        info = dst.qmp.wait_migration()
        assert info['status'] == status, (variant, info)
        return dst, info.get('error-desc', '')

    def outgoing(variant, path):
        src = HMigChild(variant, tmp, children)
        src.qmp.cmd('migrate', uri=f'file:{path}')
        info = src.qmp.wait_migration()
        return src, info

    try:
        src, info = outgoing('hsrc', stream)
        assert src.ready['schema'] == [schema, None], src.ready
        assert src.ready['peek'] == rb.HM_EXPECT, src.ready
        assert src.ready['reads'][:3] == [1, 2, 3], src.ready
        want = dict(_fresh_states(), **rb.HM_STATE)
        want['hm_und'] = {'n': 1}
        want['hmu_obs'] = {'log': 1}
        assert src.ready['states'] == want, src.ready
        assert info['status'] == 'completed', info
        src_done = src.finish()
        assert src_done['errors'] == 0, src_done

        with open(stream, 'rb') as f:
            data = f.read()
        hm_desc = regblock.descriptor(rb.HM_NODE, size=rb.HM_SIZE)
        hmu_desc = regblock.descriptor(rb.HMU_NODE, size=rb.HMU_SIZE)
        # the declaring block's fingerprint has the U280 suffix, the
        # other hooked block keeps the U261 one; one subsection
        assert data.count(fingerprint(hm_desc, schema)) == 1
        assert fingerprint(hm_desc) not in data
        assert data.count(fingerprint(hmu_desc)) == 1
        # the subsection's id in the stream (length-prefixed; the vmdesc
        # JSON at the end names it too)
        sub = b'pyqemu-regblock/hook-state'
        assert data.count(bytes([len(sub)]) + sub) == 1
        blob = json.dumps({'hm_bad': {}, 'hm_cnt': {'n': 3},
                           'hm_sh': rb.HM_STATE['hm_sh']}, sort_keys=True,
                          separators=(',', ':')).encode()
        at = data.index(blob)
        assert int.from_bytes(data[at - 4:at], 'big') == len(blob)

        # the roundtrip: registers and declared hook state restored
        dst, _ = incoming('hsame', stream, 'completed')
        assert dst.qmp.cmd('query-status')['status'] == 'paused'
        done = dst.finish()
        assert done['peek'] == rb.HM_EXPECT, done
        restored = dict(_fresh_states(), **rb.HM_STATE)
        assert done['states'] == restored, done
        # no hook ran during the load; then the hooks dispatch on
        assert done['calls'] == 0, done
        assert done['post'] == [4, None, 0xbeef], done
        final = dict(restored)
        final['hm_cnt'] = {'n': 4}
        final['hm_sh'] = {'last': 1, 'armed': False, 'tag': 'w1',
                          'raw': '11a55a01'}
        assert done['final'] == final, done
        assert (done['errors'], done['state_errors']) == (0, 0), done

        # another declaration: refused by the fingerprint
        bad, desc = incoming('hdecl', stream, 'failed')
        assert 'pyqemu-regblock hm ' in desc and \
            'another descriptor' in desc, desc
        done = bad.finish()
        assert done['states'] == _fresh_states(), done
        assert done['peek']['hm'] == rb.HM_RESET['hm'], done

        # a malformed hook state (same length, so the framing holds), an
        # oversized length, other hook ids, a 100000-deep nesting (it
        # must fail cleanly, not overflow the coroutine stack of the
        # load), a stream cut inside the hook state, and a section whose
        # subsection was cut out (fingerprint kept): the load fails, the
        # hooks keep their fresh state, and the registers of the block,
        # loaded before the subsection, are the source's (the documented
        # residual)
        end = at + len(blob)
        sub_at = data.index(bytes([len(sub)]) + sub) - 1
        assert data[sub_at] == 0x05     # QEMU_VM_SUBSECTION
        deep = 100000
        cases = (
            ('type', data.replace(b'"armed":true', b'"armed":"xy"'),
             "state key 'armed' is str, declared bool", True),
            ('size', data[:at - 4] + b'\x7f\xff\xff\xff' + data[at:],
             'exceeds 1048576 bytes', False),
            ('ids', data.replace(b'"hm_cnt":', b'"hm_cnX":'),
             'not of the declared hooks', True),
            ('deep', data[:at - 4] + deep.to_bytes(4, 'big') +
             b'[' * deep + data[end:],
             'nests deeper than its two levels', True),
            ('cut', data[:at + 10], 'the hook state is truncated', False),
            ('nosub', data[:sub_at] + data[end:],
             'has no hook state although the descriptor declares one',
             False),
        )
        for name, patched, why, runner in cases:
            path = os.path.join(tmp, f'{name}.mig')
            with open(path, 'wb') as f:
                f.write(patched)
            bad, desc = incoming('hsame', path, 'failed')
            assert why in desc and 'pyqemu-regblock hm' in desc, \
                (name, desc)
            done = bad.finish()
            assert done['states'] == _fresh_states(), (name, done)
            assert done['peek']['hm'] == rb.HM_EXPECT['hm'], (name, done)
            # only a failure of the runner itself counts in state_errors
            assert (done['errors'], done['state_errors']) == (
                0, int(runner)), (name, done)
            if runner:
                assert 'hook state is not restored' in desc, (name, desc)

        # a restore that raises a BaseException: caught at the boundary
        bad, desc = incoming('hraise', stream, 'failed')
        assert 'KeyboardInterrupt: restore interrupted' in desc, desc
        done = bad.finish()
        assert done['states'] == _fresh_states(), done
        assert done['peek']['hm'] == rb.HM_EXPECT['hm'], done
        assert done['state_errors'] == 1, done
        assert done['last_error'] == \
            'KeyboardInterrupt: restore interrupted', done

        # capture failures fail the save; the source keeps working
        for variant, why in (
                ('hsrc-badvalue', "state key 'last' is float, declared "
                                  "int"),
                ('hsrc-badtype', 'capture_state() returned str, not bytes'),
                ('hsrc-raise', 'KeyboardInterrupt: capture interrupted'),
                ('hsrc-closed', 'the hooks were released')):
            path = os.path.join(tmp, f'{variant}.mig')
            src, info = outgoing(variant, path)
            assert info['status'] == 'failed', (variant, info)
            desc = info.get('error-desc', '')
            assert why in desc and 'pyqemu-regblock hm ' in desc, \
                (variant, desc)
            done = src.finish()
            peek = json.loads(json.dumps(rb.HM_EXPECT))
            if variant == 'hsrc-badvalue':
                peek['hm'][3] = 0xf10a
            assert done['peek'] == peek, (variant, done)
            assert done['state_errors'] == int(variant != 'hsrc-closed'), \
                (variant, done)
            if variant != 'hsrc-closed':
                assert done['post'] == [4, None, 0xbeef], (variant, done)
    finally:
        for c in children:
            c.kill()
        shutil.rmtree(tmp, ignore_errors=True)


test_hook_state_migration.machine = True


def test_hook_state_model():
    """U280, pure Python: the declaration, capture and restore rules."""
    assert raises(TypeError, regblock.migrate_state)
    assert raises(TypeError, regblock.migrate_state, x=float)
    assert raises(TypeError, regblock.migrate_state, x=None)
    # unhashable or empty: still TypeError, at decoration
    assert raises(TypeError, regblock.migrate_state, x=[int])
    assert raises(TypeError, regblock.migrate_state, **{'': int})
    assert issubclass(regblock.HookStateError, ValueError)
    desc = regblock.descriptor(rb.HM_NODE, size=rb.HM_SIZE)
    hooks = regblock.RegisterHooks(desc)
    assert hooks.state_schema == (
        '{"hm_bad":{"last":"int"},"hm_cnt":{"n":"int"},'
        '"hm_sh":{"armed":"bool","last":"int","raw":"bytes","tag":"str"}}')

    def bad_decl(path):
        fn = regblock_bench_noop()
        fn.__pyqemu_migrate_state__ = {'k': float}
        return fn
    assert raises(UnsupportedHookError, regblock.RegisterHooks, desc,
                  resolver=bad_decl)
    # hand-set declarations: unhashable type, empty key, not a dict
    for decl in ({'k': [int]}, {'': int}, [('k', int)], {}):
        def hand(path, decl=decl):
            fn = regblock_bench_noop()
            fn.__pyqemu_migrate_state__ = decl
            return fn
        assert raises(UnsupportedHookError, regblock.RegisterHooks, desc,
                      resolver=hand), decl
    # no declaration: no schema, nothing to capture or restore
    plain = regblock.RegisterHooks(regblock.descriptor(rb.HK_NODE,
                                                       size=rb.HK_SIZE))
    assert plain.state_schema is None
    assert raises(regblock.HookStateError, plain.capture_state)
    assert raises(regblock.HookStateError, plain.restore_state, b'{}')

    empty = hooks.capture_state()
    assert empty == b'{"hm_bad":{},"hm_cnt":{},"hm_sh":{}}', empty
    hooks.hook_state('hm_cnt')['n'] = 7
    hooks.hook_state('hm_sh').update(last=1 << 70, armed=False, tag='é',
                                     raw=b'\x00\xff')
    hooks.hook_state('hm_und')['n'] = 9
    data = hooks.capture_state()
    again = regblock.RegisterHooks(desc)
    again.hook_state('hm_und')['n'] = 3
    again.restore_state(data)
    assert again.hook_state('hm_cnt') == {'n': 7}
    assert again.hook_state('hm_sh') == {'last': 1 << 70, 'armed': False,
                                         'tag': 'é', 'raw': b'\x00\xff'}
    # an undeclared hook gets a fresh state, as at reset
    assert again.hook_state('hm_und') == {}
    assert again.capture_state() == data

    # capture failures
    for hid, key, value in (('hm_cnt', 'n', True), ('hm_cnt', 'n', 1.0),
                            ('hm_sh', 'armed', 1), ('hm_sh', 'raw', 'x'),
                            ('hm_sh', 'tag', b'x'), ('hm_cnt', 'm', 1)):
        h = regblock.RegisterHooks(desc)
        h.hook_state(hid)[key] = value
        assert raises(regblock.HookStateError, h.capture_state), (hid, key)
    h = regblock.RegisterHooks(desc)
    h.hook_state('hm_sh')['raw'] = bytes(regblock.HOOK_STATE_MAX)
    assert raises(regblock.HookStateError, h.capture_state)

    # restore failures leave the state as it was
    def blob(**hooks_state):
        doc = {'hm_bad': {}, 'hm_cnt': {}, 'hm_sh': {}}
        doc.update(hooks_state)
        return json.dumps(doc).encode()
    for bad in ('text', b'\xff', b'not json', b'[]', b'{}',
                b'{"hm_bad":{},"hm_cnt":{},"hm_sh":{},"hm_sh":{}}',
                b'{"hm_bad":{},"hm_cnt":{"n":1,"n":2},"hm_sh":{}}',
                blob(hm_und={}), blob(hm_cnt=[]),
                blob(hm_cnt={'m': 1}), blob(hm_cnt={'n': True}),
                blob(hm_cnt={'n': 1.5}), blob(hm_sh={'armed': 0}),
                blob(hm_sh={'raw': 'zz'}), blob(hm_sh={'raw': 12}),
                blob(hm_sh={'tag': 5}), b'[' * 100000, b'{' * 1000000,
                b'{"hm_bad":{},"hm_cnt":{"n":[1]},"hm_sh":{}}',
                b' ' * (regblock.HOOK_STATE_MAX + 1)):
        again.restore_state(data)
        assert raises(regblock.HookStateError, again.restore_state, bad), \
            bad[:40]
        assert again.capture_state() == data, bad[:40]


def regblock_bench_noop():
    def noop(ctx):
        return None
    return noop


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
