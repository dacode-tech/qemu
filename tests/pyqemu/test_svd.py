#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The CMSIS-SVD importer and register-map generation (pyqemu U22).
#
# pyqemu.svd parses a pinned SVD file into normalized pyqemu.ir register
# blocks (.agents/knowledge/patterns/machine-definition-schema.md
# sections 2.4, 3.1, 3.2; OC5, OC9).  This test parses the synthetic
# fixtures under data/svd and small inline documents, and checks the
# normalized register map, the cascades, derivedFrom, dim expansion,
# the typed errors, the diagnostics, provenance and the cross-check.
# Pure Python: no QEMU, no extension, no network.
#
# The STM32F405 test runs only when PYQEMU_STM32F405_SVD names a local
# copy of the pinned STM32F405 SVD (not part of this tree, D22); it is
# skipped otherwise.  Its SHA-256 must be STM32F405_SHA256.
#
# Usage: test_svd.py [unittest args]
# Importing pyqemu imports qemu.qmp; the vendored wheel under
# python/wheels is put on the path for it.

"""The CMSIS-SVD importer (pyqemu U22)."""

import dataclasses
import gzip
import hashlib
import os
import sys
import tempfile
import types
import unittest

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python'),
                os.path.join(SRCDIR, 'python', 'wheels',
                             'qemu_qmp-0.0.6-py3-none-any.whl')]

# pylint: disable=wrong-import-position,missing-function-docstring
from pyqemu import ir, svd  # noqa: E402
from pyqemu.ir import Access, ReadAction, WriteAction  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.realpath(__file__)),
                    'data', 'svd')
STM32F405_ENV = 'PYQEMU_STM32F405_SVD'
STM32F405_SHA256 = \
    '261c70ebbeb17bc982abc7d3c8e257b78e5a89457ddf2d9655bf2f2502f95134'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def parse(data, origin='test.svd'):
    if isinstance(data, str):
        data = data.encode()
    return svd.parse_svd(data, source_id='test-svd',
                         catalog_sha256=sha(data), origin=origin)


def fixture(name):
    with open(os.path.join(DATA, name), 'rb') as f:
        return f.read()


CPU = '<cpu><name>CM4</name><endian>little</endian></cpu>'
BLOCK = ('<addressBlock><offset>0</offset><size>0x100</size>'
         '<usage>registers</usage></addressBlock>')


def doc(registers='', *, periph='', device='', peripherals=None, cpu=CPU,
        width='32', aub='8', props=None):
    """A minimal SVD: device props, one peripheral P at 0x40000000."""
    if props is None:
        props = ('<size>32</size><access>read-write</access>'
                 '<resetValue>0</resetValue>'
                 '<resetMask>0xFFFFFFFF</resetMask>')
    if peripherals is None:
        peripherals = (f'<peripheral><name>P</name>'
                       f'<baseAddress>0x40000000</baseAddress>{BLOCK}'
                       f'{periph}<registers>{registers}</registers>'
                       '</peripheral>')
    return (f'<?xml version="1.0"?>\n<device schemaVersion="1.3">'
            f'<name>T</name>{cpu}<addressUnitBits>{aub}</addressUnitBits>'
            f'<width>{width}</width>{props}{device}'
            f'<peripherals>{peripherals}</peripherals></device>')


def reg(name='R', offset='0', body='', attrs=''):
    return (f'<register{attrs}><name>{name}</name>'
            f'<addressOffset>{offset}</addressOffset>{body}</register>')


def fld(name, body, attrs=''):
    return f'<field{attrs}><name>{name}</name>{body}</field>'


def fields(*items):
    return '<fields>' + ''.join(items) + '</fields>'


def bits(lsb, width=1):
    return f'<bitOffset>{lsb}</bitOffset><bitWidth>{width}</bitWidth>'


def periph(name, base, body='', attrs='', block=BLOCK):
    return (f'<peripheral{attrs}><name>{name}</name>'
            f'<baseAddress>{base}</baseAddress>{block}{body}</peripheral>')


def codes(result):
    return [d.code for d in result.diagnostics]


def regs(p):
    return {(r.cluster_path, r.name): r for r in p.registers.registers}


