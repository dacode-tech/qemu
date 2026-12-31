#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The machine IR value types and error taxonomy (pyqemu U262, U21).
#
# pyqemu.ir declares the frozen value types of the normalized machine IR
# (.agents/knowledge/patterns/machine-definition-schema.md section 2)
# and its typed errors (section 2.7).  This test checks that every type
# exists, that representative values construct, that they are immutable
# (frozen dataclasses, mappings that are private read-only copies) and
# the error hierarchy.  TestNetdevQapi ties `NETDEV_OPTIONS` and
# `NETDEV_REQUIRED` to qapi/net.json (D92 Q7, U499).  Pure Python: no
# QEMU, no extension, no network.
#
# Usage: test_ir.py [unittest args]
# Importing pyqemu imports qemu.qmp; the vendored wheel under
# python/wheels is put on the path for it.

"""The machine IR value types and error taxonomy (pyqemu U262)."""

import dataclasses
import enum
import os
import pickle
import sys
import typing
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'scripts'),
                os.path.join(SRCDIR, 'python'),
                os.path.join(SRCDIR, 'python', 'wheels',
                             'qemu_qmp-0.0.6-py3-none-any.whl')]

# pylint: disable=wrong-import-position,missing-function-docstring
from pyqemu import ir  # noqa: E402
from qapi.parser import QAPISchemaParser  # noqa: E402

VALUE_TYPES = (
    'Provenance', 'SourceRef', 'FirmwareImage', 'DirectBoot', 'BootSpec',
    'MachineIR', 'ViewNode', 'SharedRAM', 'MemoryNode', 'LinkRef',
    'BusNode', 'MMIOMapping', 'DeviceNode', 'ClockNode', 'ClockRef',
    'InterruptController', 'IRQRef', 'IRQLink', 'IRQOutput', 'IRQInput',
    'PortDecl', 'AddressBlock', 'EnumValue', 'EnumSet', 'WriteConstraint',
    'Field', 'Register', 'RegisterBlock', 'Override', 'PythonImpl', 'Hook',
    'PropExpr', 'MMIOMapper', 'IRQMapper', 'ClockMapper', 'AliasEntry',
    'Diagnostic', 'SourceSelection', 'SourceMismatch', 'CanHostSpec',
    'CanBusNode',
)
ENUMS = ('Access', 'WriteAction', 'ReadAction')
ERRORS = (
    'SchemaError', 'DuplicateNameError', 'UnknownReferenceError',
    'AddressOverlapError', 'RegisterConflictError', 'AliasLookupError',
    'OverrideError', 'ImportMismatchError', 'SvdSchemaError',
    'UnsupportedSvdFeature', 'DtsCompileError', 'NormalizeError',
    'ProvenanceError', 'UnsupportedHookError', 'RegisterSchemaError',
)
# Required (no default) fields of a few types, in section 2 order.
REQUIRED = {
    'RegisterBlock': ('id', 'peripheral', 'endian', 'width'),
    'Register': ('name', 'offset', 'width', 'access', 'reset',
                 'reset_mask'),
    'Field': ('name', 'lsb', 'width', 'access'),
    'DeviceNode': ('id',),
    'MemoryNode': ('id', 'kind', 'base', 'size'),
    'MachineIR': ('name', 'target'),
    'FirmwareImage': ('path', 'format', 'provenance'),
    'DirectBoot': ('kernel',),
    'BootSpec': ('mode',),
    'ViewNode': ('id', 'base'),
    'SharedRAM': ('id', 'size'),
    'CanHostSpec': (),
    'CanBusNode': ('id',),
    'NetdevSpec': ('id', 'kind'),
    'Diagnostic': ('severity', 'code', 'at', 'message'),
    'SourceSelection': ('attribute', 'source'),
    'SourceMismatch': ('target', 'attribute', 'candidates'),
}
# All fields of the same types, in section 2 order.
FIELDS = {
    'RegisterBlock': ('id', 'peripheral', 'endian', 'width',
                      'address_blocks', 'registers', 'provenance'),
    'Register': ('name', 'offset', 'width', 'access', 'reset',
                 'reset_mask', 'fields', 'on_read', 'on_write', 'dim',
                 'dim_increment', 'cluster_path', 'array_index',
                 'derived_from', 'provenance'),
    'Field': ('name', 'lsb', 'width', 'access', 'on_read', 'on_write',
              'enum', 'write_constraint', 'dim', 'dim_increment',
              'provenance'),
    'MemoryNode': ('id', 'kind', 'base', 'size', 'priority', 'container',
                   'owner', 'alias_of', 'alias_offset', 'read_only',
                   'provenance'),
    'DeviceNode': ('id', 'role', 'compatible', 'impl', 'qom_type', 'props',
                   'bus', 'bus_address', 'mmio', 'registers', 'python',
                   'clock_in', 'clock_out', 'links', 'irq_out', 'irq_in',
                   'hooks', 'enabled', 'provenance'),
    'MachineIR': ('name', 'target', 'compatible', 'description', 'props',
                  'sources', 'memory', 'views', 'shared_memory', 'buses',
                  'clocks', 'controllers', 'devices', 'irq_links',
                  'firmware', 'boot', 'overrides', 'hooks', 'ports',
                  'can_buses', 'netdevs'),
    'FirmwareImage': ('path', 'format', 'cpu', 'load_address',
                      'provenance', 'view', 'offset', 'load_address_offset'),
    'ViewNode': ('id', 'base', 'base_priority', 'provenance'),
    'SharedRAM': ('id', 'size', 'provenance'),
    'LinkRef': ('view', 'memory', 'device', 'can_bus'),
    'CanHostSpec': ('ifname', 'kind', 'ensure_fd', 'error_frames'),
    'CanBusNode': ('id', 'host', 'provenance'),
    'NetdevSpec': ('id', 'kind', 'options', 'slirp', 'provenance'),
    'DirectBoot': ('kernel', 'initrd', 'dtb', 'cmdline', 'secure_boot',
                   'psci_conduit'),
    'BootSpec': ('mode', 'entry_cpu', 'images', 'direct', 'provenance'),
    'SourceSelection': ('attribute', 'source', 'value'),
    'SourceMismatch': ('target', 'attribute', 'candidates', 'at'),
}

