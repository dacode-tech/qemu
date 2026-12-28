#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The DTS/DTB importer (pyqemu E5 W2(b); D19, D63, D73).
#
# pyqemu.dts reads a flattened device tree (stdlib FDT reader) and
# imports a cached DtbArtifact into a partial MachineIR.  The tests build
# a synthetic DTB with a small stdlib writer (no binaries in the tree,
# D73), so the reader, importer, alias mapper and SVD cross-check cases
# always run.  A dtc-dependent compile-and-cache case is skipped when the
# system dtc (meson find_program('dtc', required: false), passed as
# PYQEMU_DTC) or cpp is absent.  Pure Python, no extension and no network.
#
# Usage: test_dts.py [unittest args]

"""The DTS/DTB importer (pyqemu E5 W2(b))."""

import base64
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python'),
                os.path.join(SRCDIR, 'python', 'wheels',
                             'qemu_qmp-0.0.6-py3-none-any.whl')]

# pylint: disable=wrong-import-position,missing-function-docstring
from pyqemu import catalogue as cat  # noqa: E402
from pyqemu import dts, svd  # noqa: E402
from pyqemu.construct import validate_machine  # noqa: E402
from pyqemu.ir import (AliasEntry, AliasLookupError,  # noqa: E402
                       ClockMapper, DtsCompileError, FrozenMap,
                       ImportMismatchError, IRQMapper, MMIOMapper,
                       PropExpr)

DTC = os.environ.get('PYQEMU_DTC') or shutil.which('dtc')
CPP = shutil.which('cpp')


# Synthetic stdlib FDT writer (D73)

def u32(*vals):
    return struct.pack(f'>{len(vals)}I', *vals) if vals else b''


def string(text):
    return text.encode() + b'\x00'


def strings(*items):
    return b''.join(string(s) for s in items)


class Node:
    def __init__(self, name, props=None, children=None):
        self.name = name
        self.props = props or {}
        self.children = children or []


def _pad4(buf, base_len=0):
    while (len(buf) - base_len) % 4:
        buf.append(0)


def build_dtb(root, memreserve=(), version=17):
    """Serialize ``root`` to an FDT (big-endian, header v16/v17)."""
    str_blob = bytearray()
    offsets = {}

    def nameoff(name):
        if name not in offsets:
            offsets[name] = len(str_blob)
            str_blob.extend(name.encode() + b'\x00')
        return offsets[name]

    struct_blob = bytearray()

    def emit(n):
        struct_blob.extend(struct.pack('>I', 1))
        base = len(struct_blob)
        struct_blob.extend(n.name.encode() + b'\x00')
        _pad4(struct_blob, base)
        for k, v in n.props.items():
            if not isinstance(v, bytes):
                raise TypeError(k)
            struct_blob.extend(struct.pack('>3I', 3, len(v), nameoff(k)))
            struct_blob.extend(v)
            _pad4(struct_blob)
        for c in n.children:
            emit(c)
        struct_blob.extend(struct.pack('>I', 2))

    emit(root)
    struct_blob.extend(struct.pack('>I', 9))
    rsv = bytearray()
    for addr, size in memreserve:
        rsv.extend(struct.pack('>2Q', addr, size))
    rsv.extend(struct.pack('>2Q', 0, 0))
    header = 40 if version >= 17 else 36
    off_rsv = (header + 7) & ~7
    off_struct = off_rsv + len(rsv)
    off_strings = off_struct + len(struct_blob)
    totalsize = off_strings + len(str_blob)
    out = bytearray(totalsize)
    out[0:4] = dts.FDT_MAGIC
    struct.pack_into('>I', out, 4, totalsize)
    struct.pack_into('>I', out, 8, off_struct)
    struct.pack_into('>I', out, 12, off_strings)
    struct.pack_into('>I', out, 16, off_rsv)
    struct.pack_into('>I', out, 20, version)
    struct.pack_into('>I', out, 24, 16)
    struct.pack_into('>I', out, 28, 0)
    struct.pack_into('>I', out, 32, len(str_blob))
    if version >= 17:
        struct.pack_into('>I', out, 36, len(struct_blob))
    out[off_rsv:off_rsv + len(rsv)] = rsv
    out[off_struct:off_struct + len(struct_blob)] = struct_blob
    out[off_strings:off_strings + len(str_blob)] = str_blob
    return bytes(out)


# Sample tree

GIC_PH = 1
CLK_PH = 2
RCC_PH = 3


def sample_root():
    return Node('', {
        'compatible': strings('acme,board', 'acme,soc'),
        'model': string('Acme Board'),
        '#address-cells': u32(1),
        '#size-cells': u32(1),
        'interrupt-parent': u32(GIC_PH),
    }, [
        Node('__symbols__', {
            'clk24': string('/clocks/clk24'),
            'intc': string('/soc/interrupt-controller@21000'),
            'uart0': string('/soc/serial@10000'),
            'rcc': string('/soc/rcc@50000'),
            'cpu0': string('/cpus/cpu@0'),
        }),
        Node('chosen', {
            'bootargs': string('console=ttyS0 root=/dev/mmcblk0p2'),
            'stdout-path': string('/soc/serial@10000'),
            'linux,initrd-start': u32(0x82000000),
        }),
        Node('cpus', {
            '#address-cells': u32(1), '#size-cells': u32(0),
        }, [
            Node('cpu@0', {
                'device_type': string('cpu'),
                'compatible': strings('arm,cortex-a7'),
                'reg': u32(0),
                'clocks': u32(CLK_PH),
            }),
            Node('cpu@1', {
                'device_type': string('cpu'),
                'compatible': strings('arm,cortex-a7'),
                'reg': u32(1),
            }),
            Node('cpu@2', {
                'device_type': string('cpu'),
                'compatible': strings('arm,cortex-a7'),
                'reg': u32(2),
                'status': string('disabled'),
            }),
        ]),
        Node('memory@80000000', {
            'device_type': string('memory'),
            'reg': u32(0x80000000, 0x40000000),
        }),
        Node('reserved-memory', {
            '#address-cells': u32(1), '#size-cells': u32(1),
            'ranges': b'',
        }, [
            Node('secmem@10000000', {
                'reg': u32(0x10000000, 0x100000),
                'no-map': b'',
            }),
            Node('shared@20000000', {
                'reg': u32(0x20000000, 0x20000),
                'reusable': b'',
            }),
        ]),
        Node('clocks', {}, [
            Node('clk24', {
                'compatible': strings('fixed-clock'),
                '#clock-cells': u32(0),
                'clock-frequency': u32(24000000),
                'phandle': u32(CLK_PH),
            }),
        ]),
        Node('soc', {
            'compatible': strings('simple-bus'),
            '#address-cells': u32(1), '#size-cells': u32(1),
            'ranges': u32(0, 0x40000000, 0x10000000),
        }, [
            Node('interrupt-controller@21000', {
                'compatible': strings('arm,cortex-a7-gic'),
                '#interrupt-cells': u32(3),
                'interrupt-controller': b'',
                'reg': u32(0x21000, 0x1000, 0x22000, 0x2000),
                'phandle': u32(GIC_PH),
            }),
            Node('serial@10000', {
                'compatible': strings('acme,uart', 'arm,pl011'),
                'reg': u32(0x10000, 0x400),
                'interrupts': u32(0, 37, 4),
                'clocks': u32(CLK_PH, RCC_PH, 0),
                'clock-names': strings('apb_pclk', 'ker'),
                'clock-frequency': u32(48000000),
                'barespeed': u32(24000000),
                'mode': string('smc'),
                'protected': b'',
            }),
            Node('timer', {
                'compatible': strings('arm,armv7-timer'),
                'interrupts': u32(1, 13, 0xf04, 1, 14, 0xf04,
                                   1, 11, 0xf04, 1, 10, 0xf04),
            }),
            Node('rcc@50000', {
                'compatible': strings('acme,rcc'),
                'reg': u32(0x50000, 0x1000),
                '#clock-cells': u32(1),
                'clock-output-names': strings('uart1', 'timer1'),
                'phandle': u32(RCC_PH),
            }),
            Node('spi@20000', {
                'compatible': strings('acme,spi'),
                'reg': u32(0x20000, 0x400),
                'interrupts': u32(0, 36, 4),
                'status': string('disabled'),
            }),
            Node('secure@30000', {
                'compatible': strings('acme,secure'),
                'reg': u32(0x30000, 0x400),
                'status': string('disabled'),
                'secure-status': string('okay'),
            }),
        ]),
    ])