class TestRich(unittest.TestCase):
    """The rich fixture parses into the expected normalized map."""

    @classmethod
    def setUpClass(cls):
        cls.data = fixture('rich.svd')
        cls.svd = svd.parse_svd(cls.data, source_id='rich-svd',
                                catalog_sha256=sha(cls.data),
                                origin='rich.svd')

    def test_device(self):
        dev = self.svd.device
        self.assertEqual((dev.name, dev.version, dev.vendor, dev.width,
                          dev.endian, dev.address_unit_bits,
                          dev.schema_version),
                         ('PYQEMU_SYNTH', '0.1', 'pyqemu', 32, 'little', 8,
                          '1.3'))
        self.assertEqual(dev.description, 'Synthetic test device')
        self.assertEqual(dev.cpu['name'], 'CM4')
        self.assertEqual(dev.cpu['nvicPrioBits'], '4')
        self.assertIsInstance(dev.cpu, ir.FrozenMap)

    def test_peripherals(self):
        self.assertEqual([p.name for p in self.svd.peripherals],
                         ['TIMER0', 'TIMER1', 'UART0', 'UART1'])
        t0 = self.svd.peripheral('TIMER0')
        self.assertEqual(t0.base, 0x40000000)
        self.assertEqual(t0.address_blocks,
                         (ir.AddressBlock(0x40000000, 0x100, 'registers'),))
        self.assertEqual(t0.interrupts, (svd.SvdInterrupt(
            'TIMER0', 5, 'Timer 0 interrupt'),))
        self.assertEqual((t0.description, t0.group_name, t0.derived_from),
                         ('Timer 0', 'TIMER', None))
        blk = t0.registers
        self.assertIsInstance(blk, ir.RegisterBlock)
        self.assertEqual((blk.id, blk.peripheral, blk.endian, blk.width),
                         ('TIMER0-block', 'TIMER0', 'little', 32))
        self.assertIs(self.svd.at_base(0x40001000),
                      self.svd.peripheral('UART0'))
        self.assertIsNone(self.svd.at_base(0x1234))
        with self.assertRaises(ir.UnknownReferenceError):
            self.svd.peripheral('NOPE')

    def test_register_order_and_offsets(self):
        t0 = self.svd.peripheral('TIMER0')
        got = [(r.cluster_path, r.name, r.offset, r.width, r.array_index)
               for r in t0.registers.registers]
        self.assertEqual(got, [
            ((), 'CTRL', 0x00, 32, ()),
            ((), 'STATUS', 0x04, 32, ()),
            ((), 'INTCLR', 0x08, 32, ()),
            ((), 'CNT', 0x0C, 16, ()),
            ((), 'CC0', 0x10, 32, (0,)),
            ((), 'CC1', 0x14, 32, (1,)),
            ((), 'CC2', 0x18, 32, (2,)),
            ((), 'CC3', 0x1C, 32, (3,)),
            ((), 'SCRATCH[0]', 0x20, 32, (0,)),
            ((), 'SCRATCH[1]', 0x24, 32, (1,)),
            ((), 'FLAGS', 0x28, 32, ()),
            ((), 'KEY', 0x30, 32, ()),
            (('CH[0]',), 'CFG', 0x40, 8, (0,)),
            (('CH[0]',), 'DATA', 0x44, 32, (0,)),
            (('CH[0]', 'SUB'), 'X', 0x48, 16, (0,)),
            (('CH[1]',), 'CFG', 0x50, 8, (1,)),
            (('CH[1]',), 'DATA', 0x54, 32, (1,)),
            (('CH[1]', 'SUB'), 'X', 0x58, 16, (1,)),
        ])
        for r in t0.registers.registers:
            self.assertIsNone(r.dim)
            self.assertIsNone(r.dim_increment)
            self.assertIsNone(r.derived_from)
            for f in r.fields:
                self.assertIsNone(f.dim)

    def test_access_reset_cascade(self):
        r = regs(self.svd.peripheral('TIMER0'))
        want = {
            ((), 'CTRL'): (Access.RW, 0, 0xFFFFFFFF),
            ((), 'STATUS'): (Access.RO, 1, 0xFFFFFFFF),
            ((), 'INTCLR'): (Access.WO, 0, 0xFFFFFFFF),
            # device mask 0xFFFFFFFF masked to the 16-bit width
            ((), 'CNT'): (Access.RW_ONCE, 0xFFFF, 0xFFFF),
            ((), 'KEY'): (Access.WRITE_ONCE, 0, 0xFFFFFFFF),
            # cluster size 8 and resetValue 0x5A
            (('CH[0]',), 'CFG'): (Access.RW, 0x5A, 0xFF),
            (('CH[0]',), 'DATA'): (Access.RW, 0, 0xFFFFFFFF),
            (('CH[1]', 'SUB'), 'X'): (Access.RW, 0x5A, 0xFFFF),
        }
        for key, (access, reset, mask) in want.items():
            self.assertEqual((r[key].access, r[key].reset, r[key].reset_mask),
                             (access, reset, mask), key)
        # peripheral-level access and resetValue
        u = regs(self.svd.peripheral('UART0'))
        self.assertEqual((u[(), 'SR'].access, u[(), 'SR'].reset),
                         (Access.RO, 0x10))
        self.assertEqual((u[(), 'DR'].width, u[(), 'DR'].access,
                          u[(), 'DR'].reset, u[(), 'DR'].reset_mask),
                         (8, Access.RW, 0, 0xFF))

    def test_fields(self):
        r = regs(self.svd.peripheral('TIMER0'))
        ctrl = {f.name: f for f in r[(), 'CTRL'].fields}
        self.assertEqual([(f.name, f.lsb, f.width, f.access)
                          for f in r[(), 'CTRL'].fields],
                         [('EN', 0, 1, Access.RW), ('MODE', 1, 2, Access.RW),
                          ('PRESC', 8, 8, Access.RW)])
        mode = ctrl['MODE'].enum
        self.assertEqual((mode.name, mode.usage), ('ModeEnum', 'read-write'))
        self.assertEqual(mode.values, (
            ir.EnumValue('OFF', 0, 'Stopped'), ir.EnumValue('ONESHOT', 1),
            ir.EnumValue('PERIODIC', 2),
            ir.EnumValue('RESERVED', None, is_default=True)))
        self.assertEqual(ctrl['MODE'].write_constraint,
                         ir.WriteConstraint('use_enumerated_values'))
        self.assertEqual(ctrl['PRESC'].write_constraint,
                         ir.WriteConstraint('range', 0, 200))
        status = {f.name: f for f in r[(), 'STATUS'].fields}
        self.assertEqual((status['OVF'].access, status['OVF'].on_read),
                         (Access.RO, ReadAction.CLEAR))
        self.assertEqual((status['BUSY'].lsb, status['BUSY'].width), (1, 1))
        intclr = r[(), 'INTCLR']
        self.assertEqual(intclr.on_write, WriteAction.W1C)
        self.assertEqual((intclr.fields[0].access, intclr.fields[0].on_write),
                         (Access.WO, WriteAction.W1C))
        self.assertEqual(r[(), 'CNT'].fields, ())

    def test_field_dim_and_derived_enum(self):
        r = regs(self.svd.peripheral('TIMER0'))
        mode = {f.name: f for f in r[(), 'CTRL'].fields}['MODE'].enum
        for i in range(4):
            cc = r[(), f'CC{i}']
            self.assertEqual([(f.name, f.lsb, f.width) for f in cc.fields],
                             [('CHA', 0, 4), ('CHB', 8, 4)])
            self.assertEqual([f.enum.name for f in cc.fields],
                             ['ChASel', 'ChBSel'])
            self.assertEqual(cc.fields[0].enum.values, mode.values)

    def test_actions(self):
        flags = regs(self.svd.peripheral('TIMER0'))[(), 'FLAGS']
        self.assertEqual(flags.on_write, WriteAction.W1C)
        got = {f.name: (f.on_read, f.on_write) for f in flags.fields}
        self.assertEqual(got, {
            'A': (ReadAction.READ, WriteAction.W1S),
            'B': (ReadAction.READ, WriteAction.Z0C),
            'C': (ReadAction.SET, WriteAction.W1C),
            'D': (ReadAction.READ, WriteAction.W1T),
            'E': (ReadAction.READ, WriteAction.W1C),
        })

    def test_alternates(self):
        t0 = self.svd.peripheral('TIMER0')
        self.assertEqual([a.name for a in t0.alternates], ['CTRL_ALT'])
        self.assertEqual(t0.alternates[0].offset, 0)
        self.assertNotIn(((), 'CTRL_ALT'), regs(t0))

    def test_derived_peripheral(self):
        t0 = self.svd.peripheral('TIMER0')
        t1 = self.svd.peripheral('TIMER1')
        self.assertEqual((t1.base, t1.derived_from, t1.description),
                         (0x40000400, 'TIMER0', 'Timer 1 (derived)'))
        # local addressBlock and interrupt override; interrupts are not
        # inherited
        self.assertEqual(t1.address_blocks,
                         (ir.AddressBlock(0x40000400, 0x80, 'registers'),))
        self.assertEqual(t1.interrupts, (svd.SvdInterrupt('TIMER1', 6),))
        self.assertEqual(t1.group_name, 'TIMER')

        def strip(rr):
            return [dataclasses.replace(r, provenance=None)
                    for r in rr.registers.registers]
        self.assertEqual(strip(t1), strip(t0))
        self.assertIn('peripheral[TIMER1]',
                      t1.registers.registers[0].provenance.location)

    def test_derived_register_field(self):
        u = regs(self.svd.peripheral('UART0'))
        sr = {f.name: f for f in u[(), 'SR'].fields}
        self.assertEqual((sr['RXNE'].lsb, sr['RXNE'].width,
                          sr['RXNE'].access), (5, 1, Access.RO))
        brr = u[(), 'BRR']
        self.assertEqual((brr.offset, brr.width, brr.access, brr.reset,
                          brr.reset_mask), (8, 8, Access.RW, 0, 0xFF))
        self.assertEqual([f.name for f in brr.fields], ['DATA'])
        word = u[(), 'CR'].fields[0]
        self.assertEqual((word.name, word.lsb, word.width), ('WORD', 0, 8))
        # child-form derivedFrom
        u1 = self.svd.peripheral('UART1')
        self.assertEqual((u1.derived_from, u1.base), ('UART0', 0x40001400))
        self.assertEqual(u1.interrupts, (svd.SvdInterrupt('UART1', 21),))
        self.assertEqual([r.name for r in u1.registers.registers],
                         ['SR', 'DR', 'BRR', 'CR'])

    def test_diagnostics(self):
        got = set(codes(self.svd))
        self.assertEqual(got, {
            'SVD-IGNORED-ELEMENT', 'SVD-UNKNOWN-ELEMENT',
            'SVD-UNKNOWN-ATTRIBUTE', 'SVD-WRITE-CONSTRAINT',
            'SVD-WRITE-CONSTRAINT-DROPPED', 'SVD-ALTERNATE-REGISTER',
            'SVD-FIELD-WIDTH-DEFAULT', 'SVD-ACCESS-NEEDS-HOOK',
            'SVD-ACTION-NEEDS-HOOK', 'SVD-DIM-NO-PLACEHOLDER'})
        for d in self.svd.diagnostics:
            self.assertEqual(d.severity, 'warning')
            self.assertTrue(d.at.startswith('rich.svd:'), d.at)
        nop = [d for d in self.svd.diagnostics
               if d.code == 'SVD-DIM-NO-PLACEHOLDER']
        self.assertIn('register[SCRATCH]', nop[0].at)
        unknown = [d for d in self.svd.diagnostics
                   if d.code == 'SVD-UNKNOWN-ELEMENT']
        self.assertIn('fooBar', unknown[0].message)
        wc = [d.message for d in self.svd.diagnostics
              if d.code == 'SVD-WRITE-CONSTRAINT']
        self.assertTrue(all('does not enforce' in m for m in wc))

    def test_provenance(self):
        digest = sha(self.data)
        self.assertEqual(self.svd.provenance.source, 'svd')
        self.assertEqual(self.svd.provenance.source_id, 'rich-svd')
        self.assertEqual(self.svd.provenance.catalog_sha256, digest)
        p = self.svd.peripheral('UART0').provenance
        self.assertEqual((p.source, p.source_id, p.catalog_sha256),
                         ('svd', 'rich-svd', digest))
        line = self.data.decode().splitlines().index(
            '      <name>UART0</name>')
        # the <peripheral> start tag is the line above <name>
        self.assertEqual(p.location,
                         f'rich.svd:{line}:/device/peripherals/'
                         'peripheral[UART0]')
        self.assertEqual(self.svd.peripheral('UART0').registers.provenance, p)