PROV = ir.Provenance('svd', 'stm32f405', '/device/peripherals/USART2',
                     catalog_sha256='0' * 64)


def usart_block():
    sr = ir.Register(
        'SR', 0x00, 32, ir.Access.RW, reset=0x00C0, reset_mask=0x3FF,
        fields=[ir.Field('TXE', 7, 1, ir.Access.RO),
                ir.Field('RXNE', 5, 1, ir.Access.RW,
                         on_write=ir.WriteAction.W1C,
                         on_read=ir.ReadAction.READ,
                         enum=ir.EnumSet('rxne', (
                             ir.EnumValue('empty', 0),
                             ir.EnumValue('full', 1),
                             ir.EnumValue('other', None, is_default=True))),
                         write_constraint=ir.WriteConstraint(
                             'range', minimum=0, maximum=1))],
        provenance=PROV)
    dr = ir.Register('DR', 0x04, 32, ir.Access.RW, reset=0, reset_mask=0x1FF)
    return ir.RegisterBlock('usart2_regs', 'usart2', 'little', 32,
                            address_blocks=(ir.AddressBlock(0, 0x400),),
                            registers=(sr, dr), provenance=PROV)


def machine():
    usart = ir.DeviceNode(
        'usart2', compatible=('st,stm32-usart',), impl='qom',
        qom_type='stm32f2xx-usart', props={'chardev': 'serial0'},
        mmio=(ir.MMIOMapping(0, 0x40004400, 0x400),),
        registers=usart_block(),
        clock_in={'clk': ir.ClockRef(clock='apb1')},
        irq_out=(ir.IRQOutput('irq', 0),))
    nvic = ir.DeviceNode('nvic', impl='qom', qom_type='armv7m_nvic',
                         irq_in=(ir.IRQInput('irq', 38),))
    py = ir.DeviceNode('blinky', impl='python',
                       python=ir.PythonImpl('mypkg.blinky:Blinky',
                                            {'rate': 2, 'name': None}),
                       hooks=(ir.Hook('h0', 'runtime', 'blinky', 'm:f',
                                      'observe', {'k': True}),))
    return ir.MachineIR(
        'netduinoplus2', 'arm', compatible=('netduino,plus2',),
        props={'dumpdtb': 'x'},
        sources=(ir.SourceRef('stm32f405-svd', 'svd'),),
        memory=(ir.MemoryNode('flash', 'rom', 0x08000000, 0x100000),
                ir.MemoryNode('flash_alias', 'alias', 0, 0x100000,
                              alias_of='flash')),
        buses=(ir.BusNode('sysbus', 'sysbus'),),
        clocks=(ir.ClockNode('sysclk', 'source', hz=168000000),
                ir.ClockNode('apb1', 'derived', source='sysclk',
                             period_mul=4)),
        controllers=(ir.InterruptController('nvic', 'nvic', 96),),
        devices=(usart, nvic, py),
        irq_links=(ir.IRQLink(None, ir.IRQRef('usart2', 0),
                              ir.IRQRef('nvic', 38)),),
        firmware=(ir.FirmwareImage('fw.elf', 'elf', PROV),),
        overrides=(ir.Override('usart2.SR.TXE', 'merge',
                               {'access': ir.Access.RW}, 'erratum', PROV),),
        hooks=(ir.Hook('c0', 'construct', 'usart2', 'm:f', 'construct'),),
        ports=(ir.PortDecl('uart0', 'uart', 'inout'),))


