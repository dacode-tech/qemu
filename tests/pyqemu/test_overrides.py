#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Overrides, hook validation and Python register hooks (pyqemu U23).
#
# pyqemu.overrides applies Override values to a MachineIR with a merge
# report, resolves DTS/SVD mismatches by explicit source selection,
# validates Hook values and dispatches register/field hooks over a
# register map (.agents/knowledge/patterns/machine-definition-schema.md
# sections 2.5, 4.3, 4.5; OC6-B, OC8, OC11).  The register maps come
# from the synthetic SVD fixture data/svd/rich.svd through pyqemu.svd.
# Pure Python: no QEMU, no extension, no network.
#
# Usage: test_overrides.py [unittest args]
# Importing pyqemu imports qemu.qmp; the vendored wheel under
# python/wheels is put on the path for it.

"""Overrides, hook validation and register hook dispatch (pyqemu U23)."""

import dataclasses
import hashlib
import os
import subprocess
import sys
import types
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
WHEEL = os.path.join(SRCDIR, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python'), WHEEL]

# pylint: disable=wrong-import-position,missing-function-docstring
from pyqemu import ir, overrides, svd  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    Access, BootSpec, BusNode, ClockNode, DeviceNode, DirectBoot, Field,
    Hook, InterruptController, IRQLink, IRQRef, LinkRef, MachineIR,
    MemoryNode, MMIOMapping, Override, Provenance, Register, SharedRAM,
    SourceMismatch, SourceSelection, ViewNode,
)
from pyqemu.overrides import (  # noqa: E402
    RegisterDispatcher, apply_overrides, validate_hooks,
)
from pyqemu.peripheral import (  # noqa: E402
    MEMTX_ACCESS_ERROR, MEMTX_DECODE_ERROR, MEMTX_ERROR, MEMTX_OK,
    PeripheralDecodeError,
)

DATA = os.path.join(os.path.dirname(os.path.realpath(__file__)),
                    'data', 'svd')
OVR = Provenance('override', 'board-test', 'test_overrides.py')
OVR2 = Provenance('override', 'board-test', 'test_overrides.py:second')


def load_rich():
    with open(os.path.join(DATA, 'rich.svd'), 'rb') as f:
        data = f.read()
    return svd.parse_svd(data, source_id='rich-svd',
                         catalog_sha256=hashlib.sha256(data).hexdigest(),
                         origin='rich.svd')


RICH = load_rich()


def device(periph, dev_id, impl='svd_stub', hooks=()):
    p = RICH.peripheral(periph)
    blk = dataclasses.replace(p.registers, peripheral=dev_id)
    return DeviceNode(dev_id, impl=impl, registers=blk,
                      mmio=(MMIOMapping(0, p.base, 0x100),),
                      props={'p': 1}, hooks=hooks, provenance=p.provenance)


def machine(*devices, ovr=(), hooks=()):
    return MachineIR('m', 'arm', devices=devices, overrides=ovr, hooks=hooks)


def ov(target, op, value=None, reason='test', prov=OVR):
    return Override(target, op, value, reason, prov)


def reg(m, dev, name):
    d = next(x for x in m.devices if x.id == dev)
    hits = [r for r in d.registers.registers
            if '.'.join(r.cluster_path + (r.name,)) == name]
    return hits[0] if hits else None


def base_machine(**kw):
    return machine(device('TIMER0', 'timer0'), device('UART0', 'uart0'), **kw)


class TestOverrideOps(unittest.TestCase):
    """replace, merge, delete and add on devices, registers and fields."""

    def setUp(self):
        self.m = base_machine()

    def test_replace_register(self):
        old = reg(self.m, 'timer0', 'CTRL')
        new = dataclasses.replace(old, reset=0x5, fields=())
        res = apply_overrides(self.m, (ov('timer0.registers.CTRL', 'replace',
                                          new, 'model quirk'),))
        got = reg(res.machine, 'timer0', 'CTRL')
        self.assertEqual((got.reset, got.fields), (0x5, ()))
        self.assertEqual(got.provenance, OVR)
        self.assertEqual(reg(self.m, 'timer0', 'CTRL'), old)  # input intact
        (e,) = res.report.entries
        self.assertEqual((e.op, e.kind, e.path, e.reason),
                         ('replace', 'register', 'timer0.registers.CTRL',
                          'model quirk'))
        self.assertEqual(e.prior, old)
        self.assertEqual(e.prior_source, 'svd')
        self.assertEqual(e.prior_provenance, old.provenance)
        self.assertEqual(e.provenance, OVR)
        self.assertEqual(e.result, got)

    def test_replace_device_and_type_check(self):
        d = DeviceNode('timer0', impl='unimp')
        res = apply_overrides(self.m, (ov('timer0', 'replace', d),))
        self.assertEqual(res.machine.devices[0].impl, 'unimp')
        with self.assertRaises(ir.OverrideError):
            apply_overrides(self.m, (ov('timer0', 'replace',
                                        reg(self.m, 'timer0', 'CTRL')),))
        with self.assertRaises(ir.OverrideError):   # rename onto uart0
            apply_overrides(self.m, (ov('timer0', 'replace',
                                        DeviceNode('uart0')),))

    def test_merge_register_and_field(self):
        res = apply_overrides(self.m, (
            ov('timer0.registers.STATUS', 'merge',
               {'reset': 0x3, 'access': 'rw'}),
            ov('timer0.CTRL.EN', 'merge', {'access': Access.RO}),
        ))
        st = reg(res.machine, 'timer0', 'STATUS')
        self.assertEqual((st.reset, st.access), (0x3, Access.RW))
        self.assertEqual(st.fields, reg(self.m, 'timer0', 'STATUS').fields)
        en = reg(res.machine, 'timer0', 'CTRL').fields[0]
        self.assertEqual((en.name, en.access, en.provenance),
                         ('EN', Access.RO, OVR))
        e0, e1 = res.report.entries
        self.assertEqual(e0.keys, ('reset', 'access'))
        self.assertEqual((e1.kind, e1.path), ('field', 'timer0.CTRL.EN'))
        # the imported field records no provenance: its register's counts
        self.assertIsNone(e1.prior.provenance)
        self.assertEqual(e1.prior_source, 'svd')
        self.assertEqual(e1.prior_provenance,
                         reg(self.m, 'timer0', 'CTRL').provenance)

    def test_merge_fields_keyed(self):
        f = Field('NEW', 16, 4, Access.RW)
        en = dataclasses.replace(reg(self.m, 'timer0', 'CTRL').fields[0],
                                 access=Access.RO)
        res = apply_overrides(self.m, (
            ov('timer0.registers.CTRL', 'merge', {'fields': (f, en)}),))
        names = [(x.name, x.access) for x in
                 reg(res.machine, 'timer0', 'CTRL').fields]
        self.assertEqual(names, [('EN', Access.RO), ('MODE', Access.RW),
                                 ('PRESC', Access.RW), ('NEW', Access.RW)])

    def test_merge_device_allowlist(self):
        res = apply_overrides(self.m, (ov('timer0', 'merge', {
            'props': {'q': 'x'},
            'mmio': (MMIOMapping(0, 0x5000_0000, 0x100),
                     MMIOMapping(1, 0x6000_0000)),
            'clock_in': {'clk': ir.ClockRef(clock='sysclk')},
            'irq_out': (ir.IRQOutput('irq', 0),),
        }),))
        d = res.machine.devices[0]
        self.assertEqual(dict(d.props), {'p': 1, 'q': 'x'})
        self.assertEqual([x.base for x in d.mmio], [0x5000_0000, 0x6000_0000])
        self.assertEqual(d.clock_in['clk'].clock, 'sysclk')
        self.assertEqual(d.irq_out, (ir.IRQOutput('irq', 0),))
        self.assertEqual(d.provenance, OVR)
        self.assertEqual(d.registers, self.m.devices[0].registers)

    def test_merge_rejects(self):
        bad = [
            ('timer0', {'id': 'x'}),                    # identity
            ('timer0', {'impl': 'unimp'}),              # not allowlisted
            ('timer0', {'registers': None}),
            ('timer0', {}),
            ('timer0', 5),
            ('timer0.registers.CTRL', {'name': 'X'}),   # identity
            ('timer0.registers.CTRL', {'offset': 4}),
            ('timer0.registers.CTRL', {'on_write': 'set'}),
            ('timer0.CTRL.EN', {'name': 'X'}),
            ('timer0.CTRL.EN', {'lsb': 3}),
        ]
        for target, value in bad:
            with self.subTest(target=target, value=value), \
                    self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (ov(target, 'merge', value),))
        # qemu:D42: a bad value of an OC8 device, register or field
        # key stays OverrideError (only the D38 targets are SchemaError)
        bad_values = [
            ('timer0', {'props': {'f': 1.5}}),          # non-scalar prop
            ('timer0', {'mmio': ('x',)}),
            ('timer0', {'clock_in': {'clk': 'sysclk'}}),
            ('timer0', {'irq_out': (1,)}),
            ('timer0.registers.CTRL', {'reset': -1}),
            ('timer0.registers.CTRL', {'access': 'bogus'}),
            ('timer0.registers.CTRL', {'fields': ('F',)}),
            ('timer0.CTRL.EN', {'access': 3}),
        ]
        for target, value in bad_values:
            with self.subTest(target=target, value=value), \
                    self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (ov(target, 'merge', value),))
        # a D38 device wiring value stays SchemaError
        for value in ({'clock_out': {'a': 1}}, {'clock_out': 'x'},
                      {'bus': 3}, {'bus_address': -1}):
            with self.subTest(value=value), \
                    self.assertRaises(ir.SchemaError):
                apply_overrides(self.m, (ov('timer0', 'merge', value),))

    def test_hash_in_created_ids(self):
        """qemu:D42: no created element id holds a '#' (addressable)."""
        ctrl = reg(self.m, 'timer0', 'CTRL')
        hook = Hook('h#1', 'construct', 'timer0', 'mod:fn', 'construct')
        bad = [
            ov('a#b', 'add', DeviceNode('a#b', impl='unimp')),
            ov('timer0', 'replace', dataclasses.replace(
                self.m.devices[0], id='t#0')),
            ov('timer0.registers.X#', 'add', dataclasses.replace(
                ctrl, name='X#', offset=0x70, fields=())),
            ov('timer0.registers.CTRL', 'replace', dataclasses.replace(
                ctrl, name='C#')),
            ov('timer0.CTRL.F#', 'add', Field('F#', 20, 1, Access.RW)),
            ov('timer0.CTRL', 'merge',
               {'fields': (Field('G#', 21, 1, Access.RW),)}),
            ov('timer0', 'add', hook),
            ov('timer0.registers.Y', 'add', dataclasses.replace(
                ctrl, name='Y', offset=0x74,
                fields=(Field('Z#', 0, 1, Access.RW),))),
        ]
        for o in bad:
            with self.subTest(target=o.target), \
                    self.assertRaises(ir.SchemaError) as cm:
                apply_overrides(self.m, (o,))
            self.assertIn('"#"', str(cm.exception))

    def test_delete(self):
        res = apply_overrides(self.m, (
            ov('timer0.registers.CNT', 'delete'),
            ov('timer0.STATUS.BUSY', 'delete'),
            ov('uart0', 'delete'),
        ))
        self.assertIsNone(reg(res.machine, 'timer0', 'CNT'))
        self.assertEqual([f.name for f in
                          reg(res.machine, 'timer0', 'STATUS').fields],
                         ['OVF'])
        self.assertEqual([d.id for d in res.machine.devices], ['timer0'])
        self.assertTrue(all(e.result is None for e in res.report.entries))
        for target in ('timer0.registers.NOPE', 'nope', 'timer0.CTRL.NOPE'):
            with self.subTest(target=target), \
                    self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (ov(target, 'delete'),))
        with self.assertRaises(ir.OverrideError):   # twice: now missing
            apply_overrides(self.m, (ov('uart0', 'delete'),
                                     ov('uart0', 'delete')))

    def test_add(self):
        r = Register('EXTRA', 0x34, 32, Access.RW, 0x7, 0xFFFFFFFF)
        f = Field('HI', 31, 1, Access.RW)
        d = DeviceNode('gpio0', impl='unimp')
        res = apply_overrides(self.m, (
            ov('timer0.registers.EXTRA', 'add', r),
            ov('timer0.EXTRA.HI', 'add', f),
            ov('gpio0', 'add', d),
        ))
        got = reg(res.machine, 'timer0', 'EXTRA')
        self.assertEqual((got.offset, got.reset, got.provenance),
                         (0x34, 7, OVR))
        self.assertEqual(got.fields[0].name, 'HI')
        regs = res.machine.devices[0].registers.registers
        self.assertEqual([x.offset for x in regs],
                         sorted(x.offset for x in regs))
        self.assertEqual(res.machine.devices[-1].id, 'gpio0')
        self.assertTrue(all(e.prior is None and e.prior_source is None
                            for e in res.report.entries))

    def test_add_nested_provenance(self):
        f = Field('LO', 0, 4, Access.RW, provenance=OVR2)
        r = Register('EXTRA', 0x34, 32, Access.RW, 0, 0xFFFFFFFF,
                     fields=(f,))
        dev = device('UART0', 'uart1', hooks=(
            Hook('k', 'construct', 'uart1', 'm:f', 'construct'),))
        res = apply_overrides(self.m, (
            ov('timer0.EXTRA', 'add', r),
            ov('timer0.EXTRA.HI', 'add', Field('HI', 31, 1, Access.RW)),
            ov('uart1', 'add', dev),
        ))
        got = reg(res.machine, 'timer0', 'EXTRA')
        self.assertEqual([x.provenance for x in (got,) + got.fields],
                         [OVR, OVR, OVR])
        new = res.machine.devices[-1]
        nested = [new, new.registers, *new.mmio, *new.hooks,
                  *new.registers.registers,
                  *(x for r_ in new.registers.registers for x in r_.fields)]
        self.assertGreater(len(nested), 4)
        self.assertTrue(all(x.provenance == OVR for x in nested))
        # the generated neighbours keep their imported provenance
        self.assertEqual(reg(res.machine, 'timer0', 'CTRL'),
                         reg(self.m, 'timer0', 'CTRL'))

    def test_add_refused(self):
        ctrl = reg(self.m, 'timer0', 'CTRL')
        bad = [
            ov('timer0.registers.CTRL', 'add', ctrl),           # exists
            ov('timer0.CTRL.EN', 'add', ctrl.fields[0]),        # exists
            ov('timer0', 'add', DeviceNode('timer0')),          # exists
            ov('x', 'add', DeviceNode('y')),                    # id != target
            ov('nope.registers.CTRL', 'add', ctrl),
            ov('timer0.registers.OTHER', 'add', ctrl),          # name
            ov('timer0.NOPE.F', 'add', Field('F', 0, 1, Access.RW)),
            ov('timer0.CFG.F', 'add', Field('F', 0, 1, Access.RW)),
            ov('timer0', 'add', {'not': 'an element'}),
        ]
        for o in bad:
            with self.subTest(target=o.target), \
                    self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (o,))

    def test_unresolved_and_ambiguous(self):
        for target in ('nope', 'timer0.registers.NOPE', 'timer0.CTRL.NOPE',
                       'timer0.NOPE.EN', 'timer0.memory.x'):
            with self.subTest(target=target), \
                    self.assertRaises(ir.OverrideError) as cm:
                apply_overrides(self.m, (ov(target, 'replace', None),))
            self.assertIn('does not resolve', str(cm.exception))
        # CFG is in CH[0] and CH[1]: a bare name is ambiguous
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(self.m, (ov('timer0.registers.CFG', 'delete'),))
        self.assertIn('ambiguous', str(cm.exception))
        res = apply_overrides(self.m, (
            ov('timer0.registers.CH[1].CFG', 'merge', {'reset': 1}),))
        self.assertEqual(reg(res.machine, 'timer0', 'CH[1].CFG').reset, 1)
        self.assertEqual(reg(res.machine, 'timer0', 'CH[0].CFG'),
                         reg(self.m, 'timer0', 'CH[0].CFG'))

    def test_ambiguous_register_named_registers(self):
        m = base_machine()
        blk = m.devices[0].registers
        weird = Register('registers', 0x60, 32, Access.RW, 0, 0xFFFFFFFF,
                         fields=(Field('CTRL', 0, 1, Access.RW),))
        dev = dataclasses.replace(m.devices[0], registers=dataclasses.replace(
            blk, registers=blk.registers + (weird,)))
        m = machine(dev)
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(m, (ov('timer0.registers.CTRL', 'delete'),))
        self.assertIn('ambiguous', str(cm.exception))

    def test_target_forms(self):
        cases = (
            ('timer0.CTRL', 'register', 'timer0.registers.CTRL'),
            ('timer0.registers.CTRL', 'register', 'timer0.registers.CTRL'),
            ('timer0.CH[0].CFG', 'register', 'timer0.registers.CH[0].CFG'),
            ('timer0.registers.CH[1].CFG', 'register',
             'timer0.registers.CH[1].CFG'),
            ('timer0.CTRL.EN', 'field', 'timer0.CTRL.EN'),
            ('timer0.registers.CTRL.EN', 'field', 'timer0.CTRL.EN'),
            ('timer0.CH[0].SUB.X', 'register',
             'timer0.registers.CH[0].SUB.X'),
        )
        for target, kind, path in cases:
            with self.subTest(target=target):
                res = apply_overrides(self.m, (ov(target, 'merge',
                                                  {'access': 'ro'}),))
                (e,) = res.report.entries
                self.assertEqual((e.kind, e.path), (kind, path))
        for target in ('timer0.CFG', 'timer0.registers.CFG'):
            with self.subTest(target=target), \
                    self.assertRaises(ir.OverrideError) as cm:
                apply_overrides(self.m, (ov(target, 'delete'),))
            self.assertIn('ambiguous', str(cm.exception))
        r = Register('EXTRA', 0x34, 32, Access.RW, 0, 0xFFFFFFFF)
        res = apply_overrides(self.m, (ov('timer0.EXTRA', 'add', r),))
        self.assertEqual(res.report.entries[0].path,
                         'timer0.registers.EXTRA')

    def test_merge_provenance(self):
        ctrl = reg(self.m, 'timer0', 'CTRL')
        en = dataclasses.replace(ctrl.fields[0], access=Access.RO)
        new = Field('NEW', 16, 4, Access.RW)
        res = apply_overrides(self.m, (
            ov('timer0.CTRL', 'merge', {'fields': (en, new)}),
            ov('timer0', 'merge', {'mmio': (MMIOMapping(1, 0x6000_0000),)}),
        ))
        got = {f.name: f.provenance for f in
               reg(res.machine, 'timer0', 'CTRL').fields}
        self.assertEqual(got, {'EN': OVR, 'MODE': None, 'PRESC': None,
                               'NEW': OVR})
        mmio = res.machine.devices[0].mmio
        self.assertEqual([m.provenance for m in mmio], [None, OVR])

    def test_bad_override_shape(self):
        bad = [ov('timer0', 'frob'), ov('', 'delete'),
               Override('timer0', 'delete', None, '', OVR),
               Override('timer0', 'delete', None, 'r', None)]
        for o in bad:
            with self.subTest(o=o), self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (o,))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(self.m, ('timer0',))
        with self.assertRaises(ir.OverrideError):   # delete with a value
            apply_overrides(self.m, (ov('timer0', 'delete', 1),))