MEMRESERVE = ((0x7f000000, 0x10000),)


def sample_dtb():
    return build_dtb(sample_root(), memreserve=MEMRESERVE)


ALIASES = (
    AliasEntry('arm,cortex-a7', 'qom', qom_type='cortex-a7-arm-cpu'),
    AliasEntry('arm,cortex-a7-gic', 'qom', qom_type='arm-gic',
               mmio=(MMIOMapper(0),
                     MMIOMapper(1, base_from='dts:reg[1]',
                                size_from='dts:reg[1]'))),
    AliasEntry('acme,uart', 'qom', qom_type='pl011',
               props={'freq': PropExpr(source='dts:u32:clock-frequency'),
                      'bare_freq': PropExpr(source='dts:barespeed'),
                      'mode': PropExpr(source='dts:mode'),
                      'mode2': PropExpr(source='dts:str:mode'),
                      'role': PropExpr(value='serial'),
                      'protected': PropExpr(source='dts:protected')},
               mmio=(MMIOMapper(0),),
               irq=(IRQMapper(output=0),),
               clocks=(ClockMapper(
                   input='apb_pclk', source_from='dts:clocks[0]',
                   period_mul=2),)),
    AliasEntry('arm,armv7-timer', 'qom', qom_type='armv7-timer',
               irq=(IRQMapper(output=0,
                              target_line_from='dts:interrupts[0]'),
                    IRQMapper(output=1,
                              target_line_from='dts:interrupts[1]'))),
    AliasEntry('acme,rcc', 'qom', qom_type='acme-rcc',
               mmio=(MMIOMapper(0),)),
)


VALIDATE_ALIASES = ALIASES + (
    AliasEntry('acme,secure', 'unimp', mmio=(MMIOMapper(0),)),
)


def make_entry(eid, kind='dts', sha=None, name=None):
    return cat.CatalogueEntry(
        eid, kind, 'https://example.invalid/' + (name or eid + '.dts'),
        'v1', sha or 'a' * 64, 1, 'GPL-2.0-or-later',
        'https://example.invalid/LICENSE', 'Example', 'synthetic test',
        'test', '2026-12-24', name or (eid + '.dts'))


def make_artifact(data, *, base_id='board-dts', overlay_id=None):
    inputs = [cat.ResolvedInput(make_entry(base_id), Path('/nonexistent/dt'),
                                'cache')]
    if overlay_id:
        inputs.append(cat.ResolvedInput(
            make_entry(overlay_id, 'overlay'),
            Path('/nonexistent/ov'), 'cache'))
    return cat.DtbArtifact(
        Path('/nonexistent/out.dtb'), 'k', FrozenMap({}), False,
        tuple(inputs), (), data)


# FDT reader tests

class TestFdtReader(unittest.TestCase):
    def test_nested_tree(self):
        data = sample_dtb()
        tree = dts.read_fdt(data)
        self.assertEqual(tree.version, 17)
        self.assertEqual(tree.root.path, '/')
        self.assertEqual(tree.root.prop_string('model'), 'Acme Board')
        self.assertEqual(tree.root.prop_strings('compatible'),
                         ('acme,board', 'acme,soc'))
        self.assertEqual(tree.root.prop_u32('#address-cells'), 1)
        self.assertEqual(tree.memreserve, MEMRESERVE)
        self.assertEqual(tree.symbols['uart0'], '/soc/serial@10000')
        self.assertEqual(tree.symbols['intc'],
                         '/soc/interrupt-controller@21000')
        u = tree.node('/soc/serial@10000')
        self.assertEqual(u.name, 'serial@10000')
        self.assertEqual(u.prop('compatible'), b'acme,uart\x00arm,pl011\x00')
        self.assertEqual(u.prop_u32s('reg'), (0x10000, 0x400))
        self.assertEqual(u.prop_u32s('interrupts'), (0, 37, 4))
        self.assertEqual(u.prop_strings('clock-names'),
                         ('apb_pclk', 'ker'))
        self.assertIsNone(u.prop_u32('missing'))
        self.assertEqual(
            tree.node('/soc/interrupt-controller@21000').phandle, GIC_PH)
        self.assertEqual(tree.node('/clocks/clk24').phandle, CLK_PH)
        # nested properties and phandles
        self.assertEqual(tree.node('/soc/timer').path, '/soc/timer')
        self.assertTrue(tree.node('/soc').child('rcc@50000'))
        self.assertIsNone(tree.node('/soc').child('nope'))
        self.assertEqual(
            tree.node('/soc/timer').prop_u32s('interrupts')[:4],
            (1, 13, 0xf04, 1))

    def test_v16_header(self):
        data = build_dtb(sample_root(), version=16)
        tree = dts.read_fdt(data)
        self.assertEqual(tree.version, 16)
        self.assertEqual(tree.node('/memory@80000000').prop_u32s('reg'),
                         (0x80000000, 0x40000000))

    def test_rejects_malformed(self):
        good = sample_dtb()
        off_struct = struct.unpack('>I', good[8:12])[0]
        off_strings = struct.unpack('>I', good[12:16])[0]
        size_strings = struct.unpack('>I', good[32:36])[0]
        bad_cases = []
        b = bytearray(good)
        b[0:4] = b'BAD!'
        bad_cases.append(bytes(b))
        bad_cases.append(good[:20])
        b = bytearray(good)
        struct.pack_into('>I', b, 4, len(good) + 1000)
        bad_cases.append(bytes(b))
        bad_cases.append(good[:-4])
        b = bytearray(good)
        struct.pack_into('>I', b, off_struct, 99)
        bad_cases.append(bytes(b))
        b = bytearray(good)
        struct.pack_into('>I', b, 20, 15)
        bad_cases.append(bytes(b))
        b = bytearray(good)
        # first root property nameoff is out of range
        struct.pack_into('>I', b, off_struct + 16, 0xffffff)
        bad_cases.append(bytes(b))
        b = bytearray(good)
        b[off_strings:off_strings + size_strings] = b'A' * size_strings
        bad_cases.append(bytes(b))
        # missing memreserve terminator: make it nonzero
        b = bytearray(good)
        off_rsv = struct.unpack('>I', good[16:20])[0]
        end = off_rsv + 16 * len(MEMRESERVE)
        struct.pack_into('>Q', b, end, 1)
        bad_cases.append(bytes(b))
        # two nodes with the same phandle
        root = sample_root()
        root.children[5].children[0].props['phandle'] = u32(GIC_PH)
        bad_cases.append(build_dtb(root, memreserve=MEMRESERVE))
        # phandle 0xffffffff is rejected
        root = sample_root()
        root.children[5].children[0].props['phandle'] = u32(0xffffffff)
        bad_cases.append(build_dtb(root, memreserve=MEMRESERVE))
        # bad property type access
        tree = dts.read_fdt(good)
        with self.assertRaises(DtsCompileError):
            tree.node('/soc/serial@10000').prop_string('reg')
        with self.assertRaises(DtsCompileError):
            tree.node('/soc/serial@10000').prop_u32('clock-names')
        for i, data in enumerate(bad_cases):
            with self.assertRaises(DtsCompileError, msg=f'case {i}'):
                dts.read_fdt(data)
        with self.assertRaises(TypeError):
            dts.read_fdt('not bytes')

    def test_suffix_shared_nameoff_and_duplicate_siblings(self):
        root = Node('', {
            'secure-status': b'', 'status': string('okay'),
        })
        data = bytearray(build_dtb(root))
        off_struct = struct.unpack('>I', data[8:12])[0]
        # root props: 'secure-status' at strings offset 0, then 'status';
        # point the second prop's nameoff at offset 7 inside the first
        # string (what dtc stringtable_insert does, accepted by libfdt).
        struct.pack_into('>I', data, off_struct + 28, 7)
        tree = dts.read_fdt(bytes(data))
        self.assertTrue(tree.root.has_prop('secure-status'))
        self.assertEqual(tree.root.prop_string('status'), 'okay')
        dup = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                   [Node('dev@0', {'compatible': strings('acme,x')}),
                    Node('dev@0', {'compatible': strings('acme,y')})])
        with self.assertRaises(DtsCompileError):
            dts.read_fdt(build_dtb(dup))

    def test_depth_cap(self):
        def chain(count):
            node = Node('leaf')
            for i in range(count):
                node = Node(f'level{i}', {}, [node])
            root = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                        [node])
            return build_dtb(root)
        tree = dts.read_fdt(chain(dts.MAX_FDT_DEPTH - 2))
        self.assertEqual(len(tree.nodes), dts.MAX_FDT_DEPTH)
        with self.assertRaises(DtsCompileError):
            dts.read_fdt(chain(dts.MAX_FDT_DEPTH - 1))
        with self.assertRaises(DtsCompileError):
            dts.read_fdt(chain(dts.MAX_FDT_DEPTH + 1))

    def test_zero_cell_ranges(self):
        # mid has #address-cells=0/#size-cells=0 and root #address-cells=0,
        # so its ranges entry width is zero cells (was ZeroDivisionError)
        root = Node('', {'#address-cells': u32(0), '#size-cells': u32(0)}, [
            Node('mid', {
                '#address-cells': u32(0), '#size-cells': u32(0),
                'ranges': u32(0),
            }, [
                Node('bus', {
                    '#address-cells': u32(1), '#size-cells': u32(1),
                    'ranges': u32(0, 0x1000),
                }, [
                    Node('dev@0', {
                        'compatible': strings('acme,x'),
                        'reg': u32(0, 0x100),
                    }),
                ]),
            ]),
        ])
        with self.assertRaises(DtsCompileError):
            dts.import_dtb(make_artifact(build_dtb(root)))