class TestNames(unittest.TestCase):

    def test_value_types(self):
        for name in VALUE_TYPES:
            cls = getattr(ir, name)
            self.assertIn(name, ir.__all__)
            self.assertTrue(dataclasses.is_dataclass(cls), name)
            self.assertTrue(cls.__dataclass_params__.frozen, name)

    def test_enums(self):
        for name in ENUMS:
            self.assertTrue(issubclass(getattr(ir, name), enum.Enum), name)
            self.assertIn(name, ir.__all__)
        self.assertEqual([a.value for a in ir.Access],
                         ['ro', 'wo', 'rw', 'write_once', 'rw_once'])
        self.assertEqual(ir.WriteAction('one_to_clear'), ir.WriteAction.W1C)
        self.assertEqual(len(ir.WriteAction), 9)
        self.assertEqual(ir.ReadAction('clear'), ir.ReadAction.CLEAR)
        self.assertEqual(len(ir.ReadAction), 5)

    def test_fields(self):
        missing = dataclasses.MISSING
        for name, names in FIELDS.items():
            fields = dataclasses.fields(getattr(ir, name))
            self.assertEqual(tuple(f.name for f in fields), names, name)
        for name, names in REQUIRED.items():
            fields = dataclasses.fields(getattr(ir, name))
            required = tuple(f.name for f in fields
                             if f.default is missing and
                             f.default_factory is missing)
            self.assertEqual(required, names, name)

    def test_firmware_keyword_only(self):
        fw = ir.FirmwareImage('fw.bin', 'raw', PROV, load_address=0x8000000)
        self.assertEqual(fw.provenance, PROV)
        self.assertIsNone(fw.cpu)
        with self.assertRaises(TypeError):
            ir.FirmwareImage('fw.bin', 'raw', 'cpu0', 0, PROV)  # type: ignore

    def test_firmware_provenance(self):
        # D22 U399: a firmware image cites its pinned archive member
        self.assertEqual(typing.get_args(ir.SourceKind),
                         ('ir', 'dts', 'svd', 'firmware', 'alias',
                          'override', 'unimp'))
        prov = ir.Provenance('firmware', 'stm32mp1-flash', 'img/fsbl.stm32',
                             catalog_sha256='1' * 64)
        fw = ir.FirmwareImage('fsbl.stm32', 'raw', prov, load_address=0)
        boot = ir.BootSpec('firmware', 'cpu0', (fw,), provenance=prov)
        self.assertEqual(boot.images[0].provenance.source, 'firmware')
        self.assertEqual(boot.provenance, prov)
        m = ir.MachineIR('m', 'arm', firmware=(fw,), boot=boot)
        self.assertEqual(pickle.loads(pickle.dumps(m)), m)
        hash(m)

    def test_all_importable(self):
        for name in ir.__all__:
            self.assertTrue(hasattr(ir, name), name)