class TestOrderAndReport(unittest.TestCase):
    """Tuple order, last-wins, MachineIR.overrides and immutability."""

    def test_order_last_wins(self):
        m = base_machine()
        res = apply_overrides(m, (
            ov('timer0.registers.CTRL', 'merge', {'reset': 1}, 'first'),
            ov('timer0.registers.CTRL', 'merge', {'reset': 2}, 'second',
               OVR2),
        ))
        self.assertEqual(reg(res.machine, 'timer0', 'CTRL').reset, 2)
        first, second = res.report.for_path('timer0.registers.CTRL')
        self.assertTrue(first.superseded)
        self.assertFalse(second.superseded)
        self.assertEqual(second.prior.reset, 1)
        self.assertEqual(second.prior_source, 'override')
        self.assertEqual(second.prior_provenance, OVR)
        self.assertEqual((second.reason, second.provenance),
                         ('second', OVR2))
        # order matters: delete then add works, add then delete leaves none
        r = Register('NEW', 0x34, 32, Access.RW, 0, 0xFFFFFFFF)
        res = apply_overrides(m, (ov('timer0.registers.NEW', 'add', r),
                                  ov('timer0.registers.NEW', 'delete')))
        self.assertIsNone(reg(res.machine, 'timer0', 'NEW'))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (ov('timer0.registers.NEW', 'delete'),
                                ov('timer0.registers.NEW', 'add', r)))

    def test_machine_overrides_then_extra(self):
        m = base_machine(ovr=(
            ov('timer0.registers.CTRL', 'merge', {'reset': 1}, 'in IR'),))
        res = apply_overrides(m, (
            ov('timer0.registers.CTRL', 'merge', {'reset': 9}, 'extra'),))
        self.assertEqual(reg(res.machine, 'timer0', 'CTRL').reset, 9)
        self.assertEqual([e.reason for e in res.report.entries],
                         ['in IR', 'extra'])
        self.assertEqual([e.index for e in res.report.entries], [0, 1])
        self.assertEqual(res.machine.overrides, ())
        self.assertEqual(len(m.overrides), 1)
        res = apply_overrides(m)
        self.assertEqual(reg(res.machine, 'timer0', 'CTRL').reset, 1)

    def test_generated_vs_override(self):
        m = base_machine()
        res = apply_overrides(m, (
            ov('timer0.registers.CTRL', 'merge', {'reset': 1}),))
        for r in res.machine.devices[0].registers.registers:
            want = 'override' if r.name == 'CTRL' and not r.cluster_path \
                else 'svd'
            self.assertEqual(r.provenance.source, want, r.name)
        self.assertEqual(res.machine.devices[1], m.devices[1])

    def test_result_frozen(self):
        res = apply_overrides(base_machine(), (
            ov('timer0', 'merge', {'props': {'q': 2}}),))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.machine.devices = ()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.report.entries[0].reason = 'x'
        self.assertIsInstance(res.machine.devices, tuple)
        self.assertIsInstance(res.machine.devices[0].props, ir.FrozenMap)
        self.assertIsInstance(res.report.entries, tuple)
        hash(res.report.entries[0].keys)

    def test_hook_attachment(self):
        h = Hook('h1', 'runtime', 'timer0.registers.CTRL', 'mod:fn', 'after')
        res = apply_overrides(base_machine(), (ov('timer0', 'add', h),))
        self.assertEqual(res.machine.devices[0].hooks[0].provenance, OVR)
        self.assertEqual(res.report.entries[0].kind, 'hook')
        with self.assertRaises(ir.OverrideError):   # duplicate id
            apply_overrides(res.machine, (ov('timer0', 'add', h),))
        with self.assertRaises(ir.OverrideError):   # outside its device
            apply_overrides(base_machine(), (ov('uart0', 'add', h),))