class TestProvenance(unittest.TestCase):

    def test_sha_mismatch(self):
        data = doc().encode()
        with self.assertRaises(ir.ProvenanceError) as cm:
            svd.parse_svd(data, source_id='x', catalog_sha256='0' * 64)
        self.assertIn('does not match', str(cm.exception))
        # the pin is checked before the XML is read
        with self.assertRaises(ir.ProvenanceError):
            svd.parse_svd(b'<not xml', source_id='x',
                          catalog_sha256='0' * 64)

    def test_bad_pin_or_id(self):
        data = doc().encode()
        for pin in ('', 'abc', 'g' * 64, None):
            with self.assertRaises(ir.ProvenanceError, msg=pin):
                svd.parse_svd(data, source_id='x', catalog_sha256=pin)
        with self.assertRaises(ir.ProvenanceError):
            svd.parse_svd(data, source_id='', catalog_sha256=sha(data))
        # an upper-case pin is the same digest
        res = svd.parse_svd(data, source_id='x',
                            catalog_sha256=sha(data).upper())
        self.assertEqual(res.provenance.catalog_sha256, sha(data))

    def test_gzip(self):
        data = gzip.compress(doc().encode())
        with self.assertRaises(ir.UnsupportedSvdFeature):
            svd.parse_svd(data, source_id='x', catalog_sha256=sha(data))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'dev.svd.gz')
            with open(path, 'wb') as f:
                f.write(data)
            with self.assertRaises(ir.ProvenanceError):
                svd.load_svd(path, source_id='x', catalog_sha256='1' * 64)
            with self.assertRaises(ir.UnsupportedSvdFeature):
                svd.load_svd(path, source_id='x', catalog_sha256=sha(data))

    def test_load_svd(self):
        path = os.path.join(DATA, 'rich.svd')
        res = svd.load_svd(path, source_id='rich-svd',
                           catalog_sha256=sha(fixture('rich.svd')))
        self.assertEqual(len(res.peripherals), 4)
        self.assertTrue(res.provenance.location.startswith('rich.svd:'))
        with self.assertRaises(TypeError):
            svd.parse_svd('text', source_id='x', catalog_sha256='0' * 64)


class TestSchemaErrors(unittest.TestCase):

    def test_malformed_xml(self):
        data = fixture('malformed.svd')
        with self.assertRaises(ir.SvdSchemaError) as cm:
            svd.parse_svd(data, source_id='x', catalog_sha256=sha(data),
                          origin='malformed.svd')
        self.assertIn('malformed XML', str(cm.exception))
        self.assertTrue(cm.exception.at.startswith('malformed.svd:'))

    def test_missing_reset_mask(self):
        data = fixture('missing_reset.svd')
        with self.assertRaises(ir.RegisterSchemaError) as cm:
            svd.parse_svd(data, source_id='x', catalog_sha256=sha(data),
                          origin='missing_reset.svd')
        self.assertIn('resetMask', str(cm.exception))
        self.assertIn('register[R1]', cm.exception.at)

    def test_missing_reset_value(self):
        props = '<size>32</size><access>read-write</access>'
        with self.assertRaises(ir.RegisterSchemaError) as cm:
            parse(doc(reg(body='<resetMask>0xFF</resetMask>'), props=props))
        self.assertIn('resetValue', str(cm.exception))

    def test_reset_out_of_range(self):
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body='<size>8</size>'
                               '<resetValue>0x100</resetValue>')))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body='<size>8</size>'
                               '<resetMask>0x1FF</resetMask>')))

    def test_root_doctype_required(self):
        with self.assertRaises(ir.SvdSchemaError):
            parse('<?xml version="1.0"?><notdevice/>')
        with self.assertRaises(ir.SvdSchemaError):
            parse('<?xml version="1.0"?><!DOCTYPE device [<!ENTITY a "b">]>'
                  '<device/>')
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(peripherals='<peripheral><name>P</name></peripheral>'))
        self.assertIn('baseAddress', str(cm.exception))
        self.assertIn('peripheral', cm.exception.at)
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(peripherals=periph('P', '0xZZ')))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(reg(offset='')))

    def test_device_width_and_units(self):
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(width='24'))
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(aub='16'))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(width='x'))

    def test_register_size(self):
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(reg(body='<size>128</size>')))
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(reg(body='<size>24</size>')))
        res = parse(doc(reg(body='<size>64</size>')))
        self.assertEqual(res.peripheral('P').registers.registers[0].width, 64)

    def test_endian(self):
        # no endianness anywhere: never guessed (section 2.7)
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(cpu=''))
        self.assertIn('default_endian', str(cm.exception))
        data = doc(cpu='').encode()
        res = svd.parse_svd(data, source_id='x', catalog_sha256=sha(data),
                            default_endian='big')
        self.assertEqual(res.device.endian, 'big')
        self.assertEqual(codes(res), ['SVD-ENDIAN-CALLER'])
        with self.assertRaises(ir.SchemaError):
            svd.parse_svd(data, source_id='x', catalog_sha256=sha(data),
                          default_endian='middle')
        # a stated endianness wins; the caller default is unused
        res = svd.parse_svd(doc().encode(), source_id='x',
                            catalog_sha256=sha(doc().encode()),
                            default_endian='big')
        self.assertEqual((res.device.endian, codes(res)), ('little', []))
        res = parse(doc(cpu='', device='<endianness>big</endianness>'))
        self.assertEqual(res.device.endian, 'big')
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(device='<endianness>big</endianness>'))
        big = parse(doc(cpu='<cpu><name>X</name><endian>big</endian></cpu>'))
        self.assertEqual(big.peripheral('P').registers.endian, 'big')
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(cpu='<cpu><endian>selectable</endian></cpu>'))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(cpu='<cpu><name>X</name></cpu>'))

    def test_numbers(self):
        res = parse(doc(reg('A', '0X10') + reg('B', '#10100') + reg('C', '+8')
                        + reg('D', '0xc')))
        offs = {r.name: r.offset for r in res.peripheral('P').registers
                .registers}
        self.assertEqual(offs, {'A': 0x10, 'B': 0x14, 'C': 8, 'D': 0xC})
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(reg(offset='0b100')))
        self.assertIn('register[R]', cm.exception.at)
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(reg(offset='4k')))

    def test_unknown_access(self):
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(reg(body='<access>rw</access>')))