class TestErrors(unittest.TestCase):

    def test_hierarchy(self):
        self.assertEqual(ir.IRError.__bases__, (Exception,))
        for name in ERRORS:
            cls = getattr(ir, name)
            self.assertIn(name, ir.__all__)
            self.assertEqual(cls.__bases__, (ir.IRError,), name)
        # section 2.7 defines no relationship among the listed errors
        for name in ERRORS:
            for other in ERRORS:
                if name != other:
                    self.assertFalse(issubclass(getattr(ir, name),
                                                getattr(ir, other)),
                                     (name, other))
        self.assertFalse(hasattr(ir, 'ImporterError'))

    def test_not_coordinator_errors(self):
        import pyqemu  # pylint: disable=import-outside-toplevel
        for name in ERRORS:
            self.assertFalse(issubclass(getattr(ir, name),
                                        pyqemu.MachineError), name)

    def test_raise(self):
        with self.assertRaises(ir.IRError) as cm:
            raise ir.RegisterConflictError('SR overlaps DR', at='usart2.SR')
        self.assertEqual(cm.exception.at, 'usart2.SR')
        self.assertEqual(str(cm.exception), 'SR overlaps DR')
        self.assertIsNone(ir.ProvenanceError('x').at)


class TestValues(unittest.TestCase):

    def test_register_block(self):
        blk = usart_block()
        self.assertEqual([r.name for r in blk.registers], ['SR', 'DR'])
        sr = blk.registers[0]
        self.assertIsInstance(sr.fields, tuple)
        self.assertEqual(sr.fields[1].on_write, ir.WriteAction.W1C)
        self.assertEqual(sr.on_read, ir.ReadAction.READ)
        self.assertEqual(sr.on_write, ir.WriteAction.MODIFY)
        self.assertIsNone(sr.derived_from)
        self.assertEqual(blk, usart_block())
        self.assertEqual(hash(blk), hash(usart_block()))

    def test_machine(self):
        m = machine()
        self.assertEqual(m.devices[0].irq_out, (ir.IRQOutput('irq', 0),))
        self.assertEqual(m.devices[0].clock_in['clk'].clock, 'apb1')
        self.assertEqual(m.devices[2].python.init['rate'], 2)
        self.assertEqual(m.overrides[0].value['access'], ir.Access.RW)
        self.assertEqual(m, machine())
        self.assertEqual(hash(m), hash(machine()))
        self.assertEqual(pickle.loads(pickle.dumps(m)), m)
        dev = dataclasses.replace(m.devices[0], enabled=False)
        self.assertFalse(dev.enabled)
        self.assertTrue(m.devices[0].enabled)

    def test_defaults(self):
        d = ir.DeviceNode('x')
        self.assertEqual(d.role, 'device')
        self.assertIsNone(d.impl)
        self.assertEqual(dict(d.props), {})
        self.assertEqual(ir.ClockNode('c', 'derived').period_div, 1)
        self.assertEqual(ir.IRQRef('d', 'named').kind, 'irq')
        self.assertEqual(ir.MMIOMapper(0).base_from, 'dts:reg')
        self.assertEqual(ir.ClockMapper('clk').name_from, 'dts:clock-names')
        self.assertEqual(ir.IRQMapper(0).target_line_from, 'dts:interrupts')
        self.assertIsNone(ir.PropExpr().value)
        alias = ir.AliasEntry('st,stm32-usart', 'qom',
                              qom_type='stm32f2xx-usart',
                              props={'p': ir.PropExpr(source='dts:/x')},
                              mmio=[ir.MMIOMapper(0)])
        self.assertEqual(alias.mmio, (ir.MMIOMapper(0),))
        self.assertEqual(alias.props['p'].source, 'dts:/x')

    def test_shared_alias_table(self):
        # U355: DTS import and construct share one table helper.
        a = ir.AliasEntry('acme,dev', 'unimp')
        self.assertEqual(ir._alias_table(None), {})
        self.assertEqual(ir._alias_table({'acme,dev': a}),
                         {'acme,dev': a})
        self.assertEqual(ir._alias_table((a,)), {'acme,dev': a})
        with self.assertRaises(ir.AliasLookupError):
            ir._alias_table((object(),))  # type: ignore[arg-type]
        with self.assertRaises(ir.AliasLookupError):
            ir._alias_table({'other': a})
        with self.assertRaises(ir.AliasLookupError):
            ir._alias_table((a, a))

    def test_memory_container(self):
        # U269: a node inside a container node, base relative to it
        node = ir.MemoryNode('sram2', 'ram', 0x2000, 0x1000,
                             container='periph', priority=1)
        self.assertEqual(node.container, 'periph')
        self.assertEqual(node.priority, 1)
        self.assertEqual(node.base, 0x2000)
        self.assertIsNone(node.owner)
        self.assertIsNone(ir.MemoryNode('r', 'ram', 0, 0x1000).container)
        self.assertEqual(node, ir.MemoryNode('sram2', 'ram', 0x2000, 0x1000,
                                             priority=1, container='periph'))
        self.assertEqual(pickle.loads(pickle.dumps(node)), node)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            node.container = None  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            node.priority = 0  # type: ignore[misc]

    def test_views_links_boot_shared(self):
        # D65/D66/D68/D69/D70: schema values are frozen and default cleanly
        view = ir.ViewNode('ns', 'system')
        self.assertEqual((view.base, view.base_priority, view.provenance),
                         ('system', -1, None))
        self.assertEqual(ir.ViewNode('iso', None).base, None)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            view.base_priority = 0  # type: ignore[misc]
        ref = ir.LinkRef(view='ns')
        self.assertEqual((ref.view, ref.memory, ref.device),
                         ('ns', None, None))
        self.assertEqual(ir.LinkRef(memory='ram').memory, 'ram')
        self.assertEqual(ir.LinkRef(device='dma0').device, 'dma0')
        links = {'memory': ref}
        dev = ir.DeviceNode('cpu0', role='cpu', links=links)
        links['memory'] = ir.LinkRef(device='x')
        self.assertEqual(dev.links['memory'], ref)
        with self.assertRaises(TypeError):
            dev.links['other'] = ref  # type: ignore[index]
        fw = ir.FirmwareImage('fw.elf', 'elf', PROV, view='ns',
                              load_address_offset=0x1000)
        self.assertEqual((fw.view, fw.offset, fw.load_address_offset),
                         ('ns', 0, 0x1000))
        db = ir.DirectBoot('kernel.bin', 'initrd.bin', dtb='board.dtb',
                           cmdline='console=ttyS0', secure_boot=True,
                           psci_conduit='hvc')
        boot = ir.BootSpec('direct', 'cpu0', (fw,), db)
        self.assertEqual((boot.mode, boot.entry_cpu), ('direct', 'cpu0'))
        self.assertEqual(boot.images, (fw,))
        self.assertEqual(boot.direct, db)
        shared = ir.SharedRAM('ipc', 0x10000)
        self.assertEqual((shared.id, shared.size), ('ipc', 0x10000))
        m = ir.MachineIR('m', 'arm', views=(view,), shared_memory=(shared,),
                         boot=boot)
        self.assertEqual(m.views, (view,))
        self.assertEqual(m.shared_memory, (shared,))
        self.assertEqual(m.boot, boot)
        self.assertEqual(pickle.loads(pickle.dumps(m)), m)
        hash(m)

    def test_source_selection(self):
        # D40 B: an IR value type of section 2.5
        for src in ('dts', 'svd', 'alias'):
            sel = ir.SourceSelection('base', src)
            self.assertEqual((sel.attribute, sel.source, sel.value),
                             ('base', src, None))
        value = {'base': 0x4000_2000, 'l': [1, {'a': [2]}]}
        sel = ir.SourceSelection('base', 'override', value)
        value['base'] = 0
        value['l'][1]['a'].append(3)
        self.assertIsInstance(sel.value, ir.FrozenMap)
        self.assertEqual(sel.value['base'], 0x4000_2000)
        self.assertEqual(sel.value['l'], (1, ir.FrozenMap({'a': (2,)})))
        self.assertEqual(ir.SourceSelection('size', 'override', [1]).value,
                         (1,))
        self.assertEqual(sel, ir.SourceSelection('base', 'override', {
            'base': 0x4000_2000, 'l': (1, {'a': (2,)})}))
        hash(sel)
        self.assertEqual(pickle.loads(pickle.dumps(sel)), sel)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            sel.source = 'dts'  # type: ignore[misc]
        with self.assertRaises(TypeError):
            sel.value['base'] = 1  # type: ignore[index]
        for src in (None, '', 'newest', 'DTS'):
            with self.subTest(src=src), \
                    self.assertRaises(ir.OverrideError):
                ir.SourceSelection('base', src)  # type: ignore[arg-type]
        with self.assertRaises(ir.OverrideError):
            ir.SourceSelection('base', 'override')       # no value
        with self.assertRaises(ir.OverrideError):
            ir.SourceSelection('base', 'svd', 5)         # value not allowed
        with self.assertRaises(ir.SchemaError):
            ir.SourceSelection('base', 'override', bytearray(b'x'))

    def test_source_mismatch(self):
        cand = {'dts': 0x4000_1000, 'svd': 0x4000_1400}
        mm = ir.SourceMismatch('uart0', 'base', cand, at='b.dts:/uart')
        cand['alias'] = 1
        self.assertIsInstance(mm.candidates, ir.FrozenMap)
        self.assertEqual(dict(mm.candidates),
                         {'dts': 0x4000_1000, 'svd': 0x4000_1400})
        self.assertIsNone(ir.SourceMismatch(
            'u', 'irq', {'svd': 1, 'alias': 2}).at)
        hash(mm)
        self.assertEqual(pickle.loads(pickle.dumps(mm)), mm)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            mm.target = 'x'  # type: ignore[misc]
        with self.assertRaises(TypeError):
            mm.candidates['dts'] = 0  # type: ignore[index]
        bad = ({'dts': 1}, {}, {'dts': 1, 'override': 2},
               {'dts': 1, 'newest': 2})
        for c in bad:
            with self.subTest(c=c), \
                    self.assertRaises(ir.ImportMismatchError) as cm:
                ir.SourceMismatch('uart0', 'base', c, at='loc')
            self.assertEqual(cm.exception.at, 'loc')
        with self.assertRaises(ir.SchemaError):
            ir.SourceMismatch('uart0', 'base', [('dts', 1)])

    def test_diagnostic(self):
        diag = ir.Diagnostic('warning', 'unmapped-register', 'usart2.CR4',
                             'no model')
        self.assertEqual(diag.severity, 'warning')
        with self.assertRaises(dataclasses.FrozenInstanceError):
            diag.message = 'x'  # type: ignore[misc]