class TestHookDelete(unittest.TestCase):
    """D40 B: hook deletion and the hook cascade of a delete."""

    def mk(self, mhooks=None, dhooks=None, **kw):
        if dhooks is None:
            dhooks = (
                Hook('d1', 'construct', 'timer0.registers.CTRL', 'm:f',
                     'construct'),
                Hook('d2', 'runtime', 'timer0.CTRL.EN', 'm:f', 'after'),
                Hook('d3', 'construct', 'timer0', 'm:f', 'construct'),
                Hook('d4', 'runtime', 'timer0.STATUS', 'm:f', 'observe'),
            )
        if mhooks is None:
            mhooks = (
                Hook('m1', 'construct', 'timer0.CTRL', 'm:f', 'construct',
                     provenance=OVR2),
                Hook('m2', 'construct', 'timer0.CTRL.MODE', 'm:f',
                     'construct'),
                Hook('m3', 'construct', 'uart0', 'm:f', 'construct'),
                Hook('m4', 'construct', 'timer0.STATUS.BUSY', 'm:f',
                     'construct'),
            )
        return MachineIR('m', 'arm', devices=(
            device('TIMER0', 'timer0', hooks=dhooks),
            device('UART0', 'uart0')), hooks=mhooks, **kw)

    @staticmethod
    def ids(m):
        return ([h.id for h in m.hooks],
                {d.id: [h.id for h in d.hooks] for d in m.devices})

    def test_delete_hooks(self):
        m = self.mk()
        validate_hooks(m)
        res = apply_overrides(m, (ov('#m1', 'delete', reason='drop m1'),
                                  ov('timer0#d2', 'delete')))
        self.assertEqual(self.ids(res.machine), (
            ['m2', 'm3', 'm4'], {'timer0': ['d1', 'd3', 'd4'],
                                 'uart0': []}))
        e0, e1 = res.report.entries
        self.assertEqual((e0.op, e0.kind, e0.path, e0.target, e0.reason),
                         ('delete', 'hook', '#m1', '#m1', 'drop m1'))
        self.assertEqual((e0.prior, e0.result, e0.cascade),
                         (m.hooks[0], None, None))
        # a hook's own provenance, else its owning device's
        self.assertEqual((e0.prior_source, e0.prior_provenance),
                         ('override', OVR2))
        self.assertEqual((e1.path, e1.prior), ('timer0#d2',
                                               m.devices[0].hooks[1]))
        self.assertEqual(e1.prior_provenance, m.devices[0].provenance)
        self.assertEqual(e1.prior_source, 'svd')
        # a machine hook without provenance records none
        (e,) = apply_overrides(m, (ov('#m3', 'delete'),)).report.entries
        self.assertEqual((e.prior_source, e.prior_provenance), (None, None))
        validate_hooks(res.machine)
        self.assertEqual(m, self.mk())                  # input intact

    def test_delete_hook_refused(self):
        m = self.mk()
        bad = ['#nope', 'timer0#nope', 'nope#d1', '#d1', 'uart0#d1',
               'timer0#', '#', 'timer0#d1#x']
        for t in bad:
            with self.subTest(t=t), \
                    self.assertRaises(ir.OverrideError) as cm:
                apply_overrides(m, (ov(t, 'delete'),))
            self.assertNotIn('ambiguous', str(cm.exception))
        # an IR that repeats a hook id in one owner: ambiguous
        h = Hook('x', 'construct', 'timer0', 'm:f', 'construct')
        for mh, dh, t in (((h, h), (), '#x'), ((), (h, h), 'timer0#x')):
            with self.subTest(t=t), \
                    self.assertRaises(ir.OverrideError) as cm:
                apply_overrides(self.mk(mhooks=mh, dhooks=dh),
                                (ov(t, 'delete'),))
            self.assertIn('ambiguous', str(cm.exception))
        # a hook is deleted only: no replace or merge, no value
        hook = m.devices[0].hooks[0]
        for o in (ov('timer0#d1', 'replace', hook),
                  ov('timer0#d1', 'merge', {'mode': 'after'}),
                  ov('#m1', 'replace', hook)):
            with self.subTest(op=o.op), \
                    self.assertRaises(ir.OverrideError) as cm:
                apply_overrides(m, (o,))
            self.assertIn('can only be deleted', str(cm.exception))
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(m, (ov('timer0#d1', 'delete', 1),))
        self.assertIn('no value', str(cm.exception))
        with self.assertRaises(ir.OverrideError):    # twice: now missing
            apply_overrides(m, (ov('#m1', 'delete'), ov('#m1', 'delete')))

    def test_cascade_field(self):
        m = self.mk()
        res = apply_overrides(m, (ov('timer0.registers.CTRL.EN', 'delete',
                                     reason='no EN'),))
        self.assertEqual(self.ids(res.machine), (
            ['m1', 'm2', 'm3', 'm4'], {'timer0': ['d1', 'd3', 'd4'],
                                       'uart0': []}))
        main, hook = res.report.entries
        self.assertEqual((main.kind, main.path, main.cascade),
                         ('field', 'timer0.CTRL.EN', None))
        self.assertEqual((hook.index, hook.op, hook.kind, hook.path,
                          hook.target, hook.reason, hook.provenance,
                          hook.cascade, hook.result),
                         (0, 'delete', 'hook', 'timer0#d2',
                          'timer0.registers.CTRL.EN', 'no EN', OVR,
                          'timer0.CTRL.EN', None))
        self.assertEqual(hook.prior, m.devices[0].hooks[1])
        self.assertEqual(hook.prior_provenance, m.devices[0].provenance)
        validate_hooks(res.machine)

    def test_cascade_register(self):
        m = self.mk()
        res = apply_overrides(m, (ov('timer0.CTRL', 'delete'),))
        self.assertEqual(self.ids(res.machine), (
            ['m3', 'm4'], {'timer0': ['d3', 'd4'], 'uart0': []}))
        got = [(e.kind, e.path, e.cascade) for e in res.report.entries]
        c = 'timer0.registers.CTRL'
        self.assertEqual(got, [('register', c, None),
                               ('hook', '#m1', c), ('hook', '#m2', c),
                               ('hook', 'timer0#d1', c),
                               ('hook', 'timer0#d2', c)])
        self.assertEqual(res.report.entries[1].prior_provenance, OVR2)
        self.assertEqual(res.report.for_path('#m2')[0].prior_source, None)
        validate_hooks(res.machine)
        # an ambiguous hook target is deleted when any reading is gone
        amb = Hook('a', 'construct', 'timer0.registers.CFG', 'm:f',
                   'construct')
        res = apply_overrides(self.mk(mhooks=(amb,), dhooks=()),
                              (ov('timer0.CH[0].CFG', 'delete'),))
        self.assertEqual(res.machine.hooks, ())
        self.assertEqual(res.report.entries[1].cascade,
                         'timer0.registers.CH[0].CFG')
        # a delete that touches no hook adds no entry
        res = apply_overrides(m, (ov('timer0.CC0', 'delete'),))
        self.assertEqual(len(res.report.entries), 1)
        self.assertEqual(self.ids(res.machine), self.ids(m))

    def test_cascade_no_rebind(self):
        # a hook on Y must not move to CL.Y when Y goes: a bare name
        # matches a clustered register once no exact one is left
        m = self.mk(mhooks=(Hook('y', 'construct', 'timer0.Y', 'm:f',
                                 'construct'),), dhooks=())
        blk = m.devices[0].registers
        y = Register('Y', 0x60, 32, Access.RW, 0, 0xFFFFFFFF)
        cly = Register('Y', 0x64, 32, Access.RW, 0, 0xFFFFFFFF,
                       cluster_path=('CL',))
        dev = dataclasses.replace(m.devices[0], registers=dataclasses.replace(
            blk, registers=blk.registers + (y, cly)))
        m = dataclasses.replace(m, devices=(dev,) + m.devices[1:])
        (b,) = validate_hooks(m)
        self.assertEqual(b.path, 'timer0.registers.Y')
        res = apply_overrides(m, (ov('timer0.registers.Y', 'delete'),))
        self.assertEqual(res.machine.hooks, ())
        self.assertEqual(res.report.entries[1].path, '#y')
        # without the cascade the hook would now bind to CL.Y
        kept = dataclasses.replace(res.machine, hooks=m.hooks)
        (b,) = validate_hooks(kept)
        self.assertEqual(b.path, 'timer0.registers.CL.Y')

    def test_cascade_device_and_links(self):
        links = dict(
            irq_links=(ir.IRQLink(None, ir.IRQRef('timer0', 0),
                                  ir.IRQRef('uart0', 1)),),
            controllers=(ir.InterruptController('ic', 'timer0', 4),),
            buses=(ir.BusNode('i2c0', 'i2c', provider='timer0'),),
            memory=(ir.MemoryNode('a', 'alias', 0x1000, 0x100,
                                  alias_of='timer0'),),
        )
        m = self.mk(**links)
        uart = dataclasses.replace(m.devices[1], clock_in={
            'clk': ir.ClockRef(device='timer0', output='out')})
        m = dataclasses.replace(m, devices=(m.devices[0], uart))
        res = apply_overrides(m, (ov('timer0', 'delete'),))
        self.assertEqual(self.ids(res.machine), (['m3'], {'uart0': []}))
        got = [(e.kind, e.path, e.cascade) for e in res.report.entries]
        self.assertEqual(got, [('device', 'timer0', None)] + [
            ('hook', p, 'timer0') for p in (
                '#m1', '#m2', '#m4', 'timer0#d1', 'timer0#d2', 'timer0#d3',
                'timer0#d4')])
        self.assertEqual(res.report.entries[0].prior, m.devices[0])
        # links do not cascade: left for the validation pass
        for k, v in links.items():
            self.assertEqual(getattr(res.machine, k), v, k)
        self.assertEqual(res.machine.devices[0].clock_in['clk'].device,
                         'timer0')
        validate_hooks(res.machine)
        # every hook the device owns goes with it and is recorded, even
        # one whose (invalid) target lies outside it
        out = Hook('o', 'construct', 'uart0', 'm:f', 'construct')
        res = apply_overrides(self.mk(mhooks=(), dhooks=(out,)),
                              (ov('timer0', 'delete'),))
        self.assertEqual([(e.path, e.cascade) for e in res.report.entries],
                         [('timer0', None), ('timer0#o', 'timer0')])

    def test_cascade_order_and_supersede(self):
        m = self.mk()
        d2 = m.devices[0].hooks[1]
        # a cascaded hook added back is superseded, like any path
        res = apply_overrides(m, (ov('timer0.CTRL.EN', 'delete'),
                                  ov('timer0.CTRL.EN', 'add',
                                     Field('EN', 0, 1, Access.RW)),
                                  ov('timer0', 'add', d2)))
        self.assertEqual(self.ids(res.machine)[1]['timer0'],
                         ['d1', 'd3', 'd4', 'd2'])
        flags = [(e.path, e.superseded) for e in res.report.entries]
        self.assertEqual(flags, [('timer0.CTRL.EN', True),
                                 ('timer0#d2', True),
                                 ('timer0.CTRL.EN', False),
                                 ('timer0#d2', False)])
        # a hook path and a selection path of one form stay apart
        h = Hook('base', 'construct', 'uart0', 'm:f', 'construct')
        mm = SourceMismatch('uart0', 'base', {'dts': 1, 'svd': 2})
        res = apply_overrides(self.mk(mhooks=(), dhooks=()), (
            ov('uart0', 'replace', SourceSelection('base', 'dts')),
            ov('uart0', 'add', h), ov('uart0#base', 'delete')),
            mismatches=(mm,))
        got = [(e.kind, e.path, e.superseded) for e in res.report.entries]
        self.assertEqual(got, [('selection', 'uart0#base', False),
                               ('hook', 'uart0#base', True),
                               ('hook', 'uart0#base', False)])


DTS = Provenance('dts', 'board-dts', 'board.dts:/memory', '0' * 64)


def wired(devices=None, **kw):
    """A machine with every D38 machine-level section populated."""
    if devices is None:
        devices = (device('TIMER0', 'timer0'), device('UART0', 'uart0'))
    parts = dict(
        memory=(MemoryNode('flash', 'rom', 0x0800_0000, 0x10_0000,
                           provenance=DTS),
                MemoryNode('sys', 'container', 0x2000_0000, 0x10_0000),
                MemoryNode('sram', 'ram', 0, 0x2_0000, container='sys'),
                MemoryNode('boot', 'alias', 0, 0x10_0000, alias_of='flash')),
        clocks=(ClockNode('sysclk', 'source', hz=168_000_000),
                ClockNode('refclk', 'derived', source='sysclk',
                          period_mul=8)),
        buses=(BusNode('sysbus', 'sysbus'),
               BusNode('i2c0', 'i2c', provider='uart0', local_name='i2c')),
        controllers=(InterruptController('nvic', 'timer0', 96),),
        irq_links=(IRQLink('t0', IRQRef('timer0', 0), IRQRef('timer0', 3)),
                   IRQLink(None, IRQRef('uart0', 0), IRQRef('timer0', 4))),
    )
    parts.update(kw)
    return MachineIR('m', 'arm', devices=devices, **parts)


def by_id(m, section, ident):
    hits = [e for e in getattr(m, section) if e.id == ident]
    return hits[0] if hits else None