# Importer tests

class TestFdtWriter(unittest.TestCase):
    """The stdlib FDT writer, editor and boot fixups (D69, D73)."""

    def test_round_trip(self):
        data = sample_dtb()
        tree = dts.read_fdt(data)
        out = dts.write_fdt(tree)
        # the synthetic writer's layout is write_fdt's: byte-identical
        self.assertEqual(out, data)
        self.assertEqual(dts.read_fdt(out), tree)
        self.assertEqual(dts.read_fdt(out).memreserve, MEMRESERVE)
        # a v16 blob is written as v17; the tree is otherwise the same
        v16 = dts.read_fdt(build_dtb(sample_root(), version=16))
        self.assertEqual(v16.version, 16)
        again = dts.read_fdt(dts.write_fdt(v16))
        self.assertEqual(again.version, 17)
        self.assertEqual(again.root, v16.root)
        with self.assertRaises(TypeError):
            dts.write_fdt(data)

    def test_editor_keeps_the_rest(self):
        tree = dts.read_fdt(sample_dtb())
        ed = dts.FdtEditor(tree)
        ed.set_prop('/chosen', 'bootargs', string('quiet'))
        ed.set_prop('/soc/serial@10000', 'extra', u32(7))
        self.assertTrue(ed.del_prop('/chosen', 'stdout-path'))
        self.assertFalse(ed.del_prop('/chosen', 'nope'))
        ed.add_node('/soc/new@1')
        ed.set_prop('/soc/new@1', 'reg', u32(1, 2))
        self.assertTrue(ed.del_node('/soc/rcc@50000'))
        self.assertFalse(ed.del_node('/soc/nope'))
        self.assertFalse(ed.del_node('/nope/deeper'))
        self.assertEqual(ed.prop('/chosen', 'bootargs'), string('quiet'))
        self.assertTrue(ed.has_node('/soc/new@1'))
        self.assertEqual(ed.children('/cpus'), ('cpu@0', 'cpu@1', 'cpu@2'))
        # the RCC's clock consumer keeps its now dangling phandle cell:
        # the editor does not chase references, only __symbols__
        new = ed.tree()
        self.assertEqual(dts.read_fdt(dts.write_fdt(new)), new)
        self.assertNotIn('rcc', new.symbols)
        self.assertNotIn('/soc/rcc@50000', new.nodes)
        chosen = new.node('/chosen')
        self.assertEqual(list(chosen.properties),
                         ['bootargs', 'linux,initrd-start'])
        serial = new.node('/soc/serial@10000')
        self.assertEqual(list(serial.properties)[-1], 'extra')
        self.assertEqual(new.node('/soc').children[-1].name, 'new@1')
        self.assertEqual(new.node('/soc/new@1').path, '/soc/new@1')
        for path, node in tree.nodes.items():
            if path == '/' or \
                    path.startswith(('/chosen', '/soc', '/__symbols__')):
                continue
            self.assertEqual(new.node(path), node, path)
        # the source tree is untouched
        self.assertEqual(tree, dts.read_fdt(sample_dtb()))

    def test_editor_errors(self):
        ed = dts.FdtEditor(dts.read_fdt(sample_dtb()))
        for fn, args in ((ed.set_prop, ('/nope', 'a', b'')),
                         (ed.set_prop, ('/chosen', '', b'')),
                         (ed.set_prop, ('/chosen', 'a\x00b', b'')),
                         (ed.add_node, ('/chosen',)),
                         (ed.add_node, ('/nope/x',)),
                         (ed.add_node, ('/soc/',)),
                         (ed.del_node, ('/',)),
                         (ed.add_node, ('new',)),
                         (ed.del_node, ('chosen',)),
                         (ed.add_node, (None,)),
                         (ed.prop, ('chosen', 'bootargs'))):
            with self.assertRaises(DtsCompileError, msg=(fn, args)):
                fn(*args)
        # a refused relative path changed nothing
        self.assertTrue(ed.has_node('/chosen'))
        self.assertFalse(ed.has_node('/new'))
        with self.assertRaises(TypeError):
            ed.set_prop('/chosen', 'a', 'str')
        with self.assertRaises(TypeError):
            dts.FdtEditor(sample_dtb())
        # a duplicate phandle is caught when the tree is frozen
        ed.set_prop('/soc/serial@10000', 'phandle', u32(GIC_PH))
        with self.assertRaises(DtsCompileError):
            ed.tree()

    def test_fixup_boot_fdt(self):
        tree = dts.read_fdt(sample_dtb())
        out = dts.fixup_boot_fdt(tree, memory=(0xc000_0000, 0x2000_0000),
                                 cmdline='console=ttySTM0',
                                 initrd=(0xc800_0000, 0x1234))
        chosen = out.node('/chosen')
        self.assertEqual(chosen.prop_string('bootargs'), 'console=ttySTM0')
        self.assertEqual(chosen.prop_u32('linux,initrd-start'), 0xc8000000)
        self.assertEqual(chosen.prop_u32('linux,initrd-end'), 0xc8001234)
        self.assertEqual(chosen.prop_string('stdout-path'),
                         '/soc/serial@10000')
        self.assertNotIn('/memory@80000000', out.nodes)
        mem = out.node('/memory@c0000000')
        self.assertEqual(mem.prop_string('device_type'), 'memory')
        self.assertEqual(mem.prop_u32s('reg'), (0xc0000000, 0x20000000))
        for path, node in tree.nodes.items():
            if path in ('/', '/chosen', '/memory@80000000'):
                continue
            self.assertEqual(out.node(path), node, path)
        self.assertEqual(out.memreserve, tree.memreserve)
        self.assertEqual(dts.read_fdt(dts.write_fdt(out)), out)
        # None keeps bootargs and drops a stale initrd range; /chosen
        # and the memory node are added to a tree that has neither
        kept = dts.fixup_boot_fdt(tree)
        self.assertEqual(kept.node('/chosen').prop_string('bootargs'),
                         'console=ttyS0 root=/dev/mmcblk0p2')
        self.assertFalse(kept.node('/chosen').has_prop('linux,initrd-start'))
        self.assertIn('/memory@80000000', kept.nodes)
        bare = dts.read_fdt(build_dtb(Node('', {
            '#address-cells': u32(2), '#size-cells': u32(2)}, [
                Node('memory', {'reg': u32(0, 0, 0, 1)}),
                Node('memory@1', {'reg': u32(0, 1, 0, 1)})])))
        out = dts.fixup_boot_fdt(bare, memory=(0x1_0000_0000, 0x1000),
                                 cmdline='', initrd=(0x1_0000_0000, 0x10))
        self.assertEqual([c.name for c in out.root.children],
                         ['memory@100000000', 'chosen'])
        self.assertEqual(out.node('/memory@100000000').prop_u32s('reg'),
                         (1, 0, 0, 0x1000))
        self.assertEqual(out.node('/chosen').prop('bootargs'), b'\x00')
        self.assertEqual(out.node('/chosen').prop_u32s('linux,initrd-end'),
                         (1, 0x10))

    def test_fixup_errors(self):
        tree = dts.read_fdt(sample_dtb())
        for kw in ({'memory': (0x1_0000_0000, 0x1000)},
                   {'memory': (0, 0x1_0000_0000)},
                   {'initrd': (0xffff_f000, 0x2000)}):
            with self.assertRaises(DtsCompileError, msg=kw):
                dts.fixup_boot_fdt(tree, **kw)
        for props in ({}, {'#address-cells': u32(1)},
                      {'#address-cells': u32(0), '#size-cells': u32(1)},
                      {'#address-cells': u32(3), '#size-cells': u32(1)}):
            with self.assertRaises(DtsCompileError, msg=props):
                dts.fixup_boot_fdt(dts.read_fdt(build_dtb(Node('', props))))


class TestImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.artifact = make_artifact(sample_dtb())
        cls.imp = dts.import_dtb(
            cls.artifact, ALIASES, boot_kernel='/fw/Image',
            boot_initrd='/fw/initrd.gz')
        cls.m = cls.imp.machine

    def dev(self, name):
        return next(d for d in self.m.devices if d.id == name)

    def test_top_and_provenance(self):
        m = self.m
        self.assertEqual(m.name, 'Acme_Board')
        self.assertEqual(m.target, 'arm')
        self.assertEqual(m.compatible, ('acme,board', 'acme,soc'))
        self.assertEqual(m.description, 'Acme Board')
        self.assertEqual([(s.catalog_id, s.kind) for s in m.sources],
                         [('board-dts', 'dts')])
        self.assertEqual(self.imp.dtb, self.artifact)
        self.assertEqual(self.imp.node_map['/soc/serial@10000'], 'uart0')
        self.assertEqual(self.imp.node_map['/soc/interrupt-controller@21000'],
                         'intc')
        self.assertEqual(self.imp.node_map['/memory@80000000'],
                         'memory_80000000')
        u = self.dev('uart0')
        self.assertEqual((u.provenance.source, u.provenance.source_id,
                          u.provenance.location),
                         ('dts', 'board-dts', '/soc/serial@10000'))
        self.assertEqual(u.provenance.catalog_sha256, 'a' * 64)

    def test_cpus_and_memory(self):
        cpus = [d for d in self.m.devices if d.role == 'cpu']
        self.assertEqual([c.id for c in cpus], ['cpu0', 'cpu_1'])
        self.assertEqual(cpus[0].compatible, ('arm,cortex-a7',))
        self.assertEqual((cpus[0].impl, cpus[0].qom_type),
                         ('qom', 'cortex-a7-arm-cpu'))
        self.assertEqual(cpus[0].clock_in, {})
        self.assertIn('DTS-CPU-CLOCK',
                      [d.code for d in self.imp.diagnostics])
        self.assertNotIn('/cpus/cpu@2', self.imp.node_map)
        self.assertIn('DTS-CPU-REG', [d.code for d in self.imp.diagnostics])
        mem = {n.id: n for n in self.m.memory}
        self.assertEqual(mem['memory_80000000'].base, 0x80000000)
        self.assertEqual(mem['memory_80000000'].size, 0x40000000)
        self.assertEqual(mem['memory_80000000'].priority, 0)
        self.assertEqual(mem['secmem_10000000'].priority, 1)
        self.assertEqual(mem['secmem_10000000'].base, 0x10000000)
        self.assertEqual(mem['secmem_10000000'].size, 0x100000)
        self.assertEqual(mem['shared_20000000'].size, 0x20000)
        self.assertEqual(mem['memreserve_0'].base, 0x7f000000)
        self.assertEqual(mem['memreserve_0'].size, 0x10000)
        self.assertEqual(mem['memreserve_0'].priority, 1)

    def test_reg_translation_and_alias_mmio(self):
        gic = self.dev('intc')
        self.assertEqual((gic.impl, gic.qom_type), ('qom', 'arm-gic'))
        self.assertEqual([(m.region, m.base, m.size) for m in gic.mmio],
                         [(0, 0x40021000, 0x1000),
                          (1, 0x40022000, 0x2000)])
        u = self.dev('uart0')
        self.assertEqual((u.impl, u.qom_type), ('qom', 'pl011'))
        self.assertEqual([(m.region, m.base, m.size) for m in u.mmio],
                         [(0, 0x40010000, 0x400)])
        self.assertEqual(u.props, {
            'freq': 48000000, 'bare_freq': 24000000,
            'mode': 'smc', 'mode2': 'smc',
            'role': 'serial', 'protected': True})
        self.assertIsInstance(u.props['bare_freq'], int)
        self.assertIsInstance(u.props['mode'], str)
        rcc = self.dev('rcc')
        self.assertEqual([(m.region, m.base, m.size) for m in rcc.mmio],
                         [(0, 0x40050000, 0x1000)])
        self.assertEqual([(r.base, r.size)
                          for r in self.imp.regs['uart0']],
                         [(0x40010000, 0x400)])
        self.assertEqual(self.dev('secure_30000').enabled, True)
        self.assertIsNone(self.dev('secure_30000').impl)

    def test_interrupts_gic(self):
        dec = self.imp.interrupts['uart0']
        self.assertEqual(len(dec), 1)
        d = dec[0]
        self.assertEqual((d.kind, d.number, d.irq_id, d.flags, d.line,
                          d.controller),
                         ('spi', 37, 69, 4, 37, 'intc'))
        links = {l.id: l for l in self.m.irq_links}
        self.assertEqual(links['uart0.irq0'].source.device, 'uart0')
        self.assertEqual(links['uart0.irq0'].source.line, 0)
        self.assertEqual(links['uart0.irq0'].target.device, 'intc')
        self.assertEqual(links['uart0.irq0'].target.line, 37)
        tdec = self.imp.interrupts['timer']
        self.assertEqual([(x.kind, x.number, x.irq_id, x.line)
                          for x in tdec],
                         [('ppi', 13, 29, 1037),
                          ('ppi', 14, 30, 1038),
                          ('ppi', 11, 27, 1035),
                          ('ppi', 10, 26, 1034)])
        self.assertTrue(all(x.cpu_mask == 0xf for x in tdec))
        tlinks = [l for l in self.m.irq_links if l.source.device == 'timer']
        self.assertEqual([(l.id, l.source.line, l.target.line)
                          for l in tlinks],
                         [('timer.irq0', 0, 1037),
                          ('timer.irq1', 1, 1038)])
        ctl = next(c for c in self.m.controllers if c.id == 'intc')
        self.assertEqual((ctl.device, ctl.num_lines), ('intc', 1039))

    def test_clocks(self):
        u = self.dev('uart0')
        self.assertIn('ker', u.clock_in)
        self.assertEqual((u.clock_in['ker'].device,
                          u.clock_in['ker'].output), ('rcc', 'uart1'))
        self.assertEqual(u.clock_in['apb_pclk'].device, None)
        derived = next(c for c in self.m.clocks
                       if c.id == 'uart0.apb_pclk')
        self.assertEqual((derived.kind, derived.source, derived.period_mul,
                          derived.period_div), ('derived', 'clk24', 2, 1))
        fixed = next(c for c in self.m.clocks if c.id == 'clk24')
        self.assertEqual((fixed.kind, fixed.hz), ('source', 24000000))
        self.assertEqual(self.imp.node_map['/clocks/clk24'], 'clk24')

    def test_status_and_diagnostics(self):
        self.assertNotIn('/soc/spi@20000', self.imp.node_map)
        codes = [d.code for d in self.imp.diagnostics]
        self.assertIn('DTS-NODE-DISABLED', codes)
        self.assertIn('DTS-SECURE-ONLY', codes)
        # No per-view split: secure-only stays in the partial IR (W4).
        self.assertEqual(self.m.views, ())
        self.assertIn('DTS-RESERVED-NOMAP', codes)
        self.assertIn('DTS-CHOSEN-INITRD', codes)
        disabled = [d for d in self.imp.diagnostics
                    if d.code == 'DTS-NODE-DISABLED']
        self.assertTrue(any(d.at == '/soc/spi@20000' for d in disabled))
        self.assertFalse(any(d.at == '/soc/secure@30000' for d in disabled))

    def test_chosen_boot(self):
        b = self.m.boot
        self.assertEqual(b.mode, 'direct')
        self.assertEqual(b.entry_cpu, 'cpu0')
        self.assertEqual(b.direct.kernel, '/fw/Image')
        self.assertEqual(b.direct.initrd, '/fw/initrd.gz')
        self.assertEqual(b.direct.cmdline,
                         'console=ttyS0 root=/dev/mmcblk0p2')
        self.assertEqual((b.direct.dtb.catalog_id, b.direct.dtb.kind),
                         ('board-dts', 'dts'))
        self.assertIsNone(b.direct.psci_conduit)
        self.assertEqual(b.provenance.location, '/chosen')

    def test_boot_without_kernel_warns(self):
        imp = dts.import_dtb(self.artifact, ALIASES)
        self.assertIn('DTS-BOOT-KERNEL-MISSING',
                      [d.code for d in imp.diagnostics])
        self.assertIsNone(imp.machine.boot)

    def test_cached_artifact_reuse(self):
        # Two DtbArtifact values with the same bytes and catalogue input,
        # different cache paths/keys/rebuilt flags, import identically.
        a = dts.import_dtb(self.artifact, ALIASES, boot_kernel='/fw/Image')
        data = sample_dtb()
        other = cat.DtbArtifact(
            Path('/elsewhere/cache/dtb/board-dts/key/out.dtb'), 'other',
            FrozenMap({}), True, self.artifact.inputs, (), data)
        b = dts.import_dtb(other, ALIASES, boot_kernel='/fw/Image')
        self.assertEqual(a.machine, b.machine)
        self.assertEqual(b.machine.sources[0].catalog_id, 'board-dts')
        u = next(d for d in b.machine.devices if d.id == 'uart0')
        self.assertEqual((u.provenance.source_id,
                          u.provenance.catalog_sha256),
                         ('board-dts', 'a' * 64))

    def test_overlay_source(self):
        art = make_artifact(sample_dtb(), overlay_id='board-ov')
        imp = dts.import_dtb(art, ALIASES, boot_kernel='/fw/Image')
        self.assertEqual([(s.catalog_id, s.kind) for s in
                          imp.machine.sources],
                         [('board-dts', 'dts'), ('board-ov', 'overlay')])

    def test_alias_errors(self):
        u_node = Node('serial@10000', {
            'compatible': strings('acme,uart'),
            'reg': u32(0x10000, 0x400),
            'interrupts': u32(0, 37, 4),
            'clock-frequency': u32(48000000),
        })

        def one(alias):
            root = Node('', {
                '#address-cells': u32(1), '#size-cells': u32(1),
                'interrupt-parent': u32(1),
            }, [
                Node('interrupt-controller@0', {
                    'compatible': strings('arm,cortex-a7-gic'),
                    '#interrupt-cells': u32(3),
                    'interrupt-controller': b'', 'phandle': u32(1),
                }),
                u_node,
            ])
            if isinstance(alias, AliasEntry):
                alias = (alias,)
            return dts.import_dtb(make_artifact(build_dtb(root)), alias)

        with self.assertRaises(DtsCompileError):
            one(AliasEntry('acme,uart', 'qom', qom_type='pl011',
                           mmio=(MMIOMapper(0, base_from='dts:nope'),)))
        with self.assertRaises(DtsCompileError):
            one(AliasEntry('acme,uart', 'qom', qom_type='pl011',
                           irq=(IRQMapper(0, cells='unknown-decoder'),)))
        with self.assertRaises(ImportMismatchError):
            one(AliasEntry('acme,uart', 'qom', qom_type='pl011',
                           irq=(IRQMapper(0, controller='other'),)))
        with self.assertRaises(DtsCompileError):
            one(AliasEntry('acme,uart', 'qom', qom_type='pl011',
                           clocks=(ClockMapper('ker', source_from='dts:x'),)))
        with self.assertRaises(DtsCompileError):
            one(AliasEntry('acme,uart', 'qom', qom_type='pl011',
                           props={'x': PropExpr(source='dts:nope')}))
        # ambiguous alias entries
        with self.assertRaises(AliasLookupError):
            one((AliasEntry('acme,uart', 'unimp'),
                 AliasEntry('acme,uart', 'unimp')))

    def test_unsupported_shapes(self):
        def imp(root):
            return dts.import_dtb(make_artifact(build_dtb(root)))

        # unsupported interrupt controller
        root = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                    [Node('intc', {
                        'compatible': strings('arm,nvic'),
                        '#interrupt-cells': u32(2),
                        'interrupt-controller': b'', 'phandle': u32(1),
                    }),
                     Node('dev', {'compatible': strings('acme,x'),
                                  'interrupts': u32(1, 5)})])
        # child must inherit interrupt parent via node property
        root.children[1].props['interrupt-parent'] = u32(1)
        with self.assertRaises(DtsCompileError):
            imp(root)
        # interrupts-extended unsupported
        root = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                    [Node('intc', {
                        'compatible': strings('arm,gic-400'),
                        '#interrupt-cells': u32(3),
                        'interrupt-controller': b'', 'phandle': u32(1),
                    }),
                     Node('dev', {'compatible': strings('acme,x'),
                                  'interrupts-extended': u32(1, 0, 5, 4)})])
        with self.assertRaises(DtsCompileError):
            imp(root)
        # reg not covered by ranges
        root = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                    [Node('soc', {
                        '#address-cells': u32(1), '#size-cells': u32(1),
                        'ranges': u32(0, 0x40000000, 0x1000),
                    }, [Node('dev@5000', {
                        'compatible': strings('acme,x'),
                        'reg': u32(0x5000, 0x100),
                    })])])
        with self.assertRaises(DtsCompileError):
            imp(root)
        # malformed reg length
        root = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                    [Node('dev@0', {'compatible': strings('acme,x'),
                                    'reg': u32(0)})])
        with self.assertRaises(DtsCompileError):
            imp(root)
        # unresolved clock phandle
        root = Node('', {'#address-cells': u32(1), '#size-cells': u32(1)},
                    [Node('dev', {'compatible': strings('acme,x'),
                                  'clocks': u32(9)})])
        with self.assertRaises(DtsCompileError):
            imp(root)