class TestImmutability(unittest.TestCase):

    def test_frozen(self):
        m = machine()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            m.name = 'other'  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            m.devices[0].registers.registers[0].reset = 1  # type: ignore
        with self.assertRaises(dataclasses.FrozenInstanceError):
            PROV.source = 'dts'  # type: ignore[misc]

    def test_mapping_not_shared(self):
        props = {'chardev': 'serial0'}
        dev = ir.DeviceNode('u', props=props)
        props['chardev'] = 'other'
        props['new'] = 1
        self.assertEqual(dict(dev.props), {'chardev': 'serial0'})
        value = {'reset': 1}
        ov = ir.Override('a.B', 'merge', value, 'r', PROV)
        value['reset'] = 2
        self.assertEqual(ov.value['reset'], 1)

    def test_mapping_not_mutable(self):
        dev = ir.DeviceNode('u', props={'a': 1})
        with self.assertRaises(TypeError):
            dev.props['a'] = 2  # type: ignore[index]
        with self.assertRaises(TypeError):
            del dev.props['a']  # type: ignore[attr-defined]
        for method in ('update', 'pop', 'clear', 'setdefault', 'popitem'):
            self.assertFalse(hasattr(dev.props, method), method)
        with self.assertRaises(AttributeError):
            dev.props._data = {}  # pylint: disable=protected-access

    def test_default_mapping_per_instance(self):
        a, b = ir.MachineIR('a', 'arm'), ir.MachineIR('b', 'arm')
        self.assertIsInstance(a.props, ir.FrozenMap)
        self.assertEqual(len(a.props), 0)
        self.assertEqual(a.props, b.props)
        self.assertIsNot(a.props, b.props)
        self.assertIsNot(ir.DeviceNode('x').clock_in,
                         ir.DeviceNode('y').clock_in)

    def test_nested_override_value(self):
        inner = {'b': 1}
        items = [{'a': 1}, [2, {'c': [3]}]]
        ov = ir.Override('t', 'replace', {'a': inner, 'l': items}, 'r', PROV)
        inner['b'] = 99
        items[0]['a'] = 99
        items[1][1]['c'].append(4)
        value = ov.value
        self.assertIsInstance(value['a'], ir.FrozenMap)
        self.assertEqual(value['a']['b'], 1)
        self.assertEqual(value['l'], (ir.FrozenMap({'a': 1}),
                                      (2, ir.FrozenMap({'c': (3,)}))))
        with self.assertRaises(TypeError):
            value['l'][0]['a'] = 2  # type: ignore[index]
        hash(ov)
        lst = ir.Override('t', 'add', [{'a': 1}], 'r', PROV)
        self.assertIsInstance(lst.value[0], ir.FrozenMap)

    def test_mutable_leaf_rejected(self):
        for bad in ({1}, bytearray(b'x'), [{1}], {'a': bytearray()},
                    object()):
            with self.assertRaises(ir.SchemaError, msg=repr(bad)):
                ir.Override('t', 'replace', bad, 'r', PROV)
        with self.assertRaises(ir.SchemaError):
            ir.DeviceNode('d', props={'a': [1, {2}]})
        with self.assertRaises(ir.SchemaError):
            ir.MachineIR('m', 'arm', compatible=[bytearray()])
        frozen = ir.Override('t', 'replace', frozenset({1, 'a'}), 'r', PROV)
        self.assertEqual(frozen.value, frozenset({1, 'a'}))

    def test_nested_props_frozen(self):
        props = {'a': {'b': [1]}}
        dev = ir.DeviceNode('d', props=props)  # type: ignore[dict-item]
        props['a']['b'].append(2)
        self.assertEqual(dev.props['a']['b'], (1,))

    def test_list_becomes_tuple(self):
        m = ir.MachineIR('m', 'arm', compatible=['x', 'y'])
        self.assertEqual(m.compatible, ('x', 'y'))
        self.assertEqual(ir.Override('t', 'add', [1], 'r', PROV).value, (1,))

    def test_container_type_checked(self):
        with self.assertRaises(ir.SchemaError):
            ir.MachineIR('m', 'arm', compatible='x')  # type: ignore
        with self.assertRaises(ir.SchemaError):
            ir.DeviceNode('d', props=[('a', 1)])  # type: ignore
        with self.assertRaises(ir.SchemaError):
            ir.FrozenMap([('a', 1)])  # type: ignore[arg-type]


