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
    Access, DeviceNode, Field, Hook, MachineIR, MMIOMapping, Override,
    Provenance, Register,
)
from pyqemu.overrides import (  # noqa: E402
    RegisterDispatcher, SourceMismatch, SourceSelection, apply_overrides,
    validate_hooks,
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
            ('timer0', {'props': {'f': 1.5}}),          # non-scalar prop
            ('timer0', {'mmio': ('x',)}),
            ('timer0.registers.CTRL', {'name': 'X'}),   # identity
            ('timer0.registers.CTRL', {'offset': 4}),
            ('timer0.registers.CTRL', {'on_write': 'set'}),
            ('timer0.registers.CTRL', {'reset': -1}),
            ('timer0.registers.CTRL', {'access': 'bogus'}),
            ('timer0.CTRL.EN', {'name': 'X'}),
            ('timer0.CTRL.EN', {'lsb': 3}),
        ]
        for target, value in bad:
            with self.subTest(target=target, value=value), \
                    self.assertRaises(ir.OverrideError):
                apply_overrides(self.m, (ov(target, 'merge', value),))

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
            Hook('k', 'construct', 'uart1', 'm:f', 'merge'),))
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


class TestSourceSelection(unittest.TestCase):
    """OC8: a DTS/SVD mismatch needs an explicit source selection."""

    MM = SourceMismatch('uart0', 'base', {'dts': 0x4000_1000,
                                          'svd': 0x4000_1400},
                        at='board.dts:/soc/uart@40001000')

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
            Hook('c1', 'construct', 'timer0', 'm:f', 'merge'),
        )
        ch = (Hook('p1', 'runtime', 'counter0', 'b.c:Counter.write',
                   'replace'),)
        mh = (Hook('c2', 'construct', 'timer0.registers.STATUS', 'm:f',
                   'observe'),)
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
            Hook('', 'construct', 'timer0', 'm:f', 'replace'),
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
        validate_hooks(self.mk(dataclasses.replace(r, phase='construct'),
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
                                            'replace')))
        with self.assertRaises(ir.UnknownReferenceError):   # other device
            validate_hooks(self.mk(Hook('x', 'construct', 'counter0', 'm:f',
                                        'replace')))
        h = Hook('x', 'construct', 'timer0', 'm:f', 'replace')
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
                                'replace', phase='construct'))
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
        with self.assertRaises(ir.RegisterSchemaError) as cm:
            RegisterDispatcher(hand(r), 'h')
        self.assertEqual(cm.exception.at, 'h.R.C')
        self.assertIn('one_to_set', str(cm.exception))
        h = self.hook('c', 'h.R.C', 'one', 'replace')
        d = RegisterDispatcher(hand(r, hooks=(h,)), 'h')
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
        raw = machine(device('TIMER0', 'timer0'))
        with self.assertRaises(ir.RegisterSchemaError) as cm:
            RegisterDispatcher(raw, 'timer0')
        self.assertEqual(cm.exception.at, 'timer0.registers.CNT')
        self.assertIn('rw_once', str(cm.exception))
        no_flags = apply_overrides(raw, FIX[:2]).machine
        with self.assertRaises(ir.RegisterSchemaError) as cm:
            RegisterDispatcher(no_flags, 'timer0')
        self.assertEqual(cm.exception.at, 'timer0.FLAGS.A')
        # a field replace hook covers only its field: B is next
        h = self.hook('a', 'timer0.FLAGS.A', 'one', 'replace')
        m = apply_overrides(machine(device('TIMER0', 'timer0', hooks=(h,))),
                            FIX[:2]).machine
        with self.assertRaises(ir.RegisterSchemaError) as cm:
            RegisterDispatcher(m, 'timer0')
        self.assertEqual(cm.exception.at, 'timer0.FLAGS.B')
        self.assertIn('zero_to_clear', str(cm.exception))
        # register replace hooks cover CNT, KEY and FLAGS entirely
        hooks = tuple(self.hook(n, f'timer0.{n}', 'one', 'replace')
                      for n in ('CNT', 'KEY', 'FLAGS'))
        d = RegisterDispatcher(machine(device('TIMER0', 'timer0',
                                              hooks=hooks)), 'timer0')
        self.assertEqual(d.read(0x28, 4).value, 1)
        d.write(0x30, 0xDEAD, 4)
        self.assertEqual(d.peek('KEY'), 1)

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