def _mini_root(props=None, children=None):
    base = {'#address-cells': u32(1), '#size-cells': u32(1)}
    if props:
        base.update(props)
    return Node('', base, children or [])


class TestImportRegressions(unittest.TestCase):
    """Regression cases from the U352 review."""

    def test_validate_machine_irq_out_and_refs(self):
        imp = dts.import_dtb(make_artifact(sample_dtb()), VALIDATE_ALIASES,
                             boot_kernel='/fw/Image')
        validate_machine(imp.machine)
        u = next(d for d in imp.machine.devices if d.id == 'uart0')
        self.assertEqual([(o.name, o.line) for o in u.irq_out],
                         [('irq0', 0)])
        t = next(d for d in imp.machine.devices if d.id == 'timer')
        self.assertEqual([(o.name, o.line) for o in t.irq_out],
                         [('irq0', 0), ('irq1', 1)])

    def test_disabled_clock_provider_preserves_indices(self):
        root = _mini_root({}, [
            Node('clocks', {}, [
                Node('clk-off', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(0),
                    'clock-frequency': u32(1000),
                    'phandle': u32(2),
                    'status': string('disabled'),
                }),
                Node('clk24', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(0),
                    'clock-frequency': u32(24000000),
                    'phandle': u32(3),
                }),
            ]),
            Node('dev', {
                'compatible': strings('acme,dev'),
                'clocks': u32(2, 3),
                'clock-names': strings('offclk', 'main'),
            }),
        ])
        imp = dts.import_dtb(make_artifact(build_dtb(root)))
        dev = next(d for d in imp.machine.devices if d.id == 'dev')
        self.assertEqual(list(dev.clock_in), ['main'])
        self.assertEqual(dev.clock_in['main'].clock, 'clk24')
        self.assertEqual([c.id for c in imp.machine.clocks], ['clk24'])
        codes = [d.code for d in imp.diagnostics]
        self.assertIn('DTS-CLOCK-DISABLED', codes)
        self.assertNotIn('/clocks/clk-off', imp.node_map)

    def test_disabled_clock_provider_cells_validated(self):
        root = _mini_root({}, [
            Node('clocks', {}, [
                Node('clk-off2', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(2),
                    'clock-frequency': u32(1000),
                    'phandle': u32(2),
                    'status': string('disabled'),
                }),
            ]),
            Node('dev', {
                'compatible': strings('acme,dev'),
                'clocks': u32(2, 7, 8),
            }),
        ])
        with self.assertRaises(DtsCompileError):
            dts.import_dtb(make_artifact(build_dtb(root)))
        # a disabled 1-cell provider consumes its argument cell and the
        # next phandle is still parsed as a second reference
        root = _mini_root({}, [
            Node('clocks', {}, [
                Node('clk-off1', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(1),
                    'clock-frequency': u32(1000),
                    'phandle': u32(2),
                    'status': string('disabled'),
                }),
                Node('clk24', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(0),
                    'clock-frequency': u32(24000000),
                    'phandle': u32(3),
                }),
            ]),
            Node('dev', {
                'compatible': strings('acme,dev'),
                'clocks': u32(2, 0, 3),
                'clock-names': strings('offclk', 'main'),
            }),
        ])
        imp = dts.import_dtb(make_artifact(build_dtb(root)))
        dev = next(d for d in imp.machine.devices if d.id == 'dev')
        self.assertEqual(list(dev.clock_in), ['main'])
        self.assertEqual(dev.clock_in['main'].clock, 'clk24')

    def test_non_cpus_cpu_node_clocks(self):
        root = _mini_root({}, [
            Node('clocks', {}, [
                Node('clk24', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(0),
                    'clock-frequency': u32(24000000),
                    'phandle': u32(2),
                }),
            ]),
            Node('rogue-cpu', {
                'device_type': string('cpu'),
                'compatible': strings('arm,cortex-a7'),
                'clocks': u32(2),
            }),
        ])
        imp = dts.import_dtb(make_artifact(build_dtb(root)))
        rogue = next(d for d in imp.machine.devices
                     if d.id == 'rogue-cpu')
        self.assertEqual(rogue.role, 'cpu')
        self.assertEqual(rogue.clock_in, {})
        self.assertIn('DTS-CPU-CLOCK',
                      [d.code for d in imp.diagnostics])

    def test_disabled_interrupt_controller_skipped(self):
        root = _mini_root({}, [
            Node('intc', {
                'compatible': strings('arm,gic-400'),
                '#interrupt-cells': u32(3),
                'interrupt-controller': b'',
                'reg': u32(0x1000, 0x1000),
                'phandle': u32(1),
                'status': string('disabled'),
            }),
            Node('dev', {
                'compatible': strings('acme,dev'),
                'reg': u32(0x2000, 0x100),
                'interrupt-parent': u32(1),
                'interrupts': u32(0, 37, 4),
            }),
        ])
        alias = (AliasEntry('acme,dev', 'unimp',
                            mmio=(MMIOMapper(0),),
                            irq=(IRQMapper(0),)),)
        imp = dts.import_dtb(make_artifact(build_dtb(root)), alias)
        self.assertEqual(imp.machine.controllers, ())
        self.assertEqual(imp.machine.irq_links, ())
        dev = next(d for d in imp.machine.devices if d.id == 'dev')
        self.assertEqual(dev.irq_out, ())
        self.assertIn('DTS-IRQ-CONTROLLER-DISABLED',
                      [d.code for d in imp.diagnostics])

    def test_bus_child_with_size_cells_zero(self):
        root = _mini_root({}, [
            Node('soc', {
                'compatible': strings('simple-bus'),
                '#address-cells': u32(1), '#size-cells': u32(1),
                'ranges': b'',
            }, [
                Node('i2c@10000', {
                    'compatible': strings('acme,i2c'),
                    'reg': u32(0x10000, 0x1000),
                    '#address-cells': u32(1), '#size-cells': u32(0),
                }, [
                    Node('pmic@33', {
                        'compatible': strings('st,stpmic1'),
                        'reg': u32(0x33),
                    }),
                ]),
            ]),
        ])
        imp = dts.import_dtb(make_artifact(build_dtb(root)))
        pmic = next(d for d in imp.machine.devices if d.id == 'pmic_33')
        self.assertEqual(pmic.compatible, ('st,stpmic1',))
        self.assertIsNone(imp.regs.get('pmic_33'))
        self.assertIsNone(pmic.bus_address)
        self.assertEqual(imp.machine.buses, ())
        self.assertEqual(imp.regs['i2c_10000'], (dts.RegRegion(
            0x10000, 0x1000),))
        self.assertIn('DTS-REG-ADDRESS-ONLY',
                      [d.code for d in imp.diagnostics])

    def test_aliases_node_skipped(self):
        # /aliases is a guest path-name table, not topology: it is not
        # applied to IR ids (documented residual; W5 boot fixups).
        root = _mini_root({}, [
            Node('aliases', {
                'serial0': string('/soc/serial@10000'),
            }),
            Node('soc', {
                'compatible': strings('simple-bus'),
                '#address-cells': u32(1), '#size-cells': u32(1),
                'ranges': b'',
            }, [
                Node('serial@10000', {
                    'compatible': strings('acme,uart'),
                    'reg': u32(0x10000, 0x400),
                }),
            ]),
        ])
        data = build_dtb(root)
        imp = dts.import_dtb(make_artifact(data))
        self.assertEqual([d.id for d in imp.machine.devices],
                         ['serial_10000'])
        self.assertNotIn('/aliases', imp.node_map)
        self.assertNotIn('serial0', imp.node_map.values())
        self.assertFalse(any(d.at == '/aliases' for d in imp.diagnostics))
        # The compiled DTB keeps the node for guest/direct-boot use.
        self.assertEqual(
            dts.read_fdt(data).node('/aliases').prop_string('serial0'),
            '/soc/serial@10000')

    def test_unaligned_reserved_and_memreserve_skipped(self):
        root = _mini_root({}, [
            Node('memory@80000000', {
                'device_type': string('memory'),
                'reg': u32(0x80000000, 0x1000),
            }),
            Node('reserved-memory', {
                '#address-cells': u32(1), '#size-cells': u32(1),
                'ranges': b'',
            }, [
                Node('odd@10000001', {
                    'reg': u32(0x10000001, 0x1234),
                }),
            ]),
        ])
        data = build_dtb(root, memreserve=((0x1001, 0x1234),))
        imp = dts.import_dtb(make_artifact(data))
        self.assertEqual([(m.id, m.base, m.size)
                          for m in imp.machine.memory],
                         [('memory_80000000', 0x80000000, 0x1000)])
        self.assertIn('DTS-RESERVED-UNALIGNED',
                      [d.code for d in imp.diagnostics])

    def test_unaligned_memory_node_errors(self):
        root = _mini_root({}, [
            Node('memory@80000001', {
                'device_type': string('memory'),
                'reg': u32(0x80000001, 0x1000),
            }),
        ])
        with self.assertRaises(DtsCompileError) as cm:
            dts.import_dtb(make_artifact(build_dtb(root)))
        self.assertIn('base is not 4096-byte aligned', str(cm.exception))

    def test_aligned_base_any_size(self):
        # U411: a 4 KiB-aligned base with a size that is not a multiple
        # of 4 KiB is imported for a memory node, a reserved-memory child
        # and a /memreserve/ entry (no DTS-RESERVED-UNALIGNED)
        root = _mini_root({}, [
            Node('memory@80000000', {
                'device_type': string('memory'),
                'reg': u32(0x80000000, 0x2800),
            }),
            Node('reserved-memory', {
                '#address-cells': u32(1), '#size-cells': u32(1),
                'ranges': b'',
            }, [
                Node('odd@80001000', {
                    'reg': u32(0x80001000, 0x800),
                }),
            ]),
        ])
        data = build_dtb(root, memreserve=((0x80002000, 0x400),))
        imp = dts.import_dtb(make_artifact(data))
        self.assertEqual(sorted((m.base, m.size, m.priority)
                                for m in imp.machine.memory),
                         [(0x80000000, 0x2800, 0), (0x80001000, 0x800, 1),
                          (0x80002000, 0x400, 1)])
        self.assertNotIn('DTS-RESERVED-UNALIGNED',
                         [d.code for d in imp.diagnostics])

    def test_psci_status_and_method(self):
        def build(psci_props):
            root = _mini_root({}, [
                Node('cpus', {'#address-cells': u32(1),
                              '#size-cells': u32(0)}, [
                    Node('cpu@0', {
                        'device_type': string('cpu'),
                        'compatible': strings('arm,cortex-a7'),
                        'reg': u32(0),
                    }),
                ]),
                Node('psci', psci_props),
                Node('chosen', {'bootargs': string('x')}),
            ])
            return dts.import_dtb(make_artifact(build_dtb(root)),
                                  boot_kernel='/fw/Image')
        self.assertEqual(build({'method': string('smc')}).machine.
                         boot.direct.psci_conduit, 'smc')
        self.assertIsNone(build({'method': string('hvc'),
                                 'status': string('disabled')}).machine.
                          boot.direct.psci_conduit)
        self.assertEqual(build({'method': string('disabled')}).machine.
                         boot.direct.psci_conduit, 'disabled')
        unknown = build({'method': string('bad')})
        self.assertIsNone(unknown.machine.boot.direct.psci_conduit)
        self.assertIn('DTS-PSCI-METHOD',
                      [d.code for d in unknown.diagnostics])

    def test_disabled_ancestor_skips_refs(self):
        root = _mini_root({}, [
            Node('offbus', {'status': string('disabled')}, [
                Node('clk', {
                    'compatible': strings('fixed-clock'),
                    '#clock-cells': u32(0),
                    'clock-frequency': u32(1000),
                    'phandle': u32(2),
                }),
                Node('intc', {
                    'compatible': strings('arm,gic-400'),
                    '#interrupt-cells': u32(3),
                    'interrupt-controller': b'',
                    'phandle': u32(3),
                }),
            ]),
            Node('dev', {
                'compatible': strings('acme,dev'),
                'interrupt-parent': u32(3),
                'interrupts': u32(0, 37, 4),
                'clocks': u32(2),
            }),
        ])
        imp = dts.import_dtb(make_artifact(build_dtb(root)))
        dev = next(d for d in imp.machine.devices if d.id == 'dev')
        self.assertEqual(dev.clock_in, {})
        self.assertEqual(imp.machine.clocks, ())
        self.assertEqual(imp.machine.controllers, ())
        self.assertEqual(imp.machine.irq_links, ())
        codes = [d.code for d in imp.diagnostics]
        self.assertIn('DTS-CLOCK-DISABLED', codes)
        self.assertIn('DTS-IRQ-CONTROLLER-DISABLED', codes)

    def test_gicv3_and_generic_gic_rejected(self):
        for compat in ('arm,gic-v3', 'arm,gic'):
            root = _mini_root({}, [
                Node('intc', {
                    'compatible': strings(compat),
                    '#interrupt-cells': u32(3),
                    'interrupt-controller': b'',
                    'phandle': u32(1),
                }),
                Node('dev', {
                    'compatible': strings('acme,dev'),
                    'interrupt-parent': u32(1),
                    'interrupts': u32(0, 37, 4),
                }),
            ])
            with self.assertRaises(DtsCompileError, msg=compat):
                dts.import_dtb(make_artifact(build_dtb(root)))

    def test_ascii_ids(self):
        root = _mini_root({}, [
            Node('caf\u00e9', {'compatible': strings('acme,x')}),
        ])
        imp = dts.import_dtb(make_artifact(build_dtb(root)))
        ident = imp.node_map['/caf\u00e9']
        self.assertRegex(ident, r'^[A-Za-z0-9_.-]+$')
        self.assertTrue(ident.isascii())