class TestMachineTargets(unittest.TestCase):
    """D38 B: memory, clock, bus, controller and IRQ link targets."""

    def setUp(self):
        self.m = wired()

    def test_paths_and_report(self):
        cases = (
            ('memory.flash', {'size': 0x20_0000}, 'memory', 'memory'),
            ('clocks.sysclk', {'hz': 1000}, 'clock', 'clocks'),
            ('buses.i2c0', {'local_name': 'i2c1'}, 'bus', 'buses'),
            ('controllers.nvic', {'num_lines': 32}, 'controller',
             'controllers'),
            ('irq_links.t0', {'target': IRQRef('timer0', 5)}, 'irq_link',
             'irq_links'),
        )
        for target, value, kind, section in cases:
            with self.subTest(target=target):
                ident = target.split('.', 1)[1]
                old = by_id(self.m, section, ident)
                res = apply_overrides(self.m, (ov(target, 'merge', value,
                                                  'board fix'),))
                (e,) = res.report.entries
                self.assertEqual((e.op, e.kind, e.path, e.target, e.keys,
                                  e.reason, e.provenance, e.cascade),
                                 ('merge', kind, target, target,
                                  tuple(value), 'board fix', OVR, None))
                got = by_id(res.machine, section, ident)
                self.assertEqual((e.prior, e.result), (old, got))
                self.assertEqual(got.provenance, OVR)
                for k, v in value.items():
                    self.assertEqual(getattr(got, k), v)
                # order kept, neighbours untouched, input intact
                self.assertEqual(
                    [x.id for x in getattr(res.machine, section)],
                    [x.id for x in getattr(self.m, section)])
                self.assertEqual(self.m, wired())
                self.assertEqual(res.machine.devices, self.m.devices)
        (e,) = apply_overrides(self.m, (ov('memory.flash', 'merge',
                                           {'read_only': True}),)
                               ).report.entries
        self.assertEqual((e.prior_source, e.prior_provenance), ('dts', DTS))
        (e,) = apply_overrides(self.m, (ov('clocks.sysclk', 'delete'),)
                               ).report.entries
        self.assertEqual((e.prior_source, e.prior_provenance, e.result),
                         (None, None, None))

    def test_merge_allowlists(self):
        res = apply_overrides(self.m, (
            ov('memory.sram', 'merge', {'base': 0x1000, 'size': 0x1000,
                                        'priority': -1, 'container': None,
                                        'read_only': True}),
            ov('memory.boot', 'merge', {'alias_of': 'timer0',
                                        'alias_offset': 0x10}),
            ov('memory.flash', 'merge', {'container': 'sys', 'base': 0}),
            ov('clocks.refclk', 'merge', {'period_mul': 0, 'period_div': 3}),
            ov('buses.i2c0', 'merge', {'provider': 'timer0'}),
            ov('controllers.nvic', 'merge', {'device': 'uart0',
                                             'line_names': ['a', 'b']}),
            ov('irq_links.t0', 'merge', {'source': IRQRef('uart0', 'tx',
                                                          'gpio')}),
        ))
        m = res.machine
        self.assertEqual(by_id(m, 'memory', 'sram'), MemoryNode(
            'sram', 'ram', 0x1000, 0x1000, priority=-1, read_only=True,
            provenance=OVR))
        self.assertEqual((by_id(m, 'memory', 'boot').alias_of,
                          by_id(m, 'memory', 'boot').alias_offset),
                         ('timer0', 0x10))
        self.assertEqual(by_id(m, 'clocks', 'refclk').period_div, 3)
        self.assertEqual(by_id(m, 'buses', 'i2c0').provider, 'timer0')
        self.assertEqual(by_id(m, 'controllers', 'nvic').line_names,
                         ('a', 'b'))
        self.assertEqual(by_id(m, 'irq_links', 't0').source,
                         IRQRef('uart0', 'tx', 'gpio'))
        # the anonymous link is kept, in place
        self.assertEqual(m.irq_links[1], self.m.irq_links[1])

    def test_merge_refused(self):
        bad = [
            ('memory.flash', {'id': 'x'}), ('memory.flash', {'kind': 'ram'}),
            ('memory.flash', {'owner': None}), ('memory.flash', {}),
            ('memory.flash', 5), ('memory.flash', {'bogus': 1}),
            ('clocks.sysclk', {'id': 'x'}), ('clocks.sysclk', {'kind': 'x'}),
            ('clocks.sysclk', {'provenance': OVR}),
            ('buses.i2c0', {'id': 'x'}), ('buses.i2c0', {'kind': 'spi'}),
            ('controllers.nvic', {'id': 'x'}),
            ('irq_links.t0', {'id': None}), ('irq_links.t0', {'x': 1}),
            ('timer0', {'enabled': False}),
        ]
        for target, value in bad:
            with self.subTest(target=target, value=value), \
                    self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (ov(target, 'merge', value),))

    def test_replace(self):
        new = ClockNode('sysclk', 'derived', source='refclk2')
        res = apply_overrides(self.m, (
            ov('memory.flash', 'replace',
               MemoryNode('flash2', 'ram', 0, 0x1000)),
            ov('clocks.sysclk', 'replace', new),
            ov('buses.i2c0', 'replace', BusNode('i2c0', 'sysbus')),
            ov('clocks.refclk2', 'add', ClockNode('refclk2', 'source',
                                                  hz=8)),
        ))
        m = res.machine
        self.assertEqual([x.id for x in m.memory],
                         ['flash2', 'sys', 'sram', 'boot'])
        self.assertEqual(m.clocks[0], dataclasses.replace(new,
                                                          provenance=OVR))
        self.assertEqual([e.path for e in res.report.entries],
                         ['memory.flash2', 'clocks.sysclk', 'buses.i2c0',
                          'clocks.refclk2'])
        self.assertEqual(res.report.entries[0].prior, self.m.memory[0])
        # boot is an alias of a flash that is gone: an untouched
        # reference is left for the validation pass
        self.assertEqual(m.memory[3].alias_of, 'flash')
        bad = [
            ov('memory.flash', 'replace', MemoryNode('sys', 'ram', 0, 1)),
            ov('memory.flash', 'replace', ClockNode('flash', 'source', 1)),
            ov('clocks.sysclk', 'replace', DeviceNode('sysclk')),
            ov('irq_links.t0', 'replace', IRQLink(
                None, IRQRef('timer0', 0), IRQRef('timer0', 1))),
            ov('controllers.nvic', 'replace',
               InterruptController('', 'timer0', 1)),
        ]
        for o in bad:
            with self.subTest(o=o), self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (o,))

    def test_add_and_delete(self):
        adds = (
            MemoryNode('ccm', 'ram', 0x1000_0000, 0x1_0000),
            ClockNode('lse', 'source', hz=32768),
            BusNode('spi0', 'ssi', provider='timer0', local_name='ssi'),
            InterruptController('exti', 'uart0', 16, ('l0',)),
            IRQLink('u0', IRQRef('uart0', 0), IRQRef('timer0', 7, 'gpio')),
        )
        sections = ('memory', 'clocks', 'buses', 'controllers', 'irq_links')
        res = apply_overrides(self.m, tuple(
            ov(f'{s}.{v.id}', 'add', v) for s, v in zip(sections, adds)))
        for s, v in zip(sections, adds):
            got = getattr(res.machine, s)
            self.assertEqual(got[-1], dataclasses.replace(v, provenance=OVR))
            self.assertEqual(got[:-1], getattr(self.m, s))
        self.assertEqual([(e.op, e.kind, e.path, e.prior) for e in
                          res.report.entries],
                         [('add', k, f'{s}.{v.id}', None) for s, v, k in
                          zip(sections, adds, ('memory', 'clock', 'bus',
                                               'controller', 'irq_link'))])
        res = apply_overrides(self.m, (
            ov('memory.boot', 'delete'), ov('clocks.refclk', 'delete'),
            ov('buses.i2c0', 'delete'), ov('controllers.nvic', 'delete'),
            ov('irq_links.t0', 'delete')))
        m = res.machine
        self.assertEqual(([x.id for x in m.memory], [x.id for x in m.clocks],
                          [x.id for x in m.buses], m.controllers,
                          m.irq_links),
                         (['flash', 'sys', 'sram'], ['sysclk'], ['sysbus'],
                          (), self.m.irq_links[1:]))
        self.assertTrue(all(e.result is None and e.cascade is None
                            for e in res.report.entries))
        # delete then add back the same id, in order
        res = apply_overrides(self.m, (
            ov('clocks.sysclk', 'delete'),
            ov('clocks.sysclk', 'add', ClockNode('sysclk', 'source', hz=1))))
        self.assertEqual([x.id for x in res.machine.clocks],
                         ['refclk', 'sysclk'])
        self.assertEqual([e.superseded for e in res.report.entries],
                         [True, False])
        bad = [
            ov('memory.flash', 'add', self.m.memory[0]),         # exists
            ov('memory.x', 'add', MemoryNode('y', 'ram', 0, 1)),  # target
            ov('clocks.ccm', 'add', adds[0]),                    # section
            ov('irq_links.None', 'add', self.m.irq_links[1]),     # anonymous
            ov('irq_links.None', 'add', IRQLink(
                None, IRQRef('uart0', 1), IRQRef('timer0', 2))),
            ov('memory.nope', 'delete'),
            ov('memory.flash', 'delete', 1),                     # value
        ]
        for o in bad:
            with self.subTest(o=o), self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (o,))
        with self.assertRaises(ir.OverrideError):               # twice
            apply_overrides(self.m, (ov('buses.i2c0', 'delete'),
                                     ov('buses.i2c0', 'delete')))
        # an anonymous link cannot be added, even with no other one
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(wired(irq_links=()), (ov(
                'irq_links.None', 'add', self.m.irq_links[1]),))
        self.assertIn('needs a non-empty id', str(cm.exception))
        self.assertIn('anonymous IRQ link', str(cm.exception))
        # other kinds: no mention of IRQ links
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(self.m, (ov('memory.', 'add',
                                        MemoryNode('', 'ram', 0, 1)),))
        self.assertIn('add of a memory needs a non-empty id',
                      str(cm.exception))
        self.assertNotIn('IRQ', str(cm.exception))

    def test_unresolved_and_ambiguous(self):
        for target in ('memory.nope', 'memory.', 'memory', 'clocks.flash',
                       'irq_links.None', 'irq_links.', 'nope.flash',
                       'firmware.x', 'props.x', 'hooks.x', 'ports.x'):
            for op, value in (('merge', {'size': 1}), ('delete', None)):
                with self.subTest(target=target, op=op), \
                        self.assertRaises(ir.OverrideError) as cm:
                    apply_overrides(self.m, (ov(target, op, value),))
                self.assertIn('does not resolve', str(cm.exception))
        # a device "clocks" with a register CTRL and a clock CTRL
        m = wired(devices=(device('TIMER0', 'clocks'),), clocks=(
            ClockNode('CTRL', 'source', hz=1),))
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(m, (ov('clocks.CTRL', 'delete'),))
        self.assertIn('ambiguous', str(cm.exception))
        self.assertIn("'clocks.registers.CTRL'", str(cm.exception))
        # the other readings still resolve
        res = apply_overrides(m, (ov('clocks.STATUS', 'merge', {'reset': 1}),
                                  ov('clocks', 'merge', {'props': {'a': 1}})))
        self.assertEqual([e.kind for e in res.report.entries],
                         ['register', 'device'])
        # a device whose id is a machine path
        m = wired(devices=(DeviceNode('memory.flash'),))
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(m, (ov('memory.flash', 'delete'),))
        self.assertIn('ambiguous', str(cm.exception))
        # duplicate ids in one section
        m = wired(clocks=(ClockNode('c', 'source', hz=1),) * 2)
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(m, (ov('clocks.c', 'delete'),))
        self.assertIn('ambiguous', str(cm.exception))

    def test_dotted_ids(self):
        m = wired(memory=(MemoryNode('bank.0', 'ram', 0, 0x1000),))
        res = apply_overrides(m, (ov('memory.bank.0', 'merge',
                                     {'size': 0x2000}),))
        self.assertEqual(res.report.entries[0].path, 'memory.bank.0')
        self.assertEqual(res.machine.memory[0].size, 0x2000)

    def test_schema_errors(self):
        bad = [
            ('memory.flash', 'merge', {'size': 0}),
            ('memory.flash', 'merge', {'base': -1}),
            ('memory.flash', 'merge', {'base': (1 << 64) - 0x10}),
            ('memory.flash', 'merge', {'priority': 1.5}),
            ('memory.flash', 'merge', {'alias_of': 'sys'}),     # not alias
            ('memory.boot', 'merge', {'alias_of': None}),
            ('memory.boot', 'merge', {'alias_offset': -1}),
            ('memory.flash', 'merge', {'read_only': 1}),
            ('memory.flash', 'replace',
             MemoryNode('flash', 'rom', 0, 1, owner='timer0')),
            ('memory.flash', 'replace', MemoryNode('flash', 'eeprom', 0, 1)),
            ('clocks.sysclk', 'merge', {'hz': 1 << 32}),
            ('clocks.sysclk', 'merge', {'hz': None}),
            ('clocks.sysclk', 'merge', {'hz': True}),
            ('clocks.sysclk', 'merge', {'source': 'refclk'}),
            ('clocks.refclk', 'merge', {'hz': 10}),
            ('clocks.refclk', 'merge', {'source': None}),
            ('clocks.refclk', 'merge', {'period_div': 0}),
            ('clocks.refclk', 'merge', {'period_mul': -1}),
            ('buses.sysbus', 'merge', {'provider': 'timer0'}),
            ('buses.i2c0', 'merge', {'provider': None}),
            ('buses.i2c0', 'merge', {'local_name': ''}),
            ('controllers.nvic', 'merge', {'num_lines': 0}),
            ('controllers.nvic', 'merge', {'line_names': (1,)}),
            ('controllers.nvic', 'merge', {'line_names': 'abc'}),
            ('irq_links.t0', 'merge', {'source': IRQRef('timer0', -1)}),
            ('irq_links.t0', 'merge', {'target': IRQRef('timer0', 0, 'x')}),
            ('irq_links.t0', 'merge', {'target': ('timer0', 0)}),
            ('timer0', 'merge', {'bus_address': -1}),
            ('timer0', 'merge', {'bus_address': 1 << 64}),
            # qemu:D43: a 32-bit address, on a bus
            ('timer0', 'merge', {'bus': 'i2c0', 'bus_address': 1 << 32}),
            ('timer0', 'merge', {'bus_address': 0x50}),
            ('timer0', 'merge', {'bus': 'sysbus', 'bus_address': 0x50}),
            # a provided bus names the provider's child bus
            ('buses.i2c0', 'merge', {'local_name': None}),
            ('buses.i2c9', 'add', BusNode('i2c9', 'i2c', provider='uart0')),
            ('timer0', 'merge', {'bus': 5}),
            ('timer0', 'merge', {'clock_out': {'out': 1}}),
            ('timer0', 'merge', {'clock_out': 'out'}),
            ('timer0', 'replace', DeviceNode('timer0', bus_address=True)),
            ('dev9', 'add', DeviceNode('dev9', bus='')),
            ('memory.ccm', 'add', MemoryNode('ccm', 'ram', 0, 0)),
            ('clocks.x', 'add', ClockNode('x', 'source')),
        ]
        for target, op, value in bad:
            with self.subTest(target=target, value=value), \
                    self.assertRaises(ir.SchemaError):
                apply_overrides(self.m, (ov(target, op, value),))

    def test_unknown_references(self):
        bad = [
            ov('memory.sram', 'merge', {'container': 'nope'}),
            ov('memory.boot', 'merge', {'alias_of': 'nope'}),
            ov('clocks.refclk', 'merge', {'source': 'nope'}),
            ov('buses.i2c0', 'merge', {'provider': 'nope'}),
            ov('controllers.nvic', 'merge', {'device': 'nope'}),
            ov('irq_links.t0', 'merge', {'source': IRQRef('nope', 0)}),
            ov('irq_links.t0', 'merge', {'target': IRQRef('nope', 0)}),
            ov('timer0', 'merge', {'bus': 'nope'}),
            ov('timer0', 'replace', DeviceNode('timer0', bus='nope')),
            ov('dev9', 'add', DeviceNode('dev9', bus='nope')),
            ov('irq_links.x', 'add', IRQLink('x', IRQRef('timer0', 0),
                                             IRQRef('ghost', 0))),
        ]
        for o in bad:
            with self.subTest(o=o), \
                    self.assertRaises(ir.UnknownReferenceError) as cm:
                apply_overrides(self.m, (ov('timer0', 'merge',
                                            {'props': {'z': 1}}), o))
            self.assertIn('does not resolve', str(cm.exception))
            self.assertTrue(cm.exception.at.startswith('overrides[1]'))
        # a reference to an element a later override deletes
        with self.assertRaises(ir.UnknownReferenceError):
            apply_overrides(self.m, (
                ov('clocks.x', 'add', ClockNode('x', 'derived',
                                                source='sysclk')),
                ov('clocks.sysclk', 'delete')))
        # resolved against the final machine: any order works
        res = apply_overrides(self.m, (
            ov('timer0', 'merge', {'bus': 'i2c1', 'bus_address': 0x50}),
            ov('memory.boot', 'merge', {'alias_of': 'ccm'}),
            ov('buses.i2c1', 'add', BusNode('i2c1', 'i2c',
                                            provider='timer0',
                                            local_name='i2c')),
            ov('memory.ccm', 'add', MemoryNode('ccm', 'ram', 0, 0x1000)),
        ))
        self.assertEqual(res.machine.devices[0].bus, 'i2c1')
        # references nobody touched stay the validation pass's (U279)
        res = apply_overrides(self.m, (ov('clocks.sysclk', 'delete'),
                                       ov('uart0', 'delete')))
        self.assertEqual(res.machine.clocks[0].source, 'sysclk')
        self.assertEqual(res.machine.buses[1].provider, 'uart0')
        m = wired(buses=(BusNode('b', 'i2c', provider='ghost'),),
                  devices=(device('TIMER0', 'timer0'), dataclasses.replace(
                      device('UART0', 'uart0'), bus='ghost')))
        apply_overrides(m, (ov('clocks.sysclk', 'merge', {'hz': 1}),
                            ov('timer0', 'merge', {'bus': 'b',
                                                   'bus_address': 1}),
                            ov('uart0', 'merge', {'props': {'a': 1}})))
        with self.assertRaises(ir.UnknownReferenceError):
            apply_overrides(m, (ov('uart0', 'merge', {'bus': 'ghost'}),))
        # a deleted element is not checked; a device id is a valid alias
        apply_overrides(self.m, (
            ov('memory.boot', 'merge', {'alias_of': 'nope'}),
            ov('memory.boot', 'delete')))
        apply_overrides(self.m, (
            ov('memory.boot', 'merge', {'alias_of': 'uart0'}),))

    def test_container_and_clock_rules(self):
        bad = [
            ov('memory.sram', 'merge', {'container': 'flash'}),    # a rom
            ov('memory.sys', 'merge', {'container': 'sys'}),       # self
            ov('clocks.refclk', 'merge', {'source': 'refclk'}),    # self
        ]
        for o in bad:
            with self.subTest(o=o), self.assertRaises(ir.SchemaError):
                apply_overrides(self.m, (o,))
        with self.assertRaises(ir.SchemaError) as cm:   # a 2-cycle
            apply_overrides(self.m, (
                ov('memory.c2', 'add', MemoryNode('c2', 'container', 0,
                                                  0x1000, container='sys')),
                ov('memory.sys', 'merge', {'container': 'c2'})))
        self.assertIn('cycle', str(cm.exception))
        with self.assertRaises(ir.SchemaError) as cm:
            apply_overrides(self.m, (
                ov('clocks.sysclk', 'replace', ClockNode(
                    'sysclk', 'derived', source='refclk')),))
        self.assertIn('cycle', str(cm.exception))

    def test_device_wiring(self):
        m = wired(devices=(dataclasses.replace(
            device('TIMER0', 'timer0'), clock_out={'out': 'a'}),
            device('UART0', 'uart0')))
        res = apply_overrides(m, (
            ov('timer0', 'merge', {'bus': 'i2c0', 'bus_address': 0x50,
                                   'clock_out': {'tick': 'b'}}),))
        d = res.machine.devices[0]
        self.assertEqual((d.bus, d.bus_address, dict(d.clock_out),
                          d.provenance),
                         ('i2c0', 0x50, {'out': 'a', 'tick': 'b'}, OVR))
        self.assertIsInstance(d.clock_out, ir.FrozenMap)
        (e,) = res.report.entries
        self.assertEqual((e.kind, e.path, e.keys),
                         ('device', 'timer0',
                          ('bus', 'bus_address', 'clock_out')))
        self.assertEqual(d.registers, m.devices[0].registers)
        # back on the system bus
        res = apply_overrides(res.machine, (
            ov('timer0', 'merge', {'bus': None, 'bus_address': None}),))
        self.assertEqual((res.machine.devices[0].bus,
                          res.machine.devices[0].bus_address), (None, None))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (ov('timer0.clock_out', 'merge', {'a': 'b'}),))

    def test_device_wiring_add_and_replace(self):
        new = DeviceNode('dev9', clock_out={'tick': 'out'}, bus='i2c1',
                         bus_address=0x50)
        rep = dataclasses.replace(device('TIMER0', 'timer0'),
                                  clock_out={'o': 'p'}, bus='i2c0',
                                  bus_address=0xffff_ffff)
        # i2c1 is added after the device that names it
        res = apply_overrides(self.m, (
            ov('dev9', 'add', new),
            ov('timer0', 'replace', rep),
            ov('buses.i2c1', 'add', BusNode('i2c1', 'i2c',
                                            provider='uart0',
                                            local_name='i2c')),
        ))
        devs = {d.id: d for d in res.machine.devices}
        self.assertEqual((devs['dev9'].bus, devs['dev9'].bus_address,
                          dict(devs['dev9'].clock_out),
                          devs['dev9'].provenance),
                         ('i2c1', 0x50, {'tick': 'out'}, OVR))
        self.assertEqual((devs['timer0'].bus, devs['timer0'].bus_address,
                          dict(devs['timer0'].clock_out),
                          devs['timer0'].provenance),
                         ('i2c0', 0xffff_ffff, {'o': 'p'}, OVR))
        self.assertEqual([(e.op, e.kind, e.path) for e in
                          res.report.entries],
                         [('add', 'device', 'dev9'),
                          ('replace', 'device', 'timer0'),
                          ('add', 'bus', 'buses.i2c1')])
        # on the system bus with no address
        res = apply_overrides(self.m, (
            ov('dev9', 'add', DeviceNode('dev9')),
            ov('timer0', 'replace', DeviceNode('timer0'))))
        self.assertEqual([(d.bus, d.bus_address) for d in
                          res.machine.devices if d.id in ('dev9', 'timer0')],
                         [(None, None), (None, None)])

    def test_hash_reserved_in_ids(self):
        # '#' separates hook paths: a machine-level id cannot hold one
        bad = [
            ov('memory.a#b', 'add', MemoryNode('a#b', 'ram', 0, 1)),
            ov('clocks.c#1', 'add', ClockNode('c#1', 'source', hz=1)),
            ov('buses.b#', 'add', BusNode('b#', 'sysbus')),
            ov('controllers.#n', 'add', InterruptController('#n', 'uart0',
                                                            1)),
            ov('irq_links.l#0', 'add', IRQLink('l#0', IRQRef('uart0', 0),
                                               IRQRef('timer0', 0))),
            ov('memory.flash', 'replace', MemoryNode('fl#sh', 'rom', 0, 1)),
            ov('clocks.sysclk', 'replace', ClockNode('s#', 'source', hz=1)),
        ]
        for o in bad:
            with self.subTest(o=o), self.assertRaises(ir.SchemaError) as cm:
                apply_overrides(self.m, (o,))
            self.assertIn('reserved for hook paths', str(cm.exception))

    def test_register_schema_error_stays(self):
        # pylint: disable-next=import-outside-toplevel
        from pyqemu import regblock
        dev = device('TIMER0', 'timer0')
        blk = dev.registers
        broken = dataclasses.replace(blk, registers=(dataclasses.replace(
            blk.registers[0], width=12),) + blk.registers[1:])
        m = wired(devices=(dataclasses.replace(dev, registers=broken),
                           device('UART0', 'uart0')))
        # a wiring merge does not validate (or change) the register block
        res = apply_overrides(m, (ov('timer0', 'merge', {'bus': 'i2c0'}),))
        self.assertEqual(res.machine.devices[0].registers, broken)
        with self.assertRaises(ir.RegisterSchemaError):
            regblock.descriptor(res.machine.devices[0])

    def test_mixed_with_device_overrides(self):
        dh = Hook('d1', 'construct', 'timer0.CTRL', 'm:f', 'construct')
        m = wired(devices=(device('TIMER0', 'timer0', hooks=(dh,)),
                           device('UART0', 'uart0')))
        res = apply_overrides(m, (
            ov('clocks.sysclk', 'merge', {'hz': 1}, 'first'),
            ov('timer0.CTRL', 'delete'),
            ov('timer0', 'merge', {'bus': 'i2c0'}),
            ov('clocks.sysclk', 'merge', {'hz': 2}, 'second', OVR2),
            ov('irq_links.t0', 'delete'),
        ))
        got = [(e.index, e.kind, e.path, e.superseded, e.cascade)
               for e in res.report.entries]
        self.assertEqual(got, [
            (0, 'clock', 'clocks.sysclk', True, None),
            (1, 'register', 'timer0.registers.CTRL', False, None),
            (1, 'hook', 'timer0#d1', False, 'timer0.registers.CTRL'),
            (2, 'device', 'timer0', False, None),
            (3, 'clock', 'clocks.sysclk', False, None),
            (4, 'irq_link', 'irq_links.t0', False, None)])
        last = res.report.for_path('clocks.sysclk')[1]
        self.assertEqual((last.prior.hz, last.prior_source,
                          last.prior_provenance, last.provenance),
                         (1, 'override', OVR, OVR2))
        self.assertEqual(res.machine.clocks[0].provenance, OVR2)
        # the controller of a deleted device is left (no cascade)
        res = apply_overrides(m, (ov('timer0', 'delete'),))
        self.assertEqual(res.machine.controllers, m.controllers)

    def test_frozen_and_immutable(self):
        snapshot = wired()
        res = apply_overrides(self.m, (
            ov('controllers.nvic', 'merge', {'line_names': ['a']}),
            ov('memory.ccm', 'add', MemoryNode('ccm', 'ram', 0, 0x1000)),
            ov('memory.flash', 'delete')))
        self.assertEqual(self.m, snapshot)
        for name in ('memory', 'buses', 'clocks', 'controllers',
                     'irq_links'):
            self.assertIsInstance(getattr(res.machine, name), tuple)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.machine.memory = ()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.machine.controllers[0].num_lines = 1
        hash(res.machine.controllers)
        self.assertEqual(res.machine.overrides, ())
        # two runs over one input give equal, independent results
        again = apply_overrides(self.m, (
            ov('controllers.nvic', 'merge', {'line_names': ['a']}),
            ov('memory.ccm', 'add', MemoryNode('ccm', 'ram', 0, 0x1000)),
            ov('memory.flash', 'delete')))
        self.assertEqual(again, res)