class TestFieldsAndActions(unittest.TestCase):

    def test_field_errors(self):
        cases = (
            (fields(fld('A', bits(0, 4)), fld('B', bits(3, 2))),
             ir.RegisterConflictError),
            (fields(fld('A', bits(30, 4))), ir.RegisterSchemaError),
            (fields(fld('A', bits(0)), fld('A', bits(1))),
             ir.DuplicateNameError),
            (fields(fld('A', bits(0) + '<lsb>0</lsb>')), ir.SvdSchemaError),
            (fields(fld('A', '<lsb>3</lsb><msb>1</msb>')), ir.SvdSchemaError),
            (fields(fld('A', '<bitWidth>3</bitWidth>')), ir.SvdSchemaError),
            (fields(fld('A', '<bitRange>3:1</bitRange>')), ir.SvdSchemaError),
            (fields(fld('A', bits(0, 0))), ir.RegisterSchemaError),
        )
        for body, exc in cases:
            with self.assertRaises(exc, msg=body):
                parse(doc(reg(body=body)))

    def test_access_from_fields(self):
        props = '<size>32</size><resetValue>0</resetValue>' \
                '<resetMask>0xFFFFFFFF</resetMask>'
        ro = fields(fld('A', bits(0) + '<access>read-only</access>'),
                    fld('B', bits(1) + '<access>read-only</access>'))
        res = parse(doc(reg(body=ro), props=props))
        self.assertEqual(res.peripheral('P').registers.registers[0].access,
                         Access.RO)
        self.assertIn('SVD-ACCESS-FROM-FIELDS', codes(res))
        mixed = fields(fld('A', bits(0) + '<access>read-only</access>'),
                       fld('B', bits(1) + '<access>write-only</access>'))
        r = parse(doc(reg(body=mixed), props=props)).peripheral('P')
        r = r.registers.registers[0]
        self.assertEqual((r.access, [f.access for f in r.fields]),
                         (Access.RW, [Access.RO, Access.WO]))
        partial = fields(fld('A', bits(0) + '<access>read-only</access>'),
                         fld('B', bits(1)))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body=partial), props=props))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(), props=props))
        once = fields(fld('A', bits(0) + '<access>writeOnce</access>'),
                      fld('B', bits(1) + '<access>read-only</access>'))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body=once), props=props))

    def test_write_action_mapping(self):
        for text, action in (
                ('oneToClear', WriteAction.W1C), ('oneToSet', WriteAction.W1S),
                ('oneToToggle', WriteAction.W1T),
                ('zeroToClear', WriteAction.Z0C),
                ('zeroToSet', WriteAction.Z0S),
                ('zeroToToggle', WriteAction.Z0T),
                ('clear', WriteAction.CLEAR), ('set', WriteAction.SET),
                ('modify', WriteAction.MODIFY)):
            res = parse(doc(reg(body=f'<modifiedWriteValues>{text}'
                                     '</modifiedWriteValues>')))
            r = res.peripheral('P').registers.registers[0]
            self.assertEqual(r.on_write, action, text)
            hook = 'SVD-ACTION-NEEDS-HOOK' in codes(res)
            self.assertEqual(hook, action not in (WriteAction.MODIFY,
                                                  WriteAction.W1C), text)
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(reg(body='<modifiedWriteValues>oneToFlip'
                               '</modifiedWriteValues>')))

    def test_read_action_mapping(self):
        for text, action in (('clear', ReadAction.CLEAR),
                             ('set', ReadAction.SET),
                             ('modify', ReadAction.MODIFY),
                             ('modifyExternal', ReadAction.MODIFY_EXTERNAL)):
            res = parse(doc(reg(body=f'<readAction>{text}</readAction>')))
            r = res.peripheral('P').registers.registers[0]
            self.assertEqual(r.on_read, action, text)
            hook = 'SVD-ACTION-NEEDS-HOOK' in codes(res)
            self.assertEqual(hook, action != ReadAction.CLEAR, text)
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(reg(body='<readAction>wipe</readAction>')))

    def test_illegal_combinations(self):
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body='<access>read-only</access>'
                               '<modifiedWriteValues>oneToClear'
                               '</modifiedWriteValues>')))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body='<access>write-only</access>'
                               '<readAction>clear</readAction>')))
        ro = fields(fld('A', bits(0) + '<access>read-only</access>'
                        '<modifiedWriteValues>oneToClear'
                        '</modifiedWriteValues>'))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body=ro)))
        wo = fields(fld('A', bits(0) + '<access>write-only</access>'
                        '<readAction>clear</readAction>'))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body=wo)))
        wc = fields(fld('A', bits(0) + '<access>read-only</access>'
                        '<writeConstraint><writeAsRead>true</writeAsRead>'
                        '</writeConstraint>'))
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body=wc)))

    def test_register_write_constraint(self):
        wc = ('<writeConstraint><writeAsRead>true</writeAsRead>'
              '</writeConstraint>')
        # same rule as for a field: no write constraint on read-only
        with self.assertRaises(ir.RegisterSchemaError):
            parse(doc(reg(body='<access>read-only</access>' + wc)))
        res = parse(doc(reg(body=wc)))
        self.assertIn('SVD-WRITE-CONSTRAINT-DROPPED', codes(res))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(reg(body='<writeConstraint><range><minimum>1'
                               '</minimum><maximum>0</maximum></range>'
                               '</writeConstraint>')))

    def test_write_constraint(self):
        good = fields(fld('A', bits(0, 4) + '<writeConstraint><writeAsRead>'
                          'true</writeAsRead></writeConstraint>'))
        res = parse(doc(reg(body=good)))
        f = res.peripheral('P').registers.registers[0].fields[0]
        self.assertEqual(f.write_constraint,
                         ir.WriteConstraint('write_as_read'))
        self.assertIn('SVD-WRITE-CONSTRAINT', codes(res))
        bad = (
            ('<range><minimum>3</minimum><maximum>1</maximum></range>',
             ir.SvdSchemaError),
            ('<range><minimum>0</minimum><maximum>16</maximum></range>',
             ir.SvdSchemaError),
            ('<writeAsRead>true</writeAsRead><useEnumeratedValues>true'
             '</useEnumeratedValues>', ir.SvdSchemaError),
            ('<useEnumeratedValues>true</useEnumeratedValues>',
             ir.RegisterSchemaError),
        )
        for body, exc in bad:
            xml = fields(fld('A', bits(0, 4) + '<writeConstraint>' + body +
                             '</writeConstraint>'))
            with self.assertRaises(exc, msg=body):
                parse(doc(reg(body=xml)))

    def test_enums(self):
        def ev(name, value):
            return (f'<enumeratedValue><name>{name}</name>{value}'
                    '</enumeratedValue>')
        enum = ('<enumeratedValues><usage>read</usage>' +
                ev('A', '<value>0</value>') + ev('B', '<value>#1</value>') +
                '</enumeratedValues>')
        res = parse(doc(reg(body=fields(fld('F', bits(0) + enum)))))
        e = res.peripheral('P').registers.registers[0].fields[0].enum
        self.assertEqual((e.name, e.usage, [v.value for v in e.values]),
                         ('F', 'read', [0, 1]))
        bad = (
            (ev('A', '<value>2</value>'), ir.SvdSchemaError),
            (ev('A', '<value>#1x</value>'), ir.UnsupportedSvdFeature),
            (ev('A', ''), ir.SvdSchemaError),
            (ev('A', '<value>0</value>') + ev('A', '<value>1</value>'),
             ir.DuplicateNameError),
        )
        for body, exc in bad:
            xml = '<enumeratedValues>' + body + '</enumeratedValues>'
            with self.assertRaises(exc, msg=body):
                parse(doc(reg(body=fields(fld('F', bits(0) + xml)))))
        two = '<enumeratedValues>' + ev('A', '<value>0</value>') + \
            '</enumeratedValues>'
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(reg(body=fields(fld('F', bits(0) + two + two)))))

    def test_unknown_element_warning(self):
        res = parse(doc(reg(body='<vendorThing>1</vendorThing>') +
                        reg('G', '0', '<alternateGroup>G</alternateGroup>'),
                        periph='<protection>s</protection>'))
        self.assertIn('SVD-UNKNOWN-ELEMENT', codes(res))
        self.assertIn('SVD-IGNORED-ELEMENT', codes(res))
        self.assertIn('SVD-ALTERNATE-REGISTER', codes(res))
        p = res.peripheral('P')
        self.assertEqual(([r.name for r in p.registers.registers],
                          [a.name for a in p.alternates]), (['R'], ['G']))

    def test_alternate_offsets(self):
        # an alternateGroup view over no register would describe a hole
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(reg('A', '0') +
                      reg('B', '0x40', '<alternateGroup>G</alternateGroup>')))
        self.assertIn('overlaps no register', str(cm.exception))
        # an alternateRegister must overlap the register it names
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(reg('A', '0') + reg('C', '4') + reg(
                'B', '4', '<alternateRegister>A</alternateRegister>')))
        self.assertIn('does not overlap', str(cm.exception))
        res = parse(doc(reg('A', '0') + reg(
            'B', '0', '<alternateRegister>A</alternateRegister>')))
        self.assertEqual([a.name for a in res.peripheral('P').alternates],
                         ['B'])