# SVD cross-check wiring (section 3.2/5.4) against pyqemu/svd.py

def svd_doc(peripherals):
    return (
        '<?xml version="1.0"?>\n<device schemaVersion="1.3">'
        '<name>MP1</name><cpu><name>CM4</name><endian>little</endian></cpu>'
        '<addressUnitBits>8</addressUnitBits><width>32</width>'
        '<size>32</size><access>read-write</access>'
        '<resetValue>0</resetValue><resetMask>0xFFFFFFFF</resetMask>'
        f'<peripherals>{peripherals}</peripherals></device>')


def svd_periph(name, base, irq_name, irq):
    block = ('<addressBlock><offset>0</offset><size>0x400</size>'
             '<usage>registers</usage></addressBlock>')
    irqs = (f'<interrupt><name>{irq_name}</name><value>{irq}</value>'
            '</interrupt>')
    regs = ('<registers><register><name>CR</name>'
            '<addressOffset>0</addressOffset><size>32</size>'
            '<access>read-write</access><resetValue>0</resetValue>'
            '<resetMask>0xFFFFFFFF</resetMask></register></registers>')
    return (f'<peripheral><name>{name}</name>'
            f'<baseAddress>{base}</baseAddress>{block}{irqs}{regs}'
            '</peripheral>')