class TestNewTargets(unittest.TestCase):
    """D66/D68/D69/D70: views, shared memory, boot and device links."""

    def test_views_and_shared_memory_targets(self):
        m = wired(views=(ViewNode('s', 'system'), ViewNode('iso', None)),
                  shared_memory=(SharedRAM('ipc', 0x10000),))
        res = apply_overrides(m, (
            ov('views.s', 'merge', {'base': None, 'base_priority': 0}),
            ov('shared_memory.ipc', 'merge', {'size': 0x20000}),
        ))
        got = [(e.kind, e.path, e.op, e.keys) for e in res.report.entries]
        self.assertEqual(got, [
            ('view', 'views.s', 'merge', ('base', 'base_priority')),
            ('shared_ram', 'shared_memory.ipc', 'merge', ('size',))])
        v = by_id(res.machine, 'views', 's')
        self.assertEqual((v.base, v.base_priority, v.provenance),
                         (None, 0, OVR))
        r = by_id(res.machine, 'shared_memory', 'ipc')
        self.assertEqual((r.size, r.provenance), (0x20000, OVR))
        # add, replace, delete
        res = apply_overrides(m, (
            ov('views.ns', 'add', ViewNode('ns', 'system')),
            ov('shared_memory.ddr', 'add', SharedRAM('ddr', 0x1000)),
            ov('views.iso', 'replace', ViewNode('iso', 'system')),
            ov('shared_memory.ipc', 'delete'),
        ))
        self.assertEqual([x.id for x in res.machine.views],
                         ['s', 'iso', 'ns'])
        self.assertEqual([x.id for x in res.machine.shared_memory],
                         ['ddr'])
        self.assertEqual([(e.op, e.kind, e.path) for e in
                          res.report.entries],
                         [('add', 'view', 'views.ns'),
                          ('add', 'shared_ram', 'shared_memory.ddr'),
                          ('replace', 'view', 'views.iso'),
                          ('delete', 'shared_ram', 'shared_memory.ipc')])
        # identifiers, allowlists and schema rules
        for target, value in (
                ('views.s', {'id': 'x'}), ('views.s', {'kind': 'x'}),
                ('views.s', {'provenance': OVR}),
                ('shared_memory.ipc', {'id': 'x'}),
                ('shared_memory.ipc', {'size': 0}),
                ('shared_memory.ipc', {'size': 0x800}),
                ('shared_memory.ipc', {'size': True}),
                ('views.s', {'base': 'secure'}),
                ('views.s', {'base_priority': 1.5})):
            with self.subTest(target=target, value=value), \
                    self.assertRaises((ir.OverrideError, ir.SchemaError)):
                apply_overrides(m, (ov(target, 'merge', value),))
        with self.assertRaises(ir.SchemaError):
            apply_overrides(m, (ov('views.a#b', 'add',
                                   ViewNode('a#b', 'system')),))
        with self.assertRaises(ir.SchemaError):
            apply_overrides(m, (ov('shared_memory.a#b', 'add',
                                   SharedRAM('a#b', 0x1000)),))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (ov('views.s', 'add',
                                   ViewNode('s', 'system')),))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (ov('shared_memory.ipc', 'add',
                                   SharedRAM('ipc', 0x1000)),))
        # memory containers may name a view; aliases may name shared RAM
        mm = wired(views=(ViewNode('s', 'system'),),
                   shared_memory=(SharedRAM('ipc', 0x10000),))
        res = apply_overrides(mm, (
            ov('memory.sram', 'merge', {'container': 's'}),
            ov('memory.boot', 'merge', {'alias_of': 'ipc'}),
        ))
        self.assertEqual(by_id(res.machine, 'memory', 'sram').container,
                         's')
        self.assertEqual(by_id(res.machine, 'memory', 'boot').alias_of,
                         'ipc')
        with self.assertRaises(ir.UnknownReferenceError):
            apply_overrides(mm, (ov('memory.sram', 'merge',
                                    {'container': 'nope'}),))
        with self.assertRaises(ir.UnknownReferenceError):
            apply_overrides(mm, (ov('memory.boot', 'merge',
                                    {'alias_of': 'nope'}),))

    def test_device_links_override(self):
        m = wired(devices=(device('TIMER0', 'timer0'),),
                  views=(ViewNode('s', 'system'),),
                  shared_memory=(SharedRAM('ipc', 0x10000),))
        res = apply_overrides(m, (
            ov('timer0', 'merge', {'links': {
                'memory': 'view:s', 'dma': LinkRef(memory='ipc')}}),
        ))
        d = res.machine.devices[0]
        self.assertEqual(dict(d.links), {
            'memory': LinkRef(view='s'), 'dma': LinkRef(memory='ipc')})
        self.assertIsInstance(d.links, ir.FrozenMap)
        (e,) = res.report.entries
        self.assertEqual((e.kind, e.keys), ('device', ('links',)))
        self.assertEqual(d.provenance, OVR)
        # a None value deletes one link; a missing one is OverrideError
        res = apply_overrides(res.machine, (
            ov('timer0', 'merge', {'links': {'dma': None}}),))
        self.assertEqual(dict(res.machine.devices[0].links),
                         {'memory': LinkRef(view='s')})
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (ov('timer0', 'merge', {
                'links': {'missing': None}}),))
        # order-independent references: the view is added afterwards
        res = apply_overrides(m, (
            ov('timer0', 'merge', {'links': {'memory': LinkRef(view='s2')}}),
            ov('views.s2', 'add', ViewNode('s2', 'system')),
        ))
        self.assertEqual(res.machine.devices[0].links['memory'],
                         LinkRef(view='s2'))
        # bad values and missing targets
        for value in (
                {'memory': LinkRef()},
                {'memory': LinkRef(view='s', memory='sram')},
                {'memory': LinkRef(view='')},
                {'memory': 'memory:sram'},
                {'memory': 1},
                'x',
                {1: LinkRef(view='s')}):
            with self.subTest(value=value), \
                    self.assertRaises((ir.SchemaError, ir.OverrideError)):
                apply_overrides(m, (ov('timer0', 'merge',
                                        {'links': value}),))
        for ref in (LinkRef(view='nope'), LinkRef(memory='nope'),
                    LinkRef(device='nope')):
            with self.assertRaises(ir.UnknownReferenceError) as cm:
                apply_overrides(m, (ov('timer0', 'merge', {
                    'links': {'x': ref}}),))
            self.assertTrue(cm.exception.at.startswith('overrides[0]'))
        # add and replace normalize the sugar and check the one-field rule
        res = apply_overrides(m, (
            ov('d2', 'add', DeviceNode('d2', links={'v': 'view:s'})),
            ov('timer0', 'replace', dataclasses.replace(
                m.devices[0], links={'v': 'view:s'})),
        ))
        self.assertEqual(res.machine.devices[0].links['v'],
                         LinkRef(view='s'))
        self.assertEqual(res.machine.devices[1].links['v'],
                         LinkRef(view='s'))
        with self.assertRaises(ir.SchemaError):
            apply_overrides(m, (ov('d2', 'add', DeviceNode(
                'd2', links={'v': LinkRef()})),))
        # a CPU is not a Device link target (the board takes Device/Region)
        cpu = DeviceNode('cpu0', role='cpu', impl='qom',
                         qom_type='cortex-a7-arm-cpu')
        mc = wired(devices=(device('TIMER0', 'timer0'), cpu))
        with self.assertRaises(ir.SchemaError) as cm:
            apply_overrides(mc, (ov('timer0', 'merge', {
                'links': {'c': LinkRef(device='cpu0')}}),))
        self.assertIn('cannot target CPU', str(cm.exception))

    def test_boot_singleton_override(self):
        cpu = DeviceNode('cpu0', role='cpu', impl='qom',
                         qom_type='cortex-a7-arm-cpu')
        m = wired(devices=(device('TIMER0', 'timer0'), cpu),
                  views=(ViewNode('s', 'system'),))
        b = BootSpec('firmware', entry_cpu='cpu0')
        res = apply_overrides(m, (ov('boot', 'add', b),))
        (e,) = res.report.entries
        self.assertEqual((e.op, e.kind, e.path, e.target, e.result),
                         ('add', 'boot', 'boot', 'boot',
                          dataclasses.replace(b, provenance=OVR)))
        self.assertEqual(res.machine.boot.provenance, OVR)
        # merge, replace and delete
        res = apply_overrides(res.machine, (
            ov('boot', 'merge', {'mode': 'direct', 'direct':
                                 DirectBoot('kernel.bin')}),
        ))
        self.assertEqual(res.machine.boot.mode, 'direct')
        self.assertEqual(res.machine.boot.direct,
                         DirectBoot('kernel.bin'))
        (e,) = res.report.entries
        self.assertEqual((e.op, e.kind, e.keys),
                         ('merge', 'boot', ('mode', 'direct')))
        b2 = BootSpec('direct', entry_cpu='cpu0',
                      direct=DirectBoot('k', 'i', cmdline='console=ttyS0',
                                        secure_boot=True,
                                        psci_conduit='smc'))
        res = apply_overrides(m, (ov('boot', 'add', b2),
                                  ov('boot', 'replace', b2)))
        self.assertEqual([e.op for e in res.report.entries],
                         ['add', 'replace'])
        res = apply_overrides(res.machine, (ov('boot', 'delete'),))
        self.assertIsNone(res.machine.boot)
        self.assertEqual(res.report.entries[0].result, None)
        # add only when absent; replace/merge/delete need it
        with self.assertRaises(ir.OverrideError):
            apply_overrides(res.machine, (ov('boot', 'delete'),))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (ov('boot', 'merge', {'mode': 'direct'}),))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(dataclasses.replace(m, boot=b), (
                ov('boot', 'add', b),))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(dataclasses.replace(m, boot=b), (
                ov('boot', 'add', ViewNode('x', 'system')),))
        # allowlist and boot schema rules
        for value in ({'cmdline': 'x'}, {'id': 'x'}, {}):
            with self.assertRaises(ir.OverrideError):
                apply_overrides(dataclasses.replace(m, boot=b), (
                    ov('boot', 'merge', value),))
        for bad in (
                BootSpec('junk'),
                BootSpec('direct', entry_cpu='cpu0'),
                BootSpec('direct', direct=DirectBoot('k')),
                BootSpec('direct', entry_cpu='cpu0',
                         direct=DirectBoot('k', initrd='')),
                BootSpec('direct', entry_cpu='cpu0',
                         direct=DirectBoot('k', dtb='')),
                BootSpec('direct', entry_cpu='cpu0',
                         direct=DirectBoot('k', cmdline=1)),
                BootSpec('firmware', direct=DirectBoot('k')),
                BootSpec('firmware', entry_cpu=''),
                BootSpec('firmware', entry_cpu='timer0'),
                BootSpec('firmware', entry_cpu='cpu0', images=(
                    ir.FirmwareImage('x', 'raw', OVR),)),
                BootSpec('firmware', entry_cpu='cpu0', images=(
                    ir.FirmwareImage('x', 'elf', OVR, load_address=0),)),
                BootSpec('firmware', entry_cpu='cpu0', images=(
                    ir.FirmwareImage('x', 'elf', OVR, cpu='timer0'),))):
            with self.assertRaises((ir.SchemaError, ir.UnknownReferenceError)):
                apply_overrides(m, (ov('boot', 'add', bad),))
        # add, replace and merge stamp the BootSpec and its images alike
        img = ir.FirmwareImage('k.elf', 'elf', OVR2)
        bimg = BootSpec('firmware', entry_cpu='cpu0', images=(img,))
        res_i = apply_overrides(m, (ov('boot', 'add', bimg),))
        self.assertEqual((res_i.machine.boot.provenance,
                          res_i.machine.boot.images[0].provenance),
                         (OVR, OVR))
        res_m = apply_overrides(res_i.machine, (
            ov('boot', 'merge', {'images': (img,)}),))
        self.assertEqual(res_m.machine.boot.images[0].provenance, OVR)
        res_r = apply_overrides(res_i.machine, (
            ov('boot', 'replace', bimg),))
        self.assertEqual(res_r.machine.boot.images[0].provenance, OVR)
        # references of a touched boot are checked after the last override
        with self.assertRaises(ir.UnknownReferenceError):
            apply_overrides(m, (ov('boot', 'add', BootSpec(
                'firmware', entry_cpu='nope')),))
        with self.assertRaises(ir.UnknownReferenceError):
            apply_overrides(m, (ov('boot', 'add', BootSpec(
                'firmware', entry_cpu='cpu0', images=(
                    ir.FirmwareImage('x', 'elf', OVR, view='nope'),))),))
        # a device named boot makes the target ambiguous
        amb = wired(devices=(DeviceNode('boot', impl='unimp'),))
        with self.assertRaises(ir.OverrideError) as cm:
            apply_overrides(dataclasses.replace(amb, boot=b), (
                ov('boot', 'merge', {'mode': 'firmware'}),))
        self.assertIn('ambiguous', str(cm.exception))