class TestNetdevQapi(unittest.TestCase):
    """`NETDEV_OPTIONS`/`NETDEV_REQUIRED` mirror qapi/net.json (D92 Q7).

    The netdev kinds are the signed D92 Q7 selection of the QAPI
    `Netdev` union (pinned here so an extra kind cannot slip in), and
    each kind's option and required sets are the member names of its
    `Netdev*Options` struct (the union's `id`/`type` base fields are
    not options).  Reading the in-tree schema with QEMU's own QAPI
    parser (U499) makes a QAPI change that is not mirrored in
    `pyqemu.ir` fail here instead of drifting silently.
    """

    def test_options_match_qapi(self):
        self.assertEqual(
            ir.NETDEV_KINDS,
            ('tap', 'bridge', 'stream', 'dgram', 'socket', 'hubport',
             'x-pyqemu-link', 'user'))
        self.assertEqual(ir.NETDEV_KINDS, tuple(ir.NETDEV_OPTIONS))
        schema = QAPISchemaParser(
            os.path.join(SRCDIR, 'qapi', 'net.json'))
        structs = {e['struct']: e['data'] for e in schema.exprs
                   if 'struct' in e}
        union = next(e for e in schema.exprs
                     if e.get('union') == 'Netdev')
        self.assertEqual(set(union['base']), {'id', 'type'})
        self.assertEqual(union['discriminator'], 'type')
        base = set(union['base'])
        for kind in ir.NETDEV_KINDS:
            self.assertIn(kind, union['data'])
            spec = union['data'][kind]
            name = spec if isinstance(spec, str) else spec['type']
            data = structs[name]
            options = {k[1:] if k.startswith('*') else k for k in data}
            required = {k for k in data if not k.startswith('*')}
            self.assertEqual(set(ir.NETDEV_OPTIONS[kind]), options, kind)
            self.assertFalse(base & options, kind)
            self.assertEqual(
                set(ir.NETDEV_REQUIRED.get(kind, ())), required, kind)
        for kind, required in ir.NETDEV_REQUIRED.items():
            self.assertIn(kind, ir.NETDEV_OPTIONS)
            self.assertTrue(
                required <= set(ir.NETDEV_OPTIONS[kind]), kind)


if __name__ == '__main__':
    unittest.main()