class TestDim(unittest.TestCase):

    def test_dim_index(self):
        body = ('<dim>3</dim><dimIncrement>4</dimIncrement>'
                '<dimIndex>A-C</dimIndex>')
        res = parse(doc(reg('R_%s', '0', body)))
        rr = res.peripheral('P').registers.registers
        self.assertEqual([(r.name, r.offset, r.array_index) for r in rr],
                         [('R_A', 0, (0,)), ('R_B', 4, (1,)),
                          ('R_C', 8, (2,))])
        body = ('<dim>2</dim><dimIncrement>4</dimIncrement>'
                '<dimIndex>lo, hi</dimIndex>')
        rr = parse(doc(reg('R%s', '0', body))).peripheral('P').registers
        self.assertEqual([r.name for r in rr.registers], ['Rlo', 'Rhi'])
        rr = parse(doc(reg('A[%s]', '0', '<dim>2</dim><dimIncrement>4'
                           '</dimIncrement>'))).peripheral('P').registers
        self.assertEqual([r.name for r in rr.registers], ['A[0]', 'A[1]'])

    def test_dim_errors(self):
        cases = (
            (reg('R%s', '0', '<dim>2</dim>'), ir.NormalizeError),
            (reg('R%s', '0', '<dim>2</dim><dimIncrement>4</dimIncrement>'
                 '<dimIndex>0-2</dimIndex>'), ir.SvdSchemaError),
            (reg('R%s', '0', '<dim>2</dim><dimIncrement>2</dimIncrement>'),
             ir.RegisterConflictError),
            (reg('R%s', '0'), ir.SvdSchemaError),
            (reg('R', '0', '<dimIncrement>4</dimIncrement>'),
             ir.SvdSchemaError),
            (reg('R%s', '0', '<dim>0</dim>'), ir.SvdSchemaError),
            ('<cluster><name>C%s</name><addressOffset>0</addressOffset>'
             '<dim>2</dim>' + reg() + '</cluster>', ir.NormalizeError),
            (reg('R', '0', fields(fld('F%s', bits(0) + '<dim>2</dim>'))),
             ir.NormalizeError),
            (reg('R', '0', fields(fld('F%s', bits(0, 2) + '<dim>2</dim>'
                                      '<dimIncrement>1</dimIncrement>'))),
             ir.RegisterConflictError),
        )
        for xml, exc in cases:
            with self.assertRaises(exc, msg=xml):
                parse(doc(xml))

    def test_stride_overlap_fixture(self):
        # the same overlap as a synthetic SVD file (R15 fixture)
        data = fixture('dim_overlap.svd')
        with self.assertRaises(ir.RegisterConflictError) as cm:
            svd.parse_svd(data, source_id='dim-overlap',
                          catalog_sha256=sha(data),
                          origin='dim_overlap.svd')
        self.assertIn('dim_overlap.svd:', cm.exception.at)

    def test_field_no_placeholder(self):
        xml = reg('R', '0', fields(fld('F', bits(0) + '<dim>2</dim>'
                                       '<dimIncrement>2</dimIncrement>')))
        res = parse(doc(xml))
        f = res.peripheral('P').registers.registers[0].fields
        self.assertEqual([(x.name, x.lsb) for x in f],
                         [('F[0]', 0), ('F[1]', 2)])
        self.assertIn('SVD-DIM-NO-PLACEHOLDER', codes(res))

    def test_uint64_wrap(self):
        top = '0xFFFFFFFFFFFFFFF8'
        # register range past 2**64-1 without address blocks
        with self.assertRaises(ir.SchemaError):
            parse(doc(peripherals=periph('P', top, '<registers>' +
                                         reg('R', '0x10') + '</registers>',
                                         block='')))
        with self.assertRaises(ir.SchemaError):
            parse(doc(peripherals=periph(
                'P', '0', '<registers>' + reg('R', hex((1 << 64) - 1)) +
                '</registers>', block='')))
        # dim stride and cluster concatenation
        with self.assertRaises(ir.SchemaError):
            parse(doc(peripherals=periph('P', top, '<registers>' + reg(
                'R%s', '0', '<dim>4</dim><dimIncrement>4</dimIncrement>') +
                '</registers>', block='')))
        cl = ('<cluster><name>C</name><addressOffset>0x8</addressOffset>' +
              reg() + '</cluster>')
        with self.assertRaises(ir.SchemaError):
            parse(doc(peripherals=periph('P', top, '<registers>' + cl +
                                         '</registers>', block='')))
        # baseAddress and address block
        with self.assertRaises(ir.SchemaError):
            parse(doc(peripherals=periph('P', hex(1 << 64), block='')))
        with self.assertRaises(ir.SchemaError):
            parse(doc(peripherals=periph(
                'P', top, block='<addressBlock><offset>0</offset><size>0x10'
                '</size><usage>registers</usage></addressBlock>')))
        # the last register of the address space is fine
        res = parse(doc(peripherals=periph('P', top, '<registers>' +
                                           reg('R', '4') + '</registers>',
                                           block='')))
        self.assertEqual(res.peripheral('P').registers.registers[0].offset, 4)

    def test_overlap_duplicates_blocks(self):
        with self.assertRaises(ir.RegisterConflictError):
            parse(doc(reg('A', '0') + reg('B', '2', '<size>16</size>')))
        # two registers at one offset
        with self.assertRaises(ir.RegisterConflictError):
            parse(doc(reg('A', '0', '<size>64</size>') + reg('B', '0') +
                      reg('C', '4', '<size>8</size>')))
        with self.assertRaises(ir.DuplicateNameError):
            parse(doc(reg('A', '0') + reg('A', '4')))
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(reg('A', '0xFE')))
        self.assertIn('outside the address blocks', str(cm.exception))
        # same names in different clusters are distinct
        cl = ('<cluster><name>C%s</name><addressOffset>0</addressOffset>'
              '<dim>2</dim><dimIncrement>4</dimIncrement>' + reg() +
              '</cluster>')
        rr = parse(doc(cl)).peripheral('P').registers.registers
        self.assertEqual([(r.cluster_path, r.offset) for r in rr],
                         [(('C0',), 0), (('C1',), 4)])
        # an unresolved alternateRegister is no alternate (U368): the
        # register stays in the normal form, at its document position,
        # with a warning, and the normal-form checks apply to it
        dangling = '<alternateRegister>NOPE</alternateRegister>'
        res = parse(doc(reg('A', '0') + reg('B', '8', dangling) +
                        reg('C', '4') +
                        reg('D', '4', '<alternateRegister>C'
                                      '</alternateRegister>')))
        p = res.peripheral('P')
        self.assertEqual([r.name for r in p.registers.registers],
                         ['A', 'B', 'C'])
        self.assertEqual([a.name for a in p.alternates], ['D'])
        unres = [d for d in res.diagnostics
                 if d.code == 'SVD-ALTERNATE-UNRESOLVED']
        self.assertEqual(len(unres), 1)
        self.assertIn('register[B]', unres[0].at)
        self.assertIn("'NOPE'", unres[0].message)
        self.assertEqual(codes(res).count('SVD-ALTERNATE-REGISTER'), 1)
        with self.assertRaises(ir.RegisterConflictError):
            parse(doc(reg('A', '0') + reg('B', '0', dangling)))
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(reg('B', '0xFE', dangling)))
        self.assertIn('outside the address blocks', str(cm.exception))
        # an empty alternateRegister names nothing: an alternate view
        # that must overlap a normal-form register, never unresolved
        empty = '<alternateRegister></alternateRegister>'
        res = parse(doc(reg('A', '0') + reg('E', '0', empty)))
        self.assertEqual([a.name for a in res.peripheral('P').alternates],
                         ['E'])
        self.assertNotIn('SVD-ALTERNATE-UNRESOLVED', codes(res))
        with self.assertRaises(ir.SvdSchemaError) as cm:
            parse(doc(reg('A', '0') + reg('E', '8', '<alternateRegister/>')))
        self.assertIn('overlaps no register', str(cm.exception))