class TestSourceSelection(unittest.TestCase):
    """OC8: a DTS/SVD mismatch needs an explicit source selection."""

    MM = SourceMismatch('uart0', 'base', {'dts': 0x4000_1000,
                                          'svd': 0x4000_1400},
                        at='board.dts:/soc/uart@40001000')

    def test_compat_reexport(self):
        # D40 B: the IR types, re-exported unchanged by pyqemu.overrides
        self.assertIs(overrides.SourceSelection, ir.SourceSelection)
        self.assertIs(overrides.SourceMismatch, ir.SourceMismatch)
        for name in ('SourceSelection', 'SourceMismatch'):
            self.assertIn(name, overrides.__all__)
            self.assertIn(name, ir.__all__)
        # a selection built through the old name resolves as before
        res = apply_overrides(base_machine(), (ov(
            'uart0', 'replace', overrides.SourceSelection('base', 'svd')),),
            mismatches=(overrides.SourceMismatch(
                'uart0', 'base', {'dts': 1, 'svd': 2}),))
        self.assertEqual(res.report.selections[0].value, 2)

    def test_explicit_selection(self):
        m = base_machine()
        for source, want in (('svd', 0x4000_1400), ('dts', 0x4000_1000)):
            res = apply_overrides(m, (ov('uart0', 'replace',
                                         SourceSelection('base', source)),),
                                  mismatches=(self.MM,))
            (sel,) = res.report.selections
            self.assertEqual((sel.source, sel.value), (source, want))
            (e,) = res.report.entries
            self.assertEqual((e.kind, e.result), ('selection', want))
            self.assertEqual(res.machine.devices, m.devices)
        res = apply_overrides(m, (ov('uart0', 'replace', SourceSelection(
            'base', 'override', 0x4000_2000)),), mismatches=(self.MM,))
        self.assertEqual(res.report.selections[0].value, 0x4000_2000)

    def test_two_selections_recorded(self):
        m = base_machine()
        first = ov('uart0', 'replace', SourceSelection('base', 'dts'),
                   'first guess')
        second = ov('uart0', 'replace', SourceSelection('base', 'svd'),
                    'checked the RM', OVR2)
        res = apply_overrides(m, (first, second), mismatches=(self.MM,))
        e0, e1 = res.report.entries
        self.assertEqual((e0.index, e0.reason, e0.result, e0.superseded),
                         (0, 'first guess', 0x4000_1000, True))
        self.assertEqual((e1.index, e1.reason, e1.result, e1.superseded),
                         (1, 'checked the RM', 0x4000_1400, False))
        self.assertEqual(e0.path, e1.path)
        (sel,) = res.report.selections
        self.assertEqual((sel.source, sel.value, sel.override),
                         ('svd', 0x4000_1400, second))
        # every selection is checked, not only the winner
        bad = ov('uart0', 'replace', SourceSelection('base', 'alias'))
        with self.assertRaises(ir.OverrideError):
            apply_overrides(m, (bad, second), mismatches=(self.MM,))
        with self.assertRaises(ir.ImportMismatchError):
            apply_overrides(m, (second,), mismatches=(self.MM, self.MM))

    def test_implicit_refused(self):
        m = base_machine()
        with self.assertRaises(ir.ImportMismatchError):
            apply_overrides(m, mismatches=(self.MM,))
        # an ordinary override on the same target is no tie-break
        with self.assertRaises(ir.ImportMismatchError) as cm:
            apply_overrides(m, (ov('uart0', 'merge', {'props': {'a': 1}}),),
                            mismatches=(self.MM,))
        self.assertEqual(cm.exception.at, self.MM.at)
        # a selection for another attribute does not cover it
        with self.assertRaises(ir.ImportMismatchError):
            apply_overrides(m, (ov('uart0', 'replace',
                                   SourceSelection('size', 'dts')),),
                            mismatches=(self.MM,))

    def test_bad_selection(self):
        for src in (None, '', 'newest'):
            with self.subTest(src=src), self.assertRaises(ir.OverrideError):
                SourceSelection('base', src)
        with self.assertRaises(ir.OverrideError):
            SourceSelection('base', 'override')        # no value
        with self.assertRaises(ir.OverrideError):
            SourceSelection('base', 'svd', 5)          # value not allowed
        m = base_machine()
        with self.assertRaises(ir.OverrideError):      # absent candidate
            apply_overrides(m, (ov('uart0', 'replace',
                                   SourceSelection('base', 'alias')),),
                            mismatches=(self.MM,))
        with self.assertRaises(ir.OverrideError):      # stale selection
            apply_overrides(m, (ov('uart0', 'replace',
                                   SourceSelection('base', 'svd')),))
        with self.assertRaises(ir.OverrideError):      # not a replace
            apply_overrides(m, (ov('uart0', 'merge',
                                   SourceSelection('base', 'svd')),),
                            mismatches=(self.MM,))
        with self.assertRaises(ir.ImportMismatchError):
            SourceMismatch('uart0', 'base', {'dts': 1})
        with self.assertRaises(ir.ImportMismatchError):
            SourceMismatch('uart0', 'base', {'dts': 1, 'newest': 2})


class TestHookValidation(unittest.TestCase):
    """validate_hooks: section 2.5 and OC6-B shapes."""

    def mk(self, *hooks, impl='svd_stub', mhooks=(), chooks=(),
           python=ir.PythonImpl('b.c:Counter')):
        return machine(device('TIMER0', 'timer0', impl=impl, hooks=hooks),
                       DeviceNode('counter0', impl='python', python=python,
                                  hooks=chooks),
                       hooks=mhooks)

    def test_accepted(self):
        hooks = (
            Hook('r1', 'runtime', 'timer0.registers.CTRL', 'm:f', 'replace'),
            Hook('r2', 'runtime', 'timer0.CTRL.EN', 'm.n:C.f', 'before',
                 {'k': 1, 'b': True, 's': 'x'}, OVR),
            Hook('r3', 'runtime', 'timer0.STATUS', 'm:f', 'observe'),
            Hook('c1', 'construct', 'timer0', 'm:f', 'construct'),
        )
        ch = (Hook('p1', 'runtime', 'counter0', 'b.c:Counter.write',
                   'replace'),)
        mh = (Hook('c2', 'construct', 'timer0.registers.STATUS', 'm:f',
                   'construct'),)
        b = validate_hooks(self.mk(*hooks, mhooks=mh, chooks=ch))
        got = {x.hook.id: (x.owner, x.device, x.kind, x.path, x.register,
                           x.field, x.method) for x in b}
        self.assertEqual(got, {
            'p1': ('counter0', 'counter0', 'device', 'counter0', None, None,
                   'write'),
            'c2': (None, 'timer0', 'register', 'timer0.registers.STATUS',
                   'STATUS', None, None),
            'r1': ('timer0', 'timer0', 'register', 'timer0.registers.CTRL',
                   'CTRL', None, None),
            'r2': ('timer0', 'timer0', 'field', 'timer0.CTRL.EN', 'CTRL',
                   'EN', None),
            'r3': ('timer0', 'timer0', 'register', 'timer0.registers.STATUS',
                   'STATUS', None, None),
            'c1': ('timer0', 'timer0', 'device', 'timer0', None, None, None),
        })
        validate_hooks(self.mk(Hook('q', 'runtime', 'timer0.registers.CTRL',
                                    'm:f', 'after'), impl='qom'))

    def test_unsupported(self):
        reg_t = 'timer0.registers.CTRL'
        bad = [
            Hook('x', 'boot', reg_t, 'm:f', 'replace'),
            Hook('x', 'runtime', reg_t, 'm:f', 'wrap'),
            Hook('x', 'runtime', reg_t, 'm:f', 'merge'),
            Hook('x', 'runtime', reg_t, 'not a path', 'replace'),
            Hook('x', 'runtime', reg_t, 'm:a.b.c', 'replace'),
            Hook('x', 'runtime', reg_t, 'm', 'replace'),
            Hook('x', 'runtime', reg_t, 'm:f', 'replace', {'f': 1.5}),
            Hook('x', 'runtime', reg_t, 'm:f', 'replace', {'l': (1,)}),
            Hook('x', 'runtime', 'timer0', 'm:C.write', 'replace'),
            Hook('', 'construct', 'timer0', 'm:f', 'construct'),
            # qemu:D43: one mode per phase
            Hook('x', 'construct', 'timer0', 'm:f', 'before'),
            Hook('x', 'construct', 'timer0', 'm:f', 'replace'),
            Hook('x', 'construct', 'timer0', 'm:f', 'after'),
            Hook('x', 'construct', 'timer0', 'm:f', 'observe'),
            Hook('x', 'construct', 'timer0', 'm:f', 'merge'),
            Hook('x', 'runtime', reg_t, 'm:f', 'construct'),
            Hook('x', 'runtime', reg_t, 'm:f', 'merge'),
        ]
        for h in bad:
            with self.subTest(h=h), \
                    self.assertRaises(ir.UnsupportedHookError):
                validate_hooks(self.mk(h))
        with self.assertRaises(ir.UnsupportedHookError):
            validate_hooks(self.mk(Hook('x', 'runtime', 'timer0', 'm:f',
                                        'replace', provenance='p')))

    def test_machine_runtime_hook_refused(self):
        for t in ('timer0.registers.CTRL', 'counter0'):
            h = Hook('m1', 'runtime', t, 'b.c:Counter.read', 'before')
            with self.subTest(t=t), \
                    self.assertRaises(ir.UnsupportedHookError) as cm:
                validate_hooks(self.mk(mhooks=(h,)))
            self.assertIn('construction-time only', str(cm.exception))

    def test_runtime_targets(self):
        r = Hook('x', 'runtime', 'timer0.registers.CTRL', 'm:f', 'replace')
        for impl in ('python', 'unimp', None):
            with self.subTest(impl=impl), \
                    self.assertRaises(ir.UnsupportedHookError):
                validate_hooks(self.mk(r, impl=impl))
        # construct-phase hooks are not bound by impl
        validate_hooks(self.mk(dataclasses.replace(r, phase='construct',
                                                   mode='construct'),
                               impl='python'))
        pb = [Hook('p', 'runtime', 'counter0', 'b.c:Counter.frob', 'after'),
              Hook('p', 'runtime', 'counter0', 'b.c:write', 'after'),
              Hook('p', 'runtime', 'counter0', 'b.c:Counter.read', 'merge')]
        for h in pb:
            with self.subTest(h=h), \
                    self.assertRaises(ir.UnsupportedHookError):
                validate_hooks(self.mk(chooks=(h,)))

    def test_python_class_ref(self):
        ok = Hook('p', 'runtime', 'counter0', 'b.c:Counter.read', 'after')
        (b,) = [x for x in validate_hooks(self.mk(chooks=(ok,)))
                if x.hook.id == 'p']
        self.assertEqual(b.method, 'read')
        for callable_ in ('b.c:Other.read', 'b.d:Counter.read'):
            h = dataclasses.replace(ok, callable=callable_)
            with self.subTest(c=callable_), \
                    self.assertRaises(ir.UnsupportedHookError):
                validate_hooks(self.mk(chooks=(h,)))
        with self.assertRaises(ir.UnsupportedHookError):
            validate_hooks(self.mk(chooks=(ok,), python=None))

    def test_targets(self):
        # an unresolved hook reference is UnknownReferenceError (2.7)
        for t in ('nope', 'timer0.registers.NOPE', 'timer0.registers.CFG',
                  'timer0.CTRL.NOPE'):
            with self.subTest(t=t), \
                    self.assertRaises(ir.UnknownReferenceError):
                validate_hooks(self.mk(Hook('x', 'construct', t, 'm:f',
                                            'construct')))
        with self.assertRaises(ir.UnknownReferenceError):   # other device
            validate_hooks(self.mk(Hook('x', 'construct', 'counter0', 'm:f',
                                        'construct')))
        h = Hook('x', 'construct', 'timer0', 'm:f', 'construct')
        with self.assertRaises(ir.DuplicateNameError):
            validate_hooks(self.mk(h, mhooks=(h,)))
        # an override target stays OverrideError
        with self.assertRaises(ir.OverrideError):
            apply_overrides(self.mk(), (ov('timer0.registers.NOPE',
                                           'delete'),))