def parse_svd(text):
    data = text.encode()
    return svd.parse_svd(data, source_id='test-svd',
                         catalog_sha256=hashlib.sha256(data).hexdigest(),
                         origin='test.svd')


class TestSvdCrossCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.imp = dts.import_dtb(make_artifact(sample_dtb()), ALIASES,
                                 boot_kernel='/fw/Image')

    def test_expectations_from_dts(self):
        exps = svd.expectations_from_dts(self.imp)
        self.assertEqual(
            [(e.id, e.base, e.size,
              [(i.number, i.controller) for i in e.irqs]) for e in exps],
            [('intc', 0x40021000, 0x1000, []),
             ('uart0', 0x40010000, 0x400, [(37, 'intc')]),
             ('rcc', 0x40050000, 0x1000, []),
             ('secure_30000', 0x40030000, 0x400, [])])
        self.assertTrue(all(e.name is None for e in exps))
        with self.assertRaises(TypeError):
            svd.expectations_from_dts(object())

    def test_expectations_alias_mapped_region(self):
        root = _mini_root({'interrupt-parent': u32(1)}, [
            Node('intc', {
                'compatible': strings('arm,cortex-a7-gic'),
                '#interrupt-cells': u32(3),
                'interrupt-controller': b'', 'phandle': u32(1),
            }),
            Node('two', {
                'compatible': strings('acme,two'),
                'reg': u32(0x1000, 0x100, 0x2000, 0x80),
                'interrupts': u32(0, 42, 4),
            }),
            Node('pair', {
                'compatible': strings('acme,pair'),
                'reg': u32(0x3000, 0x40, 0x4000, 0x20),
            }),
            Node('plain', {
                'compatible': strings('acme,plain'),
                'reg': u32(0x5000, 0x10),
            }),
        ])
        aliases = (
            AliasEntry('acme,two', 'qom', qom_type='x',
                       mmio=(MMIOMapper(0, base_from='dts:reg[1]',
                                        size_from='dts:reg[1]'),),
                       irq=(IRQMapper(0, controller='intc'),)),
            AliasEntry('acme,pair', 'qom', qom_type='x',
                       mmio=(MMIOMapper(1, base_from='dts:reg[1]',
                                        size_from='dts:reg[1]'),
                             MMIOMapper(0, base_from='dts:reg[0]',
                                        size_from='dts:reg[0]'))),
        )
        imp = dts.import_dtb(make_artifact(build_dtb(root)), aliases)
        exps = svd.expectations_from_dts(imp)
        self.assertEqual(
            [(e.id, e.base, e.size,
              [(i.number, i.controller) for i in e.irqs]) for e in exps],
            [('two', 0x2000, 0x80, [(42, 'intc')]),
             ('pair', 0x3000, 0x40, []),
             ('plain', 0x5000, 0x10, [])])
        res = parse_svd(svd_doc(svd_periph('TWO', 0x2000, 'USART2', 42)))
        rep = svd.cross_check(res, [e for e in exps if e.id == 'two'],
                              controller='intc')
        self.assertEqual(rep.matches,
                         (svd.CrossCheckMatch('two', 'TWO', 0x2000),))

    def test_expectations_container_mapping_refused(self):
        root = _mini_root({}, [
            Node('boxed', {
                'compatible': strings('acme,boxed'),
                'reg': u32(0x7000, 0x20),
            }),
        ])
        aliases = (AliasEntry(
            'acme,boxed', 'qom', qom_type='x',
            mmio=(MMIOMapper(0, container='soc-bus'),)),)
        imp = dts.import_dtb(make_artifact(build_dtb(root)), aliases)
        self.assertEqual(
            [(m.region, m.base, m.size, m.container)
             for m in imp.machine.devices[0].mmio],
            [(0, 0x7000, 0x20, 'soc-bus')])
        with self.assertRaisesRegex(ValueError, 'soc-bus'):
            svd.expectations_from_dts(imp)

    def test_match_and_mismatch(self):
        ureg = self.imp.regs['uart0'][0]
        self.assertEqual((ureg.base, ureg.size), (0x40010000, 0x400))
        res = parse_svd(svd_doc(
            svd_periph('UART0', 0x40010000, 'USART1', 37) +
            svd_periph('RCC', 0x40050000, 'RCC', 999)))
        # Expect only uart0 (with its decoded SPI 37); RCC is not expected
        # so it stays unmatched (OC9) and its SVD IRQ 999 is not checked.
        exp = [e for e in svd.expectations_from_dts(self.imp)
               if e.id == 'uart0']
        rep = svd.cross_check(res, exp, controller='intc')
        self.assertEqual(rep.matches,
                         (svd.CrossCheckMatch('uart0', 'UART0',
                                              0x40010000),))
        self.assertEqual(rep.dts_only, ())
        self.assertEqual(rep.svd_unmatched, ('RCC',))
        self.assertEqual([d.code for d in rep.diagnostics],
                         ['XCHK-SVD-UNMATCHED'])
        # IRQ number mismatch is a typed error
        bad = parse_svd(svd_doc(svd_periph(
            'UART0', 0x40010000, 'USART1', 38)))
        with self.assertRaises(ImportMismatchError):
            svd.cross_check(bad, exp, controller='intc')
        # SVD interrupt space is the binding SPI index (37); the
        # architectural GIC id (69) is not the cross-check space.
        arch = parse_svd(svd_doc(svd_periph(
            'UART0', 0x40010000, 'USART1', 69)))
        with self.assertRaises(ImportMismatchError):
            svd.cross_check(arch, exp, controller='intc')
        # base mismatch (SVD at another base) is a typed error
        moved = parse_svd(svd_doc(svd_periph(
            'UART0', 0x4000ff00, 'USART1', 37)))
        with self.assertRaises(ImportMismatchError):
            svd.cross_check(moved, exp, controller='intc')
        # name drift is a warning
        drift = parse_svd(svd_doc(svd_periph(
            'UARTX', 0x40010000, 'USART1', 37)))
        named = [svd.PeripheralExpectation(
            'uart0', 0x40010000, 0x400, name='UART0',
            irqs=(svd.IRQExpectation(37, controller='intc'),))]
        rep2 = svd.cross_check(drift, named, controller='intc')
        self.assertIn('XCHK-NAME-DRIFT',
                      [d.code for d in rep2.diagnostics])

    def test_controller_mismatch(self):
        res = parse_svd(svd_doc(svd_periph('UART0', 0x40010000, 'U', 37)))
        exp = [e for e in svd.expectations_from_dts(self.imp)
               if e.id == 'uart0']
        with self.assertRaises(ImportMismatchError):
            svd.cross_check(res, exp, controller='other')