class TestDerive(unittest.TestCase):

    def test_peripheral_cycle_missing_depth(self):
        cyc = (periph('A', '0x40000000', attrs=' derivedFrom="B"') +
               periph('B', '0x40001000', attrs=' derivedFrom="A"'))
        with self.assertRaises(ir.NormalizeError) as cm:
            parse(doc(peripherals=cyc))
        self.assertIn('cycle', str(cm.exception))
        with self.assertRaises(ir.NormalizeError):
            parse(doc(peripherals=periph('A', '0x40000000',
                                         attrs=' derivedFrom="Z"')))
        chain = periph('P0', '0x40000000', '<registers/>')
        for i in range(1, svd.MAX_DERIVE_DEPTH + 2):
            chain += periph(f'P{i}', hex(0x40000000 + i * 0x1000),
                            attrs=f' derivedFrom="P{i - 1}"')
        with self.assertRaises(ir.NormalizeError) as cm:
            parse(doc(peripherals=chain))
        self.assertIn('deeper', str(cm.exception))
        ok = periph('P0', '0x40000000', '<registers/>') + \
            periph('P1', '0x40001000', attrs=' derivedFrom="P0"')
        self.assertEqual(len(parse(doc(peripherals=ok)).peripherals), 2)

    def test_cycle_fixture(self):
        # the same cycle as a synthetic SVD file (R15 fixture)
        data = fixture('derived_cycle.svd')
        with self.assertRaises(ir.NormalizeError) as cm:
            svd.parse_svd(data, source_id='derived-cycle',
                          catalog_sha256=sha(data),
                          origin='derived_cycle.svd')
        self.assertIn('cycle', str(cm.exception))
        self.assertIn('derived_cycle.svd:', cm.exception.at)

    def test_register_and_field_targets(self):
        with self.assertRaises(ir.NormalizeError):
            parse(doc(reg('A', '0', attrs=' derivedFrom="B"') +
                      reg('B', '4', attrs=' derivedFrom="A"')))
        with self.assertRaises(ir.NormalizeError):
            parse(doc(reg('A', '0', attrs=' derivedFrom="NOPE"')))
        with self.assertRaises(ir.NormalizeError):
            parse(doc(reg('A', '0', attrs=' derivedFrom="Q.X"')))
        with self.assertRaises(ir.NormalizeError):
            parse(doc(reg(body=fields(fld('F', '<bitOffset>1</bitOffset>',
                                          ' derivedFrom="G"')))))
        enum = '<enumeratedValues derivedFrom="Missing"/>'
        with self.assertRaises(ir.NormalizeError):
            parse(doc(reg(body=fields(fld('F', bits(0) + enum)))))
        both = periph('A', '0x40000000', '<registers/>') + periph(
            'B', '0x40001000', '<derivedFrom>A</derivedFrom>',
            attrs=' derivedFrom="C"')
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(peripherals=both))

    def test_derived_cluster(self):
        cl = ('<cluster><name>A</name><addressOffset>0</addressOffset>'
              '<resetValue>0x7</resetValue>' + reg('R', '0') +
              reg('S', '4', '<size>16</size>') + '</cluster>'
              '<cluster derivedFrom="A"><name>B</name>'
              '<addressOffset>0x10</addressOffset></cluster>')
        rr = parse(doc(cl)).peripheral('P').registers.registers
        self.assertEqual([(r.cluster_path, r.name, r.offset, r.width,
                           r.reset) for r in rr],
                         [(('A',), 'R', 0, 32, 7), (('A',), 'S', 4, 16, 7),
                          (('B',), 'R', 0x10, 32, 7),
                          (('B',), 'S', 0x14, 16, 7)])
        with self.assertRaises(ir.NormalizeError):
            parse(doc('<cluster derivedFrom="Z"><name>B</name>'
                      '<addressOffset>0</addressOffset></cluster>'))

    def test_derived_inherits_dim(self):
        # CMSIS-SVD: the derived element copies every base element and
        # overrides only what it states, dim included
        base = reg('R%s', '0', '<dim>2</dim><dimIncrement>4</dimIncrement>')
        res = parse(doc(base + reg('X', '0x10', attrs=' derivedFrom="R%s"')))
        rr = res.peripheral('P').registers.registers
        self.assertEqual([(r.name, r.offset, r.array_index) for r in rr],
                         [('R0', 0, (0,)), ('R1', 4, (1,)),
                          ('X[0]', 0x10, (0,)), ('X[1]', 0x14, (1,))])
        self.assertIn('SVD-DIM-NO-PLACEHOLDER', codes(res))
        # restating dim overrides it
        res = parse(doc(base + reg('X', '0x10', '<dim>1</dim>',
                                   attrs=' derivedFrom="R%s"')))
        self.assertEqual([r.name for r in res.peripheral('P').registers
                          .registers][-1], 'X[0]')

    def test_interrupts_not_inherited(self):
        irq = '<interrupt><name>A</name><value>3</value></interrupt>'
        res = parse(doc(peripherals=periph('A', '0x40000000', irq) + periph(
            'B', '0x40001000', attrs=' derivedFrom="A"')))
        self.assertEqual(res.peripheral('B').interrupts, ())
        self.assertEqual(codes(res), ['SVD-INTERRUPTS-NOT-INHERITED'])
        res = parse(doc(peripherals=periph('A', '0x40000000', irq) + periph(
            'B', '0x40001000', irq.replace('A', 'B').replace('3', '4'),
            attrs=' derivedFrom="A"')))
        self.assertEqual(codes(res), [])

    def test_cross_peripheral_path(self):
        a = periph('A', '0x40000000', '<registers>' + reg(
            'R', '0', fields(fld('F', bits(0, 3)))) + '</registers>')
        b = periph('B', '0x40001000', '<registers>' + reg(
            'S', '0', attrs=' derivedFrom="A.R"') + reg(
            'T', '4', fields(fld('G', '<bitOffset>4</bitOffset>',
                                 ' derivedFrom="A.R.F"'))) + '</registers>')
        res = parse(doc(peripherals=a + b))
        rr = regs(res.peripheral('B'))
        self.assertEqual([(f.name, f.lsb, f.width)
                          for f in rr[(), 'S'].fields], [('F', 0, 3)])
        self.assertEqual([(f.name, f.lsb, f.width)
                          for f in rr[(), 'T'].fields], [('G', 4, 3)])