# TIMER0 of rich.svd carries rules the default path cannot model
# (rw_once CNT, write_once KEY, the W1S/Z0C/W1T/read-set FLAGS fields):
# these overrides make the block native for the default-path tests.
FIX = (
    ov('timer0.CNT', 'merge', {'access': 'rw'}, 'model CNT as rw'),
    ov('timer0.KEY', 'merge', {'access': 'wo'}, 'model KEY as wo'),
    ov('timer0.FLAGS', 'delete', None, 'FLAGS needs hooks'),
)


def fixed(hooks=(), ovr=()):
    """TIMER0 from rich.svd with FIX and ``ovr`` applied."""
    m = machine(device('TIMER0', 'timer0', hooks=hooks), ovr=FIX + ovr)
    return apply_overrides(m).machine


def hand(*regs, hooks=(), endian='little'):
    """A hand-written svd_stub register block ``h``."""
    blk = ir.RegisterBlock('h-block', 'h', endian, 32, registers=regs)
    return machine(DeviceNode('h', impl='svd_stub', registers=blk,
                              hooks=hooks))


class Calls:
    """Per-test record of hook calls (no module global)."""

    def __init__(self):
        self.log = []


def hook_module(name, calls):
    """A throw-away module of hook callables recording into ``calls``."""
    mod = types.ModuleType(name)

    def tag(label, ret=None):
        def fn(ctx):
            calls.log.append((label, ctx.hook_id, ctx.is_write, ctx.value))
            return ret
        return fn

    mod.before = tag('before')
    mod.replace_read = tag('replace', 0x1234)
    mod.after_add = lambda ctx: (calls.log.append(('after', ctx.hook_id,
                                                   ctx.is_write, ctx.value))
                                 or ctx.value + 1)
    mod.observe = tag('observe', 'ignored')
    mod.field_replace = tag('field', 0x3)

    def count(ctx):
        ctx.state['n'] = ctx.state.get('n', 0) + 1
        return ctx.state['n']

    def boom(ctx):
        raise ValueError('bad hook')

    def decode(ctx):
        raise PeripheralDecodeError('nothing here')

    def exits(ctx):
        raise SystemExit(3)

    def bad_ret(ctx):
        return 'x'

    mod.count = count
    mod.boom = boom
    mod.decode = decode
    mod.exits = exits
    mod.bad_ret = bad_ret
    mod.never = tag('never')
    mod.one = tag('one', 1)
    mod.big = tag('big', 1 << 40)
    mod.neg = tag('neg', -1)
    mod.four = tag('four', 4)
    mod.true = tag('true', True)

    class Unprintable(Exception):
        def __str__(self):
            raise RuntimeError('no str for you')

    def unprintable(ctx):
        raise Unprintable()

    mod.unprintable = unprintable
    return mod