# Cached compile_dtb path with stub tools (always runs, no system dtc)

STUB_CPP = r'''#!{python}
import os, sys
args = sys.argv[1:]
if args == ['--version']:
    print('stub cpp 1')
    sys.exit(0)
out = args[args.index('-o') + 1]
deps = args[args.index('-MF') + 1]
src = args[-1]
text = open(src).read()
open(out, 'w').write(text)
open(deps, 'w').write('pyqemu-dts: ' + os.path.abspath(src) + '\n')
'''

STUB_DTC = r'''#!{python}
import base64, sys
args = sys.argv[1:]
if args == ['--version']:
    print('stub dtc 1')
    sys.exit(0)
if args[:3] != ['-@', '-I', 'dts']:
    sys.exit(3)
out = args[args.index('-o') + 1]
open(out, 'wb').write(base64.b64decode({payload!r}))
'''


def write_stubs(tmp, data):
    d = tmp / 'bin'
    d.mkdir()
    cpp = d / 'cpp'
    cpp.write_text(STUB_CPP.replace('{python}', sys.executable))
    cpp.chmod(0o755)
    dtc = d / 'dtc'
    payload = base64.b64encode(data).decode()
    dtc.write_text(STUB_DTC.replace('{python}', sys.executable)
                   .replace('{payload!r}', repr(payload)))
    dtc.chmod(0o755)
    return cat.DtsTools(cpp=str(cpp), dtc=str(dtc))


class TestCompileCache(unittest.TestCase):
    def test_stub_compile_and_reuse(self):
        tmp = Path(tempfile.mkdtemp(prefix='pyqemu-dts-test-'))
        self.addCleanup(shutil.rmtree, tmp)
        data = sample_dtb()
        up = tmp / 'up'
        up.mkdir()
        src = b'/dts-v1/;\n/ { compatible = "acme,board"; };\n'
        (up / 'board.dts').write_bytes(src)
        rec = {
            'id': 'board-dts', 'kind': 'dts',
            'url': (up / 'board.dts').as_uri(),
            'sha256': hashlib.sha256(src).hexdigest(),
            'size': len(src), 'revision': 'v1',
            'licence': 'GPL-2.0-or-later',
            'licence_source': 'https://example.invalid/LICENSE',
            'copyright': 'Example', 'provenance': 'synthetic',
            'reviewed_by': 'test', 'reviewed_date': '2026-12-24',
        }
        catfile = tmp / 'catalogue.toml'
        lines = ['[[inputs]]']
        for k, v in rec.items():
            lines.append(f'{k} = {json.dumps(v)}')
        catfile.write_text('catalogue_version = 1\n\n' +
                           '\n'.join(lines) + '\n')
        ic = cat.InputCache.project(tmp / 'cache',
                                    catalogue=cat.load_catalogue(catfile),
                                    source_root=None)
        tools = write_stubs(tmp, data)
        a = ic.compile_dtb('board-dts', tools=tools)
        b = ic.compile_dtb('board-dts', tools=tools)
        self.assertTrue(a.rebuilt)
        self.assertFalse(b.rebuilt)
        self.assertEqual(a.key, b.key)
        self.assertEqual(a.data, data)
        imp_a = dts.import_dtb(a, ALIASES, boot_kernel='/fw/Image')
        imp_b = dts.import_dtb(b, ALIASES, boot_kernel='/fw/Image')
        self.assertEqual(imp_a.machine, imp_b.machine)
        self.assertEqual(imp_a.machine.sources[0].catalog_id, 'board-dts')
        self.assertEqual(imp_a.machine.memory[0].provenance.source_id,
                         'board-dts')


# dtc-dependent compile (skips cleanly when system dtc/cpp is absent, D73)

@unittest.skipUnless(DTC and CPP, 'system dtc/cpp not available')
class TestDtcCompile(unittest.TestCase):
    def test_real_dtc_compile(self):
        tmp = Path(tempfile.mkdtemp(prefix='pyqemu-dts-dtc-'))
        self.addCleanup(shutil.rmtree, tmp)
        dts_text = (
            '/dts-v1/;\n'
            '/ {\n'
            '  #address-cells = <1>;\n'
            '  #size-cells = <1>;\n'
            '  compatible = "acme,board";\n'
            '  model = "Acme Board";\n'
            '  memory@80000000 { device_type = "memory"; '
            'reg = <0x80000000 0x40000000>; };\n'
            '  chosen { bootargs = "console=ttyS0"; };\n'
            '};\n')
        src = dts_text.encode()
        up = tmp / 'up'
        up.mkdir()
        (up / 'board.dts').write_bytes(src)
        rec = {
            'id': 'board-dts', 'kind': 'dts',
            'url': (up / 'board.dts').as_uri(),
            'sha256': hashlib.sha256(src).hexdigest(),
            'size': len(src), 'revision': 'v1',
            'licence': 'GPL-2.0-or-later',
            'licence_source': 'https://example.invalid/LICENSE',
            'copyright': 'Example', 'provenance': 'synthetic',
            'reviewed_by': 'test', 'reviewed_date': '2026-12-24',
        }
        catfile = tmp / 'catalogue.toml'
        lines = ['[[inputs]]']
        for k, v in rec.items():
            lines.append(f'{k} = {json.dumps(v)}')
        catfile.write_text('catalogue_version = 1\n\n' +
                           '\n'.join(lines) + '\n')
        ic = cat.InputCache.project(tmp / 'cache',
                                    catalogue=cat.load_catalogue(catfile),
                                    source_root=None)
        tools = cat.DtsTools(cpp=CPP, dtc=DTC)
        art = ic.compile_dtb('board-dts', tools=tools)
        self.assertTrue(art.data.startswith(dts.FDT_MAGIC))
        tree = dts.read_fdt(art.data)
        self.assertEqual(tree.root.prop_string('model'), 'Acme Board')
        imp = dts.import_dtb(art, boot_kernel='/fw/Image')
        m = imp.machine
        self.assertEqual(m.name, 'Acme_Board')
        self.assertEqual(m.memory[0].base, 0x80000000)
        self.assertEqual(m.memory[0].size, 0x40000000)
        self.assertEqual(m.boot.direct.cmdline, 'console=ttyS0')
        self.assertEqual(m.sources[0].catalog_id, 'board-dts')
        self.assertEqual(art.provenance().source_id, 'board-dts')
        again = ic.compile_dtb('board-dts', tools=tools)
        self.assertFalse(again.rebuilt)
        self.assertEqual(
            dts.import_dtb(again, boot_kernel='/fw/Image').machine, m)


if __name__ == '__main__':
    unittest.main()