class TestPeripherals(unittest.TestCase):

    def test_duplicates_and_overlap(self):
        with self.assertRaises(ir.DuplicateNameError):
            parse(doc(peripherals=periph('A', '0x40000000') +
                      periph('A', '0x40001000')))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(peripherals=periph('A', '0x40000000') +
                      periph('B', '0x40000080')))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(peripherals=periph('A', '0x40000000', block='') +
                      periph('B', '0x40000000', block='')))
        alt = periph('A', '0x40000000') + periph(
            'B', '0x40000000', '<alternatePeripheral>A</alternatePeripheral>')
        res = parse(doc(peripherals=alt))
        self.assertEqual(res.peripheral('B').alternate_of, 'A')
        self.assertIn('SVD-ALTERNATE-PERIPHERAL', codes(res))

    def test_unsupported_peripheral_features(self):
        with self.assertRaises(ir.UnsupportedSvdFeature):
            parse(doc(periph='<dim>2</dim><dimIncrement>0x100'
                             '</dimIncrement>'))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(peripherals=periph(
                'A', '0x40000000', block='<addressBlock><offset>0</offset>'
                '<size>4</size><usage>magic</usage></addressBlock>')))

    def test_interrupts(self):
        irq = ('<interrupt><name>I</name><value>3</value></interrupt>')
        res = parse(doc(periph=irq + irq))
        self.assertEqual(res.peripheral('P').interrupts,
                         (svd.SvdInterrupt('I', 3),))
        self.assertIn('SVD-DUPLICATE-INTERRUPT', codes(res))
        with self.assertRaises(ir.DuplicateNameError):
            parse(doc(periph=irq + irq.replace('3', '4')))
        with self.assertRaises(ir.SvdSchemaError):
            parse(doc(periph='<interrupt><name>I</name></interrupt>'))