class TestDispatch(unittest.TestCase):
    """RegisterDispatcher over a register map generated from rich.svd."""

    def setUp(self):
        self.calls = Calls()
        self.modname = f'_pyqemu_u23_hooks_{id(self)}'
        sys.modules[self.modname] = hook_module(self.modname, self.calls)

    def tearDown(self):
        sys.modules.pop(self.modname, None)

    def hook(self, hid, target, fn, mode, phase='runtime'):
        return Hook(hid, phase, target, f'{self.modname}:{fn}', mode)

    def disp(self, *hooks, ovr=()):
        return RegisterDispatcher(fixed(hooks, ovr), 'timer0')

    def test_no_hook_fast_path(self):
        d = self.disp(self.hook('n', 'timer0.registers.CTRL', 'never',
                                'observe'))
        self.assertEqual(d.read(0x04, 4), overrides.AccessResult(1))
        self.assertEqual(d.write(0x10, 0xAB, 4).result, MEMTX_OK)
        self.assertEqual(d.read(0x10, 4).value, 0xAB)
        self.assertEqual(self.calls.log, [])
        d = self.disp()
        d.write(0x00, 0xFF, 4)
        self.assertEqual(d.read(0, 4).value, 0xFF)
        self.assertEqual(self.calls.log, [])

    def test_default_semantics(self):
        d = self.disp()
        self.assertEqual(d.read(0x0C, 2).value, 0xFFFF)     # CNT reset
        d.write(0x04, 0xFFFFFFFF, 4)                         # STATUS RO
        self.assertEqual(d.peek('STATUS'), 1)
        d.write(0x00, 0x12345678, 4)
        self.assertEqual(d.read(0x01, 1).value, 0x56)       # byte lane
        d.write(0x01, 0xAA, 1)
        self.assertEqual(d.peek('CTRL'), 0x1234AA78)
        self.assertEqual(d.read(0x08, 4).value, 0)           # INTCLR WO
        res = d.read(0x3C, 4)                                # hole (D3)
        self.assertEqual((res.value, res.result), (0, MEMTX_OK))
        self.assertEqual(res.diagnostic.code, 'REG-UNCOVERED')
        self.assertEqual(d.read(0, 3).result, MEMTX_ERROR)
        d.reset()
        self.assertEqual(d.peek('CTRL'), 0)

    def test_override_replaces_generated_register(self):
        ctrl = reg(base_machine(), 'timer0', 'CTRL')
        d = self.disp(ovr=(
            ov('timer0.registers.CTRL', 'merge', {'reset': 0x42}),
            ov('timer0.registers.EXTRA', 'add',
               Register('EXTRA', 0x34, 32, Access.RO, 0x77, 0xFFFFFFFF)),
        ))
        self.assertNotEqual(ctrl.reset, 0x42)
        self.assertEqual(d.read(0x00, 4).value, 0x42)
        self.assertEqual(d.read(0x34, 4).value, 0x77)
        d.write(0x34, 0, 4)
        self.assertEqual(d.peek('EXTRA'), 0x77)

    def test_order(self):
        t = 'timer0.registers.CTRL'
        d = self.disp(
            self.hook('o', t, 'observe', 'observe'),
            self.hook('a', t, 'after_add', 'after'),
            self.hook('r', t, 'replace_read', 'replace'),
            self.hook('b', t, 'before', 'before'),
        )
        res = d.read(0x00, 4)
        self.assertEqual(res, overrides.AccessResult(0x1235))
        self.assertEqual([x[0] for x in self.calls.log],
                         ['before', 'replace', 'after', 'observe'])
        self.assertEqual(self.calls.log[-1][3], 0x1235)
        # write: replace returns the value to store, after adjusts it
        self.calls.log.clear()
        self.assertEqual(d.write(0x00, 0x10, 4).result, MEMTX_OK)
        self.assertEqual(d.peek('CTRL'), 0x1235)
        self.assertEqual(self.calls.log[0], ('before', 'b', True, 0x10))
        self.assertEqual(self.calls.log[1], ('replace', 'r', True, 0x10))

    def test_field_hook(self):
        d = self.disp(self.hook('f', 'timer0.CTRL.MODE', 'field_replace',
                                'replace'))
        d.write(0x00, 0xFF01, 4)
        self.assertEqual(d.peek('CTRL'), 0xFF07)      # MODE bits [2:1] = 3
        self.assertEqual(self.calls.log, [('field', 'f', True, 0)])
        self.calls.log.clear()
        self.assertEqual(d.read(0x00, 4).value, 0xFF07)
        self.assertEqual(self.calls.log, [('field', 'f', False, 3)])

    def test_exception_boundary(self):
        t = 'timer0.registers.CTRL'
        cases = (('boom', 'ValueError', MEMTX_ERROR),
                 ('decode', 'PeripheralDecodeError', MEMTX_DECODE_ERROR),
                 ('exits', 'SystemExit', MEMTX_ERROR),
                 ('bad_ret', 'TypeError', MEMTX_ERROR))
        for fn, err, result in cases:
            with self.subTest(fn=fn):
                d = self.disp(self.hook('h', t, fn, 'replace'))
                for res in (d.read(0x00, 4), d.write(0x00, 1, 4)):
                    self.assertEqual((res.value, res.result), (0, result))
                    self.assertEqual(res.failure.hook_id, 'h')
                    self.assertEqual(res.failure.error, err)
                self.assertEqual(d.peek('CTRL'), 0)   # failed write
        d = self.disp(self.hook('h', t, 'boom', 'before'))
        self.assertEqual(d.read(0x00, 4).result, MEMTX_ERROR)
        self.assertEqual(d.read(0x04, 4).result, MEMTX_OK)

    def test_reentrancy_refused(self):
        holder = {}

        def reenter(ctx):
            holder['res'] = holder['d'].read(0x04, 4)

        sys.modules[self.modname].reenter = reenter
        d = self.disp(self.hook('r', 'timer0.registers.CTRL', 'reenter',
                                'before'))
        holder['d'] = d
        self.assertEqual(d.read(0x00, 4).result, MEMTX_OK)
        self.assertEqual(holder['res'].result, MEMTX_ACCESS_ERROR)

    def test_independent_instances(self):
        m = fixed((self.hook('c', 'timer0.registers.CTRL', 'count',
                             'replace'),))
        d1 = RegisterDispatcher(m, 'timer0')
        d2 = RegisterDispatcher(m, 'timer0')
        self.assertEqual([d1.read(0, 4).value for _ in range(3)], [1, 2, 3])
        self.assertEqual(d2.read(0, 4).value, 1)
        self.assertEqual((d1.hook_state('c'), d2.hook_state('c')),
                         ({'n': 3}, {'n': 1}))
        d1.write(0x10, 5, 4)
        self.assertEqual((d1.peek('CC0'), d2.peek('CC0')), (5, 0))

    def test_construct_and_unbound_hooks_not_dispatched(self):
        d = self.disp(self.hook('c', 'timer0.registers.CTRL', 'never',
                                'construct', phase='construct'))
        d.read(0, 4)
        d.write(0, 1, 4)
        self.assertEqual(self.calls.log, [])

    def test_resolution_at_registration(self):
        h = Hook('x', 'runtime', 'timer0.registers.CTRL',
                 f'{self.modname}:missing', 'replace')
        m = fixed((h,))
        with self.assertRaises(ir.UnsupportedHookError):
            RegisterDispatcher(m, 'timer0')
        seen = []
        RegisterDispatcher(m, 'timer0',
                           resolver=lambda p: seen.append(p) or (lambda c: 0))
        self.assertEqual(seen, [h.callable])
        two = (self.hook('a', 'timer0.registers.CTRL', 'never', 'replace'),
               self.hook('b', 'timer0.registers.CTRL', 'never', 'replace'))
        with self.assertRaises(ir.UnsupportedHookError):
            self.disp(*two)
        with self.assertRaises(ir.UnknownReferenceError):
            RegisterDispatcher(m, 'nope')
        with self.assertRaises(ir.UnknownReferenceError):   # no block
            RegisterDispatcher(machine(DeviceNode('x', impl='svd_stub')),
                               'x')

    def test_unprintable_exception(self):
        d = self.disp(self.hook('u', 'timer0.CTRL', 'unprintable',
                                'before'))
        res = d.read(0, 4)
        self.assertEqual(res.result, MEMTX_ERROR)
        self.assertEqual(res.failure.error, 'Unprintable')
        self.assertEqual(res.failure.message, '<unprintable Unprintable>')

    def test_bad_return_values(self):
        cases = (('timer0.CTRL', 'big'), ('timer0.CTRL', 'neg'),
                 ('timer0.CTRL', 'true'), ('timer0.CTRL.MODE', 'four'),
                 ('timer0.CTRL.EN', 'neg'))
        for target, fn in cases:
            for mode in ('replace', 'after'):
                with self.subTest(target=target, fn=fn, mode=mode):
                    d = self.disp(self.hook('h', target, fn, mode))
                    res = d.read(0, 4)
                    self.assertEqual((res.value, res.result),
                                     (0, MEMTX_ERROR))
                    self.assertIn(res.failure.error,
                                  ('ValueError', 'TypeError'))
                    d.write(0, 0, 4)
                    self.assertEqual(d.peek('CTRL'), 0)

    def test_after_failure_keeps_write(self):
        d = self.disp(self.hook('a', 'timer0.CTRL', 'boom', 'after'))
        res = d.write(0, 0x55, 4)
        self.assertEqual((res.result, res.failure.mode),
                         (MEMTX_ERROR, 'after'))
        self.assertEqual(d.peek('CTRL'), 0x55)

    def test_reset(self):
        d = self.disp(self.hook('c', 'timer0.CTRL', 'count', 'replace'))
        d.read(0, 4)
        d.read(0, 4)
        d.write(0x10, 9, 4)
        self.assertEqual(d.hook_state('c'), {'n': 2})
        d.reset()
        self.assertEqual(d.hook_state('c'), {})
        self.assertEqual(d.peek('CC0'), 0)
        self.assertEqual(d.read(0, 4).value, 1)
        # reset is ``reset`` masked to the width; reset_mask is not applied
        d = RegisterDispatcher(hand(Register('R', 0, 16, Access.RW,
                                             0x1FFFF, 0x000F)), 'h')
        self.assertEqual(d.peek('R'), 0xFFFF)

    def test_field_masks_win(self):
        # W1C register: RW field A, RO field B, W1S field C (hooked);
        # the uncovered bits 8-11 and 13-31 follow the register (W1C)
        r = Register('R', 0, 32, Access.RW, 0x0F0F, 0xFFFFFFFF,
                     on_write=ir.WriteAction.W1C, fields=(
                         Field('A', 0, 4, Access.RW),
                         Field('B', 4, 4, Access.RO),
                         Field('C', 12, 1, Access.RW,
                               on_write=ir.WriteAction.W1S)))
        # D40 B: C unhooked leaves R unmodelled, with a field diagnostic
        d = RegisterDispatcher(hand(r), 'h')
        (diag,) = d.diagnostics
        self.assertEqual((diag.severity, diag.code, diag.at),
                         ('warning', 'REG-UNMODELLED', 'h.R.C'))
        self.assertIn('one_to_set', diag.message)
        res = d.write(0, 0x0F35, 4)
        self.assertEqual((res.value, res.result, res.diagnostic.at),
                         (0, MEMTX_OK, 'h.registers.R'))
        h = self.hook('c', 'h.R.C', 'one', 'replace')
        d = RegisterDispatcher(hand(r, hooks=(h,)), 'h')
        self.assertEqual(d.diagnostics, ())
        self.assertEqual(d.write(0, 0x0F35, 4).result, MEMTX_OK)
        self.assertEqual(d.peek('R'), 0x1005)
        # RO register with a RW field: only the field is writable
        d = RegisterDispatcher(hand(Register(
            'R', 0, 32, Access.RO, 0, 0xFFFFFFFF,
            fields=(Field('F', 0, 8, Access.RW),))), 'h')
        d.write(0, 0xFFFF, 4)
        self.assertEqual(d.peek('R'), 0xFF)
        # field-level WO and RO
        d = RegisterDispatcher(hand(Register(
            'R', 0, 16, Access.RW, 0xABCD, 0xFFFF,
            fields=(Field('W', 0, 8, Access.WO),
                    Field('O', 8, 8, Access.RO)))), 'h')
        self.assertEqual(d.read(0, 2).value, 0xAB00)
        d.write(0, 0xFFFF, 2)
        self.assertEqual(d.peek('R'), 0xABFF)
        # a W1C register with no fields
        d = RegisterDispatcher(hand(Register(
            'R', 0, 8, Access.RW, 0xF0, 0xFF,
            on_write=ir.WriteAction.W1C)), 'h')
        d.write(0, 0x30, 1)
        self.assertEqual(d.peek('R'), 0xC0)

    def test_clear_on_read(self):
        # a clear-on-read field inside a normal register
        d = RegisterDispatcher(hand(Register(
            'R', 0, 32, Access.RW, 0x0301, 0xFFFFFFFF,
            fields=(Field('S', 0, 1, Access.RW,
                          on_read=ir.ReadAction.CLEAR),))), 'h')
        self.assertEqual(d.read(0, 4).value, 0x0301)
        self.assertEqual(d.peek('R'), 0x0300)
        # only the read lane clears (QEMU cor & re)
        d = RegisterDispatcher(hand(Register(
            'R', 0, 32, Access.RW, 0xFFFF, 0xFFFFFFFF,
            on_read=ir.ReadAction.CLEAR)), 'h')
        self.assertEqual(d.read(0, 1).value, 0xFF)
        self.assertEqual(d.peek('R'), 0xFF00)
        self.assertEqual(d.read(1, 1).value, 0xFF)
        self.assertEqual(d.peek('R'), 0)
        # the generated STATUS.OVF is clear-on-read
        d = self.disp()
        self.assertEqual(d.read(0x04, 4).value, 1)
        self.assertEqual(d.read(0x04, 4).value, 0)

    def test_non_native_rules(self):
        # D40 B: one diagnostic per register/field, the rest usable
        raw = machine(device('TIMER0', 'timer0'))
        d = RegisterDispatcher(raw, 'timer0')
        self.assertEqual([(x.code, x.at) for x in d.diagnostics], [
            ('REG-UNMODELLED', 'timer0.registers.CNT'),
            ('REG-UNMODELLED', 'timer0.FLAGS.A'),
            ('REG-UNMODELLED', 'timer0.FLAGS.B'),
            ('REG-UNMODELLED', 'timer0.FLAGS.C'),
            ('REG-UNMODELLED', 'timer0.FLAGS.D'),
            ('REG-UNMODELLED', 'timer0.registers.KEY')])
        self.assertTrue(all(x.severity == 'warning' for x in d.diagnostics))
        self.assertIn('rw_once', d.diagnostics[0].message)
        self.assertIn('zero_to_clear', d.diagnostics[2].message)
        self.assertIn('read action set', d.diagnostics[3].message)
        # the modelled registers behave as in the fixed block
        ref = self.disp()
        for op in ((0x00, 0x12345678), (0x04, 0xFFFFFFFF), (0x10, 0xAB)):
            self.assertEqual(d.write(op[0], op[1], 4), ref.write(*op, 4))
        for off in (0x00, 0x04, 0x04, 0x08, 0x10, 0x40, 0x3C):
            self.assertEqual(d.read(off, 4), ref.read(off, 4), hex(off))
        # an unmodelled one reads 0, ignores the write, stores nothing
        for off, path in ((0x0C, 'timer0.registers.CNT'),
                          (0x28, 'timer0.registers.FLAGS'),
                          (0x31, 'timer0.registers.KEY')):
            for res in (d.read(off, 1), d.write(off, 0xFF, 1)):
                self.assertEqual((res.value, res.result, res.failure),
                                 (0, MEMTX_OK, None))
                self.assertEqual((res.diagnostic.code, res.diagnostic.at),
                                 ('REG-UNMODELLED', path))
            with self.assertRaises(KeyError):
                d.peek(path.rsplit('.', 1)[1])
        self.assertIn('timer0.FLAGS.D', d.read(0x28, 4).diagnostic.message)
        self.assertEqual(d.read(0x29, 2).value, 0)
        # an override that fixes the rule makes the register modelled
        no_flags = apply_overrides(raw, FIX[:2]).machine
        d = RegisterDispatcher(no_flags, 'timer0')
        self.assertEqual({x.at.rsplit('.', 1)[0] for x in d.diagnostics},
                         {'timer0.FLAGS'})
        self.assertEqual(d.read(0x0C, 2).value, 0xFFFF)
        # a field replace hook covers only its field: FLAGS stays
        # unmodelled, its hooks are not bound (nor imported) nor run
        hooks = (self.hook('a', 'timer0.FLAGS.A', 'one', 'replace'),
                 self.hook('o', 'timer0.FLAGS', 'never', 'observe'),
                 self.hook('c', 'timer0.CTRL', 'count', 'replace'))
        m = apply_overrides(machine(device('TIMER0', 'timer0', hooks=hooks)),
                            FIX[:2]).machine
        seen = []
        d = RegisterDispatcher(m, 'timer0', resolver=lambda p: seen.append(
            p) or overrides.import_callable(p))
        self.assertEqual(seen, [hooks[2].callable])
        self.assertEqual([(x.code, x.at) for x in d.diagnostics], [
            ('REG-UNMODELLED', 'timer0.FLAGS.B'),
            ('REG-UNMODELLED', 'timer0.FLAGS.C'),
            ('REG-UNMODELLED', 'timer0.FLAGS.D'),
            ('REG-HOOK-UNBOUND', 'timer0.FLAGS.A'),
            ('REG-HOOK-UNBOUND', 'timer0.registers.FLAGS')])
        self.assertEqual(d.read(0x28, 4).diagnostic.code, 'REG-UNMODELLED')
        d.write(0x28, 1, 4)
        self.assertEqual(self.calls.log, [])
        with self.assertRaises(KeyError):
            d.hook_state('a')
        self.assertEqual([d.read(0, 4).value for _ in range(2)], [1, 2])
        # register replace hooks cover CNT, KEY and FLAGS entirely
        hooks = tuple(self.hook(n, f'timer0.{n}', 'one', 'replace')
                      for n in ('CNT', 'KEY', 'FLAGS'))
        d = RegisterDispatcher(machine(device('TIMER0', 'timer0',
                                              hooks=hooks)), 'timer0')
        self.assertEqual(d.diagnostics, ())
        self.assertEqual(d.read(0x28, 4).value, 1)
        d.write(0x30, 0xDEAD, 4)
        self.assertEqual(d.peek('KEY'), 1)

    def test_register_rules(self):
        # the shared rule set of the C block (U257): the same split
        blk = ir.RegisterBlock('h-block', 'h', 'little', 32, registers=(
            Register('B', 0x4, 32, Access.WRITE_ONCE, 0, 0xFFFFFFFF),
            Register('A', 0x0, 32, Access.RW, 5, 0xFFFFFFFF),
            Register('C', 0x8, 16, Access.RW, 0, 0xFFFF, fields=(
                Field('X', 0, 4, Access.RW),
                Field('Y', 4, 1, Access.RW,
                      on_read=ir.ReadAction.MODIFY)))))
        rules = overrides.register_rules(blk)
        self.assertEqual([m.name for m in rules.masks], ['A'])
        self.assertEqual(rules.unmodelled, ('h.registers.B',
                                            'h.registers.C'))
        self.assertEqual([(x.code, x.at) for x in rules.diagnostics], [
            ('REG-UNMODELLED', 'h.registers.B'),
            ('REG-UNMODELLED', 'h.C.Y')])
        self.assertEqual(overrides.register_masks(blk), rules.masks)
        # the uncovered bits of C (5-15) are native: only Y counts
        self.assertIn('read action modify', rules.diagnostics[1].message)
        # a replace hook key covers Y; B stays unmodelled
        rules = overrides.register_rules(blk, replaced=frozenset(
            {('C', 'Y')}))
        self.assertEqual([m.name for m in rules.masks], ['A', 'C'])
        self.assertEqual(rules.unmodelled, ('h.registers.B',))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            rules.masks = ()
        # an overlap still fails the whole block, non-native or not
        bad = dataclasses.replace(blk, registers=blk.registers + (
            Register('D', 0x6, 32, Access.RW_ONCE, 0, 0xFFFFFFFF),))
        with self.assertRaises(ir.RegisterConflictError):
            overrides.register_rules(bad)
        with self.assertRaises(ir.RegisterConflictError):
            RegisterDispatcher(hand(*bad.registers), 'h')

    def test_overlap_refused(self):
        r = Register('OVL', 0x02, 32, Access.RW, 0, 0xFFFFFFFF)
        m = fixed(ovr=(ov('timer0.registers.OVL', 'add', r),))
        with self.assertRaises(ir.RegisterConflictError):
            RegisterDispatcher(m, 'timer0')
        # unsorted but disjoint registers are no conflict
        regs = (Register('B', 0x8, 32, Access.RW, 2, 0xFFFFFFFF),
                Register('A', 0x0, 32, Access.RW, 1, 0xFFFFFFFF),
                Register('C', 0x4, 16, Access.RW, 3, 0xFFFF))
        d = RegisterDispatcher(hand(*regs), 'h')
        self.assertEqual([d.read(o, 4).value for o in (0, 8)], [1, 2])
        self.assertEqual(d.read(4, 2).value, 3)
        with self.assertRaises(ir.RegisterConflictError):
            RegisterDispatcher(hand(*regs, Register(
                'D', 0x6, 16, Access.RW, 0, 0xFFFF), Register(
                'E', 0x5, 8, Access.RW, 0, 0xFF)), 'h')


class TestModule(unittest.TestCase):
    """Import hygiene and no mutable module state."""

    def test_import_is_clean(self):
        code = ('import sys, pyqemu.overrides; '
                'bad = [m for m in sys.modules if m in ("pyqemu.board", '
                '"pyqemu.qemu") or m.startswith("qemu._qemu")]; '
                'print(bad)')
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            [SRCDIR, os.path.join(SRCDIR, 'python'), WHEEL]))
        out = subprocess.run([sys.executable, '-B', '-c', code], env=env,
                             capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), '[]')

    def test_no_mutable_globals(self):
        for name, v in vars(overrides).items():
            if name.startswith('__'):
                continue
            self.assertNotIsInstance(v, (list, dict, set, bytearray), name)


if __name__ == '__main__':
    unittest.main()