class TestCrossCheck(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.svd = parse(fixture('rich.svd'), 'rich.svd')

    def exp(self, *args, **kwargs):
        return svd.PeripheralExpectation(*args, **kwargs)

    def test_match(self):
        rep = svd.cross_check(self.svd, [
            self.exp('timer0', 0x40000000, 0x100, 'TIMER0',
                     (svd.IRQExpectation(5, 'TIMER0', 'nvic'),)),
            self.exp('usart9', 0x40009000, 0x400),
        ], controller='nvic')
        self.assertEqual(rep.matches, (svd.CrossCheckMatch(
            'timer0', 'TIMER0', 0x40000000),))
        self.assertEqual(rep.dts_only, ('usart9',))
        self.assertEqual(rep.svd_unmatched, ('TIMER1', 'UART0', 'UART1'))
        self.assertEqual(rep.svd_only, ())
        self.assertEqual([d.code for d in rep.diagnostics],
                         ['XCHK-SVD-UNMATCHED'] * 3)

    def test_mismatches(self):
        cases = (
            # base inside TIMER0 at another base
            [self.exp('t', 0x40000010)],
            # name hint names an SVD peripheral at another base
            [self.exp('t', 0x50000000, name='UART0')],
            # SVD register outside the expected window
            [self.exp('t', 0x40000000, 0x40)],
            # IRQ number not declared
            [self.exp('t', 0x40000000, irqs=(svd.IRQExpectation(7),))],
            # IRQ controller
            [self.exp('t', 0x40000000,
                      irqs=(svd.IRQExpectation(5, controller='gic'),))],
            # one SVD peripheral matched twice
            [self.exp('a', 0x40000000), self.exp('b', 0x40000000)],
        )
        for exps in cases:
            with self.assertRaises(ir.ImportMismatchError, msg=exps):
                svd.cross_check(self.svd, exps, controller='nvic')

    def test_warnings(self):
        rep = svd.cross_check(self.svd, [
            self.exp('t0', 0x40000000, 0x400, 'TMR0',
                     (svd.IRQExpectation(5, 'TIM0'),)),
            self.exp('t1', 0x40000400, 0x60),
            self.exp('u0', 0x40001000, irqs=(svd.IRQExpectation(20),)),
        ], svd_only=True)
        got = [d.code for d in rep.diagnostics]
        for code in ('XCHK-SIZE-SMALLER', 'XCHK-NAME-DRIFT',
                     'XCHK-IRQ-NAME-DRIFT', 'XCHK-SIZE-LARGER'):
            self.assertIn(code, got)
        self.assertEqual(rep.svd_only, ('UART1',))
        self.assertIn('XCHK-SVD-ONLY', got)
        self.assertNotIn('XCHK-SVD-UNMATCHED', got)

    def test_irq_unexpected_and_absent(self):
        # UART0 declares only IRQ 20; 22 is a mismatch
        with self.assertRaises(ir.ImportMismatchError):
            svd.cross_check(self.svd, [self.exp(
                'u0', 0x40001000, irqs=(svd.IRQExpectation(22),))])
        res = parse(doc(reg()))
        rep = svd.cross_check(res, [self.exp(
            'p', 0x40000000, irqs=(svd.IRQExpectation(9),))])
        self.assertEqual([d.code for d in rep.diagnostics],
                         ['XCHK-IRQ-NOT-IN-SVD'])
        irq = ('<interrupt><name>A</name><value>1</value></interrupt>'
               '<interrupt><name>B</name><value>2</value></interrupt>')
        rep = svd.cross_check(parse(doc(reg(), periph=irq)), [self.exp(
            'p', 0x40000000, irqs=(svd.IRQExpectation(1, 'A'),))])
        self.assertEqual([d.code for d in rep.diagnostics],
                         ['XCHK-IRQ-UNEXPECTED'])

    def test_svd_only_str(self):
        with self.assertRaises(TypeError):
            svd.cross_check(self.svd, [], svd_only='UART0')

    def test_svd_only_names(self):
        rep = svd.cross_check(self.svd, [], svd_only=['UART0'])
        self.assertEqual(rep.svd_only, ('UART0',))
        self.assertEqual(rep.svd_unmatched, ('TIMER0', 'TIMER1', 'UART1'))
        with self.assertRaises(ir.UnknownReferenceError):
            svd.cross_check(self.svd, [], svd_only=['NOPE'])
        with self.assertRaises(ir.UnknownReferenceError):
            svd.cross_check(self.svd, [self.exp('t', 0x40000000)],
                            svd_only=['TIMER0'])


class TestImmutability(unittest.TestCase):

    def test_frozen(self):
        res = parse(fixture('rich.svd'))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            res.peripherals = ()  # type: ignore[misc]
        p = res.peripherals[0]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.base = 0  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.registers.registers[0].reset = 1  # type: ignore[misc]
        for value in (res.peripherals, res.diagnostics, p.interrupts,
                      p.alternates, p.registers.registers,
                      p.registers.address_blocks,
                      p.registers.registers[0].fields):
            self.assertIsInstance(value, tuple)
        with self.assertRaises(TypeError):
            res.device.cpu['name'] = 'x'  # type: ignore[index]
        rep = svd.cross_check(res, [])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            rep.svd_only = ()  # type: ignore[misc]
        self.assertIsInstance(rep.svd_unmatched, tuple)

    def test_public_frozen_base(self):
        self.assertIn('FrozenValue', ir.__all__)
        for cls in (svd.SvdImport, svd.SvdDevice, svd.SvdPeripheral,
                    svd.SvdInterrupt, svd.PeripheralExpectation,
                    svd.IRQExpectation, svd.CrossCheckMatch,
                    svd.CrossCheckReport):
            self.assertTrue(issubclass(cls, ir.FrozenValue), cls)
        exp = svd.PeripheralExpectation('x', 0, irqs=[svd.IRQExpectation(1)])
        self.assertIsInstance(exp.irqs, tuple)
        with self.assertRaises(ir.SchemaError):
            svd.PeripheralExpectation('x', 0, irqs=[bytearray()])

    def test_independent_calls(self):
        data = fixture('rich.svd')
        a = parse(data)
        b = parse(data)
        self.assertEqual(a, b)
        self.assertIsNot(a, b)
        # a failing parse leaves no state behind
        with self.assertRaises(ir.SvdSchemaError):
            parse(fixture('malformed.svd'))
        self.assertEqual(parse(data), a)

    def test_no_mutable_module_state(self):
        for name, value in vars(svd).items():
            if name.startswith('__') or isinstance(value, types.ModuleType):
                continue
            self.assertNotIsInstance(value, (list, dict, set, bytearray),
                                     name)


@unittest.skipUnless(os.environ.get(STM32F405_ENV),
                     f'{STM32F405_ENV} not set (pinned STM32F405 SVD)')
class TestSTM32F405(unittest.TestCase):
    """The pinned STM32F405 SVD (D22), read from a local copy."""

    @classmethod
    def setUpClass(cls):
        cls.svd = svd.load_svd(os.environ[STM32F405_ENV],
                               source_id='stm32f405-svd',
                               catalog_sha256=STM32F405_SHA256)

    def test_device(self):
        dev = self.svd.device
        self.assertEqual((dev.name, dev.width, dev.endian,
                          dev.address_unit_bits), ('STM32F405', 32, 'little',
                                                   8))
        self.assertEqual(dev.cpu['name'], 'CM4')
        self.assertEqual(len(self.svd.peripherals), 91)

    def test_bases_and_interrupts(self):
        u2 = self.svd.peripheral('USART2')
        self.assertEqual(u2.base, 0x40004400)
        self.assertEqual(u2.derived_from, 'USART6')
        self.assertEqual([(i.name, i.value) for i in u2.interrupts],
                         [('USART2', 38)])
        i2c = self.svd.peripheral('I2C1')
        self.assertEqual(i2c.base, 0x40005400)
        self.assertEqual(i2c.address_blocks,
                         (ir.AddressBlock(0x40005400, 0x400, 'registers'),))
        self.assertEqual([(i.name, i.value) for i in i2c.interrupts],
                         [('I2C1_EV', 31), ('I2C1_ER', 32)])
        # GPIOD's base is written 0X40020C00 in the file
        self.assertEqual(self.svd.peripheral('GPIOD').base, 0x40020C00)

    def test_registers(self):
        u2 = regs(self.svd.peripheral('USART2'))
        sr = u2[(), 'SR']
        self.assertEqual((sr.offset, sr.width, sr.reset, sr.reset_mask),
                         (0x0, 32, 0x00C00000, 0xFFFFFFFF))
        txe = {f.name: f for f in sr.fields}['TXE']
        self.assertEqual((txe.lsb, txe.width, txe.access),
                         (7, 1, Access.RO))
        self.assertEqual(u2[(), 'CR1'].offset, 0x0C)
        rng = regs(self.svd.peripheral('RNG'))[(), 'CR']
        ie = {f.name: f for f in rng.fields}['IE']
        self.assertEqual((rng.access, ie.lsb, ie.width, ie.access),
                         (Access.RW, 3, 1, Access.RW))

    def test_derived_gpio(self):
        gpioi = self.svd.peripheral('GPIOI')
        for name in ('GPIOC', 'GPIOD', 'GPIOE', 'GPIOK'):
            p = self.svd.peripheral(name)
            self.assertEqual(p.derived_from, 'GPIOI')
            self.assertEqual(
                [(r.name, r.offset, r.reset, r.fields)
                 for r in p.registers.registers],
                [(r.name, r.offset, r.reset, r.fields)
                 for r in gpioi.registers.registers])
            self.assertEqual(p.address_blocks[0].size,
                             gpioi.address_blocks[0].size)

    def test_alternates_and_diagnostics(self):
        tim2 = self.svd.peripheral('TIM2')
        self.assertEqual([a.name for a in tim2.alternates],
                         ['CCMR1_Input', 'CCMR2_Input'])
        self.assertEqual({d.code for d in self.svd.diagnostics},
                         {'SVD-ACCESS-FROM-FIELDS', 'SVD-ALTERNATE-REGISTER',
                          'SVD-DUPLICATE-INTERRUPT',
                          'SVD-INTERRUPTS-NOT-INHERITED'})
        aff = [d for d in self.svd.diagnostics
               if d.code == 'SVD-ACCESS-FROM-FIELDS']
        self.assertEqual(len(aff), 118)
        self.assertTrue(all('rw taken' in d.message for d in aff))
        noirq = sorted(d.at.rsplit('[', 1)[1].rstrip(']')
                       for d in self.svd.diagnostics
                       if d.code == 'SVD-INTERRUPTS-NOT-INHERITED')
        self.assertEqual(noirq, ['I2S2ext', 'I2S3ext'])

    def test_cross_check_c_board(self):
        # hw/arm/stm32f405_soc.c: USART2 IRQ 38, TIM2 IRQ 28, SPI1 IRQ 35
        rep = svd.cross_check(self.svd, [
            svd.PeripheralExpectation(
                'usart2', 0x40004400, 0x400,
                irqs=(svd.IRQExpectation(38, controller='nvic'),)),
            svd.PeripheralExpectation(
                'timer2', 0x40000000, 0x400,
                irqs=(svd.IRQExpectation(28),)),
            svd.PeripheralExpectation(
                'spi1', 0x40013000, 0x400, irqs=(svd.IRQExpectation(35),)),
            svd.PeripheralExpectation('i2c1', 0x40005400, 0x400),
        ], controller='nvic')
        self.assertEqual([m.peripheral for m in rep.matches],
                         ['USART2', 'TIM2', 'SPI1', 'I2C1'])
        self.assertEqual(len(rep.svd_unmatched), 87)


if __name__ == '__main__':
    unittest.main()
