#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP157C-DK2 secure map (qemu:U380, U383; G11 narrowed on
# 2026-12-25, D65, G6): the boot ROM is the only permanently secure-only
# memory; SYSRAM is behind the ETZPC TZMA1 port, and every peripheral
# and memory with an ETZPC DECPROT index (all 81 assigned indices, those
# secure at reset, DECPROT0 indices 0..12, and those non-secure at reset
# alike) behind a pyqemu-attrs-gate firewall driven by its DECPROT lines.
#
# - pure Python: the public DECPROT table (pyqemu.machines.
#   stm32mp15_etzpc) and the IR of the secure map (views, gates, links,
#   one gate over the SVD blocks of TT_FDCAN, ADC and ETH, the TT_FDCAN
#   one also over the FDCAN message RAM, qemu:U402) over the
#   synthetic SVD and, when available, the pinned ST SVD; the strict
#   default (strict_gates=True, independent of the source_id label)
#   makes a missing DECPROT target or multi-block member SchemaError,
#   while the synthetic subset fixture passes strict_gates=False and
#   skips the targets it lacks; a target without exactly one MMIO
#   mapping is SchemaError;
# - built machine (child process), over the same SVDs: at reset the ROM
#   and SYSRAM, BKPSRAM and every reset-secure gated peripheral refuse
#   non-secure reads and writes and allow secure ones, the other gated
#   targets are open to both worlds; secure ETZPC writes open every
#   index (DECPROT 0b11, and 0b01: non-secure read only); USART2
#   (index 30, non-secure at reset) is closed by a secure DECPROT1 write
#   (0b00), read-only (0b01), closed to both worlds (0b10) and opened
#   again (0b11), and a non-secure write cannot open it; the FDCAN
#   message RAM (qemu:U402) and, over the ST SVD, FDCAN1/FDCAN2/CCU
#   follow DECPROT 62 the same way behind the TT_FDCAN gate, whose
#   padding past the RAM is a decode error; TZMA1 opens the
#   top of SYSRAM page by page, TZMA0 does not open the ROM; non-secure
#   ETZPC writes are refused; DECPROT and TZMA locks; DECPROT1..5
#   cleared close every other index; a system reset restores the reset
#   DECPROT values (the gates clear their inputs, the ETZPC re-drives
#   them in its reset exit: U361), so the reset-secure targets are
#   closed and the others open again, and restores TZMA1, so the TZMA
#   port's translations are dropped;
# - guest (child process): a secure CPU executes code from a RAM behind
#   a TZMA port (the IOMMU fast path), a TZMA port without a downstream
#   answers with a decode error, and the unrealize of an ETZPC with a
#   linked port under the sanitizers of an ASan/UBSan build.
# - guest TLB (child process): a secure CPU whose SYSRAM section is
#   marked non-secure loads from SYSRAM while it writes TZMA1: the
#   vCPU TLB must see each change (the port unmaps its translations;
#   without that the second load still faults), and after a PSCI
#   SYSTEM_RESET the reset size again.
# - TAMP and BSEC have no DECPROT index and no ETZPC gate: their own
#   registers secure them (qemu:U373).
#
# Machine.local() initializes QEMU in its process, once, so every
# machine scenario runs in a fresh child process that reports JSON.
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   tests/pyqemu/test_stm32mp157c_secure.py
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_stm32mp157c_secure.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenarios are skipped;
# without the pinned SVD (PYQEMU_STM32MP157_SVD or the user input cache)
# its variants are skipped.

import argparse
import dataclasses
import json
import os
import subprocess
import sys
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
SVD_ENV = 'PYQEMU_STM32MP157_SVD'
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu.catalogue import InputCache  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    DeviceNode, MMIOMapping, ProvenanceError, SchemaError,
)
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
from pyqemu.machines import stm32mp15_etzpc as etzpc  # noqa: E402
import stm32mp157_synth as synth  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
_SVD = []

# Deliberate pins (U383 review, U396): gate counts and multi-block gate
# window sizes are pinned so a change to the synthetic fixture
# (stm32mp157_synth.py) or the ST SVD pin (D22, D76) is noticed here.
# Update them together with the fixture/SVD pin, not silently.
SYNTH_GATE_COUNT = 20
ST_GATE_COUNT = 81
GATE_PAGE = 0x1000
# A single-block peripheral spans one 4 KiB page; the multi-block SVD
# groups span more: ETH 0x5800A000+0x2000, ADC 0x48003000+0x1000 and
# TT_FDCAN 0x4400E000+0x6000: FDCAN1, FDCAN2 and CCU (0x4400E000,
# 0x4400F000, 0x44010000) and the FDCAN message RAM (U402).
GROUP_WINDOWS = {'eth': 0x2000, 'tt_fdcan': 0x6000, 'adc': 0x1000}
# The FDCAN message RAM (U402), not in the ST SVD: from the pinned
# catalogue DTB member stm32mp157c-dk2.dtb, the bosch,m_can nodes
# can@4400e000 (reg <0x44011000 0x1400>, bosch,mram-cfg offset 0x0) and
# can@4400f000 (reg <0x44011000 0x2800>, offset 0x1400) share one RAM:
# base 0x44011000, boundary 0x2800, CAN1 slice 0x44011000..0x440123FF,
# CAN2 slice 0x44012400..0x440137FF.  One memory node behind the
# TT_FDCAN gate (DECPROT 62) at offset 0x3000 from 0x4400E000; its
# pages run to 0x44013FFF, the upper half of the last one padding.
MRAM_BASE, MRAM_SIZE = 0x4401_1000, 0x2800
# The RAM is a node of the machine file, not of the SVD, so it is gated
# over any SVD (fail closed): over the synthetic SVD (no FDCAN blocks)
# the TT_FDCAN gate still exists and covers the message RAM alone,
# 0x44011000+0x3000 (two RAM pages and the padding half page), which is
# why SYNTH_GATE_COUNT counts TT_FDCAN.  The 0x2800 size, not a page
# multiple, is accepted since qemu:U411 (4 KiB aligned base only).
MRAM_ONLY_WINDOW = 0x3000


def svd():
    """The imported pinned SVD, or None when it is not available."""
    if not _SVD:
        local = os.environ.get(SVD_ENV) or None
        try:
            _SVD.append(dk2.load_svd(
                InputCache.user(allow_fetch=False), local=local))
        except ProvenanceError as e:
            _SVD.append(None)
            print(f'note: no STM32MP157 SVD ({e}); set {SVD_ENV} or seed '
                  'the user input cache')
    return _SVD[0]


# Pure Python

def test_decprot_table():
    """The public DECPROT table and its reset-secure set."""
    ids = [n for n, _ in etzpc.DECPROT]
    assert ids == sorted(set(ids)) and ids[-1] < etzpc.NUM_PER
    assert len(etzpc.DECPROT) == 81
    # indices reserved in the firmware headers
    for n in (13, 14, 15, 42, 43, 45, 46, 47, 50, 63, 76, 77, 78, 79, 95):
        assert n not in ids, n
    assert [name for _, name in etzpc.RESET_SECURE] == [
        'STGENC', 'BKPSRAM', 'IWDG1', 'USART1', 'SPI6', 'I2C4', 'GPIOZ',
        'RNG1', 'HASH1', 'CRYP1', 'DDRCTRL', 'DDRPHYC', 'I2C6']
    assert etzpc.index_of('I2C4') == 5 and etzpc.index_of('TIM2') == 16
    assert etzpc.reset_secure(15) and not etzpc.reset_secure(16)
    for bad in (-1, 96):
        try:
            etzpc.reset_secure(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    assert 'TAMP' not in {name for _, name in etzpc.DECPROT}
    assert 'BSEC' not in {name for _, name in etzpc.DECPROT}
    assert (etzpc.TZMA_ROM, etzpc.TZMA_SYSRAM) == (0, 1)
    # the table is read-only (no module level mutable state)
    assert etzpc.svd_name('UART4') == 'USART4'
    assert etzpc.svd_name('I2C4') == 'I2C4'
    assert etzpc.svd_names('UART4') == ('USART4',)
    assert etzpc.svd_names('TIM2') == ('TIM2',)
    # Deliberate pins (U383 review, U396): the full name map and groups
    # are checked against the pinned ST SVD by test_svd_names when it is
    # available; pinning them here catches a table typo without it.
    assert dict(etzpc.SVD_NAME) == {
        'UART4': 'USART4', 'UART5': 'USART5', 'UART7': 'USART7',
        'UART8': 'USART8', 'CEC': 'HDMI_CEC', 'DAC': 'DAC1',
        'DFSDM': 'DFSDM1', 'DMAMUX': 'DMAMUX1', 'QSPI': 'QUADSPI',
        'DLYBQ': 'DLYBQS'}
    assert dict(etzpc.SVD_GROUP) == {
        'TT_FDCAN': ('FDCAN1', 'FDCAN2', 'CCU'),
        'ADC': ('ADC', 'ADC2', 'ADC_common'),
        'ETH': ('ETH_MAC_MMC', 'ETH_MTL', 'ETH_DMA')}
    for table in (etzpc.SVD_NAME, etzpc.SVD_GROUP):
        try:
            table['X'] = 'Y'
        except TypeError:
            pass
        else:
            raise AssertionError('a table is mutable')
    # the DK2 gates every assigned index (U383), one gate id each
    assert [n for n, _ in dk2.GATED] == ids
    gids = [i for _, i in dk2.GATED]
    assert len(set(gids)) == 81
    assert dict(dk2.GATED)[30] == 'usart2' and dict(dk2.GATED)[16] == 'tim2'
    assert dict(dk2.GATED)[32] == 'usart4'
    assert dk2.GATE_MEMBERS['eth'] == ('eth_mac_mmc', 'eth_mtl', 'eth_dma')
    assert dk2.GATE_MEMBERS['tt_fdcan'] == \
        ('fdcan1', 'fdcan2', 'ccu')
    # U402: the FDCAN message RAM, a memory node in the TT_FDCAN view
    assert dict(dk2.GATE_MEMORY) == {'tt_fdcan': ('fdcan_mram',)}
    assert ('fdcan_mram', 'ram', MRAM_BASE, MRAM_SIZE) in dk2.MEMORY
    assert dict(dk2.GATED)[62] == 'tt_fdcan'
    mem = {k for k, *_ in dk2.MEMORY}
    assert {i for i in gids if i in mem} == {
        'bkpsram', 'sram1', 'sram2', 'sram3', 'sram4', 'retram'}
    assert set(dk2.GATE_MEMBERS) == set(gids) - mem


def _ir_gates(m):
    return {d.id[:-5] for d in m.devices if d.id.endswith('-gate')}


def test_gated_subset():
    """
    A DECPROT target the machine lacks is skipped (a subset SVD); one
    the machine has without exactly one MMIO mapping is SchemaError.
    """
    s = synth.svd()
    full = _ir_gates(dk2.prepare_machine(s, strict_gates=False).machine)
    for name in ('RNG1', 'USART2'):
        cut = dataclasses.replace(s, peripherals=tuple(
            p for p in s.peripherals if p.name != name))
        plan = dk2.prepare_machine(cut, strict_gates=False)
        m = plan.machine
        assert _ir_gates(m) == full - {name.lower()}, _ir_gates(m)
        e = next(d for d in m.devices if d.id == 'etzpc')
        n = etzpc.index_of(name)
        assert not [o for o in e.irq_out if o.line.endswith(f'[{n}]')]
        assert f'{name.lower()}-bus' not in {v.id for v in m.views}
    devices = dk2.machine_ir(s, strict_gates=False).devices
    usart2 = next(d for d in devices if d.id == 'usart2')
    for mmio in ((), usart2.mmio * 2):
        cut = tuple(dataclasses.replace(d, mmio=mmio) if d is usart2 else d
                    for d in devices)
        try:
            dk2.secure_overrides(cut, strict=False)
        except SchemaError as e:
            assert 'usart2' in str(e) and e.at == 'devices.usart2', \
                (e, e.at)
            continue
        raise AssertionError(f'usart2 with mmio {mmio} accepted')


def test_gated_strict():
    """
    The strict gate check: a DECPROT target or a multi-block group
    member absent from the machine is SchemaError, not skipped (U383
    review, U396).  Runs over a synthetic SVD and synthetic devices, so
    it does not need the pinned SVD file.
    """
    # The default is strict regardless of the source_id label: an SVD
    # missing GATED targets fails closed under any label.
    s = synth.svd()
    for src in (s.provenance.source_id, dk2.SVD_ID, 'future-st-svd'):
        relabelled = dataclasses.replace(
            s, provenance=dataclasses.replace(s.provenance,
                                              source_id=src))
        try:
            dk2.machine_ir(relabelled)
        except SchemaError as e:
            assert 'DECPROT' in str(e), e
        else:
            raise AssertionError(f'subset SVD as {src!r} accepted')
    # The explicit subset path accepts the synthetic fixture.
    assert dk2.machine_ir(s, strict_gates=False)
    # Every GATE_MEMBERS block present: strict accepts the table.
    members = sorted({m for ms in dk2.GATE_MEMBERS.values() for m in ms})
    devices = tuple(
        DeviceNode(m, impl='svd_stub',
                   mmio=(MMIOMapping(0, 0x4000_0000 + 0x1000 * i),))
        for i, m in enumerate(members))
    assert dk2.secure_overrides(devices, strict=True)
    # A missing one-block target and a missing group member both fail.
    for drop, want in (('usart2', 'DECPROT 30'),
                       ('fdcan2', 'DECPROT 62'),
                       ('ccu', 'DECPROT 62')):
        cut = tuple(d for d in devices if d.id != drop)
        try:
            dk2.secure_overrides(cut, strict=True)
        except SchemaError as e:
            assert want in str(e) and drop in str(e), (e, drop)
            assert e.at == f'devices.{drop}', e.at
        else:
            raise AssertionError(f'missing {drop} accepted in strict mode')


def test_svd_names():
    """Every DECPROT peripheral and SVD name is in the pinned SVD."""
    s = svd()
    names = {p.name for p in s.peripherals}
    mem = {k.upper() for k, *_ in dk2.MEMORY}
    for _, name in etzpc.DECPROT:
        if name in mem:
            assert name not in names, name
            continue
        for svd_name in etzpc.svd_names(name):
            assert svd_name in names, (name, svd_name)
    for svd_name in etzpc.SVD_NAME.values():
        assert svd_name in names, svd_name


test_svd_names.svd = True


def check_ir(s, *, strict_gates=True):
    """The secure map of the prepared IR over SVD import ``s``."""
    plan = dk2.prepare_machine(s, strict_gates=strict_gates)
    assert not plan.diagnostics, plan.diagnostics
    m = plan.machine
    devs = {d.id: d for d in m.devices}
    mem = {n.id: n for n in m.memory}
    views = {v.id: v for v in m.views}
    # only the ROM is in the secure view
    assert {i for i, n in mem.items() if n.container == 'secure'} == \
        {'rom'}
    assert not any(x.container in ('secure', 'nonsecure')
                   for d in devs.values() for x in d.mmio)
    # SYSRAM behind the ETZPC TZMA1 port (region 2)
    e = devs['etzpc']
    assert (e.impl, e.qom_type) == ('qom', dk2.ETZPC_TYPE)
    assert (mem['sysram'].container, mem['sysram'].base) == ('sysram-bus', 0)
    assert views['sysram-bus'].base is None
    assert e.links['tzma1-downstream'].view == 'sysram-bus'
    assert [(x.region, x.base, x.size) for x in e.mmio] == \
        [(0, dk2.ETZPC_BASE, 0x400), (2, 0x2FFC_0000, 0x4_0000)]
    # every DECPROT index with a target in the machine has a gate (U383)
    svd_base = {p.name.lower(): p.base for p in s.peripherals}
    gated = [(n, i) for n, i in dk2.GATED if i in mem or
             any(x in svd_base for x in dk2.GATE_MEMBERS[i]) or
             i in dk2.GATE_MEMORY]
    assert {i for _, i in gated} >= {'bkpsram', 'sram1', 'retram'}
    assert sorted(f'{i}-gate' for _, i in gated) == \
        sorted(i for i in devs if i.endswith('-gate'))
    links = {link.id: link for link in m.irq_links}
    for n, i in gated:
        g = devs[f'{i}-gate']
        assert (g.qom_type, g.links['downstream'].view) == \
            (dk2.GATE_TYPE, f'{i}-bus'), g
        assert views[f'{i}-bus'].base is None
        if i in mem:
            base, size = next((b, z) for k, _t, b, z in dk2.MEMORY if k == i)
            size = max(size, 0x1000)
            assert (mem[i].container, mem[i].base) == (f'{i}-bus', 0)
        else:
            # one gate over the 4 KiB pages of all its SVD blocks and
            # its GATE_MEMORY nodes (U402)
            members = [x for x in dk2.GATE_MEMBERS[i] if x in svd_base]
            base = min([svd_base[x] for x in members] +
                       [MRAM_BASE] * (i == 'tt_fdcan'))
            for x in members:
                assert [(y.base, y.container) for y in devs[x].mmio] == \
                    [(svd_base[x] - base, f'{i}-bus')], devs[x].mmio
            size = GROUP_WINDOWS.get(i, GATE_PAGE)
            if i == 'tt_fdcan':
                fd = mem['fdcan_mram']
                assert (fd.kind, fd.container, fd.base, fd.size) == \
                    ('ram', 'tt_fdcan-bus', MRAM_BASE - base, MRAM_SIZE), fd
                if not members:
                    size = MRAM_ONLY_WINDOW
                else:
                    assert (base, fd.base) == (0x4400_E000, 0x3000)
                assert n == 62
        assert (g.mmio[0].base, g.mmio[0].size, g.props['size']) == \
            (base, size, size), (i, g.mmio)
        for line, suffix, gin in (('deny-secure', 's', 'deny_s'),
                                  ('deny-nonsecure-read', 'ns_r',
                                   'deny_ns_r'),
                                  ('deny-nonsecure-write', 'ns_w',
                                   'deny_ns_w')):
            link = links[f'etzpc_{i}_{suffix}']
            out = next(o for o in e.irq_out if o.name == link.source.line)
            assert out.line == f'{line}[{n}]', out
            assert (link.target.device, link.target.line) == \
                (f'{i}-gate', gin)
    # + the TZC's tzcint; the U373 Python peripherals' GIC links on top
    py = [x for x in links.values()
          if x.source.device in {'bsec', 'hsem', 'ipcc', 'rng1', 'rng2',
                                 'rtc', 'tamp'}]
    assert len(links) == 9 + 3 * len(gated) + len(py)
    # TAMP and BSEC have no DECPROT index: no ETZPC gate; their own
    # registers secure them (U373, user decision 2026-12-25)
    for i in ('tamp', 'bsec'):
        if i in devs:
            assert devs[i].mmio[0].container is None
            assert f'{i}-gate' not in devs
    # the report names every secure-map override with its G11 reason
    paths = [(e.op, e.path, e.reason) for e in plan.report.entries]
    assert any(p[1] == 'memory.sysram' and 'TZMA1' in p[2] for p in paths)
    assert any(p[1] == 'memory.bkpsram' and 'DECPROT 1' in p[2]
               for p in paths)
    assert any(p[1] == 'usart2' and 'DECPROT 30' in p[2] for p in paths)
    assert any(p[1] == 'memory.fdcan_mram' and 'DECPROT 62' in p[2]
               for p in paths)
    # USART2 (index 30, non-secure at reset): gated like the others
    assert 'usart2-gate' in devs
    assert [(o.name, o.line) for o in e.irq_out
            if o.name.startswith('usart2_')] == [
        ('usart2_s', 'deny-secure[30]'),
        ('usart2_ns_r', 'deny-nonsecure-read[30]'),
        ('usart2_ns_w', 'deny-nonsecure-write[30]')]
    return gated


def test_ir_synthetic():
    """The secure map over the synthetic SVD (pure Python)."""
    gated = check_ir(synth.svd(), strict_gates=False)
    # Deliberate pin: the 13 reset-secure targets, USART2, SRAM1..4,
    # RETRAM and TT_FDCAN (the FDCAN message RAM alone, U402) over the
    # synthetic SVD (SYNTH_GATE_COUNT).
    assert len(gated) == SYNTH_GATE_COUNT, \
        f'gate count pin: {len(gated)} != {SYNTH_GATE_COUNT}'
    assert sum(etzpc.reset_secure(n) for n, _ in gated) == 13


def test_ir():
    """The secure map over the pinned ST SVD (pure Python)."""
    gated = check_ir(svd())
    # Deliberate pin: every assigned DECPROT index, multi-block ones
    # included (U383), over the pinned ST SVD (ST_GATE_COUNT).
    assert len(gated) == ST_GATE_COUNT, \
        f'gate count pin: {len(gated)} != {ST_GATE_COUNT}'
    ids = {i for _, i in gated}
    assert {'tim2', 'usart2', 'usart4', 'hdmi_cec', 'quadspi', 'rng2',
            'tt_fdcan', 'adc', 'eth'} <= ids


test_ir.svd = True


# The DK2 machine, built

CHILD = r'''
import json, sys
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.peripheral import Attrs

if sys.argv[1] == 'synthetic':
    import stm32mp157_synth
    svd = stm32mp157_synth.svd()
    strict = False
else:
    svd = dk2.load_svd(local=sys.argv[1] or None)
    strict = True
b = IRBuilder(dk2.machine_ir(svd, strict_gates=strict), warn=None)
S, NS = Attrs(secure=True), Attrs(secure=False)
ETZPC = dk2.ETZPC_BASE
SYSRAM = 0x2FFC_0000
BKPSRAM = 0x5400_0000
MRAM = 0x4401_1000
out = {}


def rd(v, a, attrs):
    try:
        return int.from_bytes(v.read(a, 4, attrs=attrs), 'little')
    except m._ext.MemoryAccessError as e:
        return ['err', e.result]


def wr(v, a, x, attrs):
    try:
        v.write(a, x.to_bytes(4, 'little'), attrs=attrs)
        return 'ok'
    except m._ext.MemoryAccessError as e:
        return ['err', e.result]


with Machine.local('arm', b, **b.local_options()) as m:
    c = b.result
    sv, nv, mem = c.views['secure'], c.views['nonsecure'], m.memory
    gated = [(n, i) for n, i in dk2.GATED if f'{i}-gate' in c.devices]
    bases = {i: c.devices[f'{i}-gate'].mmio[0].addr for _, i in gated}
    # the reset-secure ones (DECPROT0)
    rs = [(n, i) for n, i in gated if n < 16]

    def ereg(off, value=None, attrs=S):
        if value is None:
            return rd(mem, ETZPC + off, attrs)
        return wr(mem, ETZPC + off, value, attrs)

    def access(base, off=0):
        # [S read ok, S write, NS read, NS write]
        r = rd(mem, base + off, S)
        nr = rd(mem, base + off, NS)
        return [isinstance(r, int), wr(mem, base + off, r, S)
                if isinstance(r, int) else r,
                'ok' if isinstance(nr, int) else nr,
                wr(mem, base + off, 0, NS)]

    def sysram(off):
        return [rd(sv, SYSRAM + off, S), rd(nv, SYSRAM + off, NS),
                wr(nv, SYSRAM + off, 0xbad, NS)]

    def state(tag):
        t = {}
        t['rom'] = [isinstance(rd(sv, 0, S), int), rd(nv, 0, NS),
                    rd(mem, 0, S)]
        t['sysram'] = [sysram(0), sysram(0x3_FFFC)]
        t['gated'] = {i: access(bases[i]) for _, i in gated}
        t['etzpc'] = [ereg(0x000), ereg(0x004), ereg(0x010), ereg(0x030)]
        t['decprot'] = [ereg(0x010 + 4 * k) for k in range(6)]
        out[tag] = t

    def usart2(field):
        # a secure DECPROT1 write of USART2's field (index 30, bits
        # [29:28]), the others 0b11; then its access
        r = ereg(0x014, 0xffff_ffff & ~(3 << 28) | field << 28)
        return [r, ereg(0x014), access(bases['usart2'])]

    def tt_fdcan(field, where):
        # a secure DECPROT3 write of TT_FDCAN's field (index 62, bits
        # [29:28]), the others 0b11; then the access of every page kind
        # behind its gate (U402)
        r = ereg(0x01C, 0xffff_ffff & ~(3 << 28) | field << 28)
        return [r, ereg(0x01C), {k: access(a) for k, a in where}]

    out['gated'] = [[n, i] for n, i in gated]
    # SYSRAM and BKPSRAM content, written by the secure world
    wr(mem, SYSRAM, 0x5ec0_0000, S)
    wr(mem, SYSRAM + 0x3_FFFC, 0x5ec0_fffc, S)
    wr(mem, BKPSRAM + 4, 0xb4c0_0004, S)
    state('reset')
    # U383: USART2, non-secure at reset (0b11), is gated: a secure
    # DECPROT write closes it (0b00), makes it non-secure read-only
    # (0b01), closes it to both worlds (0b10) and opens it (0b11); a
    # non-secure DECPROT write cannot open it; USART3 (index 31) stays
    # open throughout
    if 'usart2' in bases:
        out['usart2'] = [usart2(0b00), ereg(0x014, 0xffff_ffff, NS),
                         ereg(0x014), access(bases['usart2'])]
        out['usart2'] += [usart2(0b01), usart2(0b10), usart2(0b11)]
        if 'usart3' in bases:
            out['usart3'] = access(bases['usart3'])
        usart2(0b00)
        out['usart2_closed'] = access(bases['usart2'])
    # U402: the FDCAN message RAM behind the TT_FDCAN gate (index 62,
    # non-secure at reset): its data through the gate, the padding past
    # its end (no target: a decode error), then DECPROT 62 closes it
    # (0b00), makes it non-secure read-only (0b01), closes it to both
    # worlds (0b10) and opens it (0b11), as the FDCAN1/FDCAN2/CCU blocks
    # behind the same gate (over the ST SVD)
    if 'tt_fdcan' in bases:
        where = [('mram', MRAM), ('mram_end', MRAM + 0x27FC)]
        if 'fdcan1' in c.devices:
            where += [('fdcan1', 0x4400_E000), ('fdcan2', 0x4400_F000),
                      ('ccu', 0x4401_0000)]
        wr(mem, MRAM + 8, 0xfdca_0008, S)
        wr(mem, MRAM + 0x27F8, 0xfdca_27f8, S)
        out['tt_fdcan_base'] = bases['tt_fdcan']
        out['mram_data'] = [rd(mem, MRAM + 8, NS), rd(mem, MRAM + 0x27F8, NS),
                            rd(mem, MRAM + 0x2800, S),
                            rd(mem, MRAM + 0x2FFC, NS)]
        out['tt_fdcan'] = [tt_fdcan(f, where) for f in (0b00, 0b01, 0b10,
                                                        0b11)]
        out['mram_kept'] = rd(mem, MRAM + 8, NS)
    # the D74 ready values stay readable by the secure world
    out['ready'] = [rd(mem, 0x5A003004, S), rd(mem, 0x5A00400C, S),
                    rd(mem, 0x5A003004, NS)]
    # non-secure ETZPC writes are bus errors and change nothing
    out['ns_etzpc'] = [ereg(0x010, 0xffff_ffff, NS), ereg(0x004, 0, NS),
                       ereg(0x010), ereg(0x004)]
    # open: every gated index non-secure (0b11) except the one at
    # index 1 (BKPSRAM) left read-only (0b01); TZMA1 secure size 16
    # pages; TZMA0 0 (the ROM stays secure-only: no TZMA0 port mapped)
    v = 0
    for n, _ in gated:
        v |= (1 if n == 1 else 3) << (2 * n)
    out['open_w'] = [ereg(0x010, v & 0xffff_ffff), ereg(0x004, 0x10),
                     ereg(0x000, 0)]
    out['open_w'] += [ereg(0x010 + 4 * k, v >> (32 * k) & 0xffff_ffff)
                      for k in range(1, 6)]
    state('open')
    out['bkpsram_open'] = [rd(mem, BKPSRAM + 4, NS),
                           wr(mem, BKPSRAM + 4, 1, NS),
                           rd(mem, BKPSRAM + 4, S)]
    out['sysram_edge'] = [sysram(0xFFFC), sysram(0x1_0000),
                          rd(nv, SYSRAM + 0x3_FFFC, NS)]
    # lock: TZMA1 (with its new size) and one gated index; later
    # writes are ignored
    i0 = rs[-1][0]
    out['lock'] = [ereg(0x004, 0x8000_0020), ereg(0x004, 0),
                   ereg(0x004), ereg(0x030, 1 << i0), ereg(0x010, 0),
                   ereg(0x010) >> (2 * i0) & 3, sysram(0x1_F000)[1:],
                   sysram(0x2_0000)[1]]
    # secure again by DECPROT (the unlocked ones), back to 0b00
    ereg(0x010, 0)
    out['closed_again'] = {i: access(bases[i])[2:] for _, i in gated}
    # U383: DECPROT1..5 cleared: every other index secure as well
    out['all_closed_w'] = [ereg(0x010 + 4 * k, 0) for k in range(1, 6)]
    out['all_closed'] = {i: access(bases[i])[2:] for _, i in gated}
    # a system reset: the reset DECPROT values again (U361): the
    # reset-secure indices closed (the DECPROT0 ones reopened first) and
    # the others open; locks released
    ereg(0x010, v & 0xffff_ffff & ~(3 << (2 * i0)))
    m.reset()
    state('after_reset')
    out['contents'] = [rd(mem, SYSRAM, S), rd(mem, SYSRAM + 0x3_FFFC, S),
                       rd(mem, BKPSRAM + 4, S)]
print(json.dumps(out))
'''


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def run_child(script, *args, timeout=300):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script, *args],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


ERR = ['err', 1]        # MEMTX_ERROR: a firewall's bus error (SLVERR)
OK = 'ok'
CLOSED = [True, OK, ERR, ERR]
OPEN = [True, OK, OK, OK]


RO = [True, OK, OK, ERR]          # DECPROT 0b01: non-secure read only
DENIED = [False, ERR, ERR, ERR]   # DECPROT 0b10: deny-secure as well
RESET_DECPROT = [0] + [0xffff_ffff] * 5


def check_state(t, gated, *, opened):
    # the ROM: secure view only, whatever TZMA0 says; not in the system
    # memory at all
    assert t['rom'] == [True, ['err', 2], ['err', 2]], t['rom']
    index = {i: n for n, i in gated}
    for i, acc in t['gated'].items():
        # at reset DECPROT0 (0..12) secure, the others non-secure (U383)
        want = CLOSED if etzpc.reset_secure(index[i]) else OPEN
        if opened:
            want = RO if i == 'bkpsram' else OPEN
        assert acc == want, (i, acc, t)
    assert sorted(t['gated']) == sorted(i for _, i in gated)


def check_usart2(out):
    """USART2, non-secure at reset, closed and opened by the ETZPC."""
    rest = 0xffff_ffff & ~(3 << 28)
    closed, ns_w, after_ns, acc_ns, ro, denied, opened = out['usart2']
    assert closed == [OK, rest, CLOSED], closed
    # a non-secure DECPROT write is a bus error and changes nothing
    assert (ns_w, after_ns, acc_ns) == (ERR, rest, CLOSED), out['usart2']
    assert ro == [OK, rest | 1 << 28, RO], ro
    assert denied == [OK, rest | 2 << 28, DENIED], denied
    assert opened == [OK, 0xffff_ffff, OPEN], opened
    if 'usart3' in out:
        assert out['usart3'] == OPEN, out['usart3']
    assert out['usart2_closed'] == CLOSED, out['usart2_closed']


def check_tt_fdcan(out, *, svd_blocks):
    """
    The FDCAN message RAM behind the TT_FDCAN gate, DECPROT 62 (U402):
    window base 0x4400E000 with the SVD blocks, else the RAM's own.
    """
    assert out['tt_fdcan_base'] == (0x4400_E000 if svd_blocks
                                    else MRAM_BASE), out['tt_fdcan_base']
    # the RAM's data reaches the non-secure world through the open gate;
    # the padding past its end (0x44013800..0x44013FFF) is no target: a
    # decode error for either world
    assert out['mram_data'] == [0xfdca_0008, 0xfdca_27f8, ['err', 2],
                                ['err', 2]], out['mram_data']
    rest = 0xffff_ffff & ~(3 << 28)
    keys = {'mram', 'mram_end'}
    if svd_blocks:
        keys |= {'fdcan1', 'fdcan2', 'ccu'}
    for got, field, want in zip(out['tt_fdcan'], (0b00, 0b01, 0b10, 0b11),
                                (CLOSED, RO, DENIED, OPEN)):
        r, value, acc = got
        assert (r, value) == (OK, rest | field << 28), got
        assert set(acc) == keys, acc
        for k, a in acc.items():
            assert a == want, (field, k, a)
    # the RAM keeps its data across the DECPROT changes (access() only
    # touches its first and last words)
    assert out['mram_kept'] == 0xfdca_0008, out['mram_kept']


def check_machine(out):
    gated = out['gated']
    t = out['reset']
    check_state(t, gated, opened=False)
    # SYSRAM all secure at reset: the secure world reads its data
    assert t['sysram'] == [[0x5ec0_0000, ERR, ERR],
                           [0x5ec0_fffc, ERR, ERR]], t['sysram']
    assert t['etzpc'] == [0x3ff, 0x3ff, 0, 0], t['etzpc']
    assert t['decprot'] == RESET_DECPROT, t['decprot']
    if any(i == 'usart2' for _, i in gated):
        check_usart2(out)
    assert out['ready'] == [1, 1, ERR], out['ready']
    assert out['ns_etzpc'] == [ERR, ERR, 0, 0x3ff], out['ns_etzpc']
    assert out['open_w'] == [OK] * 8, out['open_w']
    t = out['open']
    check_state(t, gated, opened=True)
    # TZMA1 0x10: the first 64 KiB secure, the rest of SYSRAM open
    assert t['sysram'] == [[0x5ec0_0000, ERR, ERR],
                           [0x5ec0_fffc, 0x5ec0_fffc, OK]], t['sysram']
    assert t['etzpc'][:2] == [0, 0x10], t['etzpc']
    # BKPSRAM 0b01: the non-secure read passes, the write is refused
    assert out['bkpsram_open'] == [0xb4c0_0004, ERR, 0xb4c0_0004], \
        out['bkpsram_open']
    # the boundary page by page; the open top was written as 0xbad
    assert out['sysram_edge'] == [[0, ERR, ERR], [0, 0, OK], 0xbad], \
        out['sysram_edge']
    # TZMA1 locked at 0x20 pages (128 KiB); the locked gated index
    # stays open when DECPROT is rewritten
    assert out['lock'] == [OK, OK, 0x8000_0020, OK, OK, 3, [ERR, ERR],
                           0], out['lock']
    i0 = [i for n, i in gated if n < 16][-1]
    index = {i: n for n, i in gated}
    for i, acc in out['closed_again'].items():
        # DECPROT0 cleared: the others still open (0b11)
        want = [OK, OK] if i == i0 or index[i] >= 16 else [ERR, ERR]
        assert acc == want, (i, acc)
    # DECPROT1..5 cleared: every gated index but the locked one closed
    assert out['all_closed_w'] == [OK] * 5, out['all_closed_w']
    for i, acc in out['all_closed'].items():
        assert acc == ([OK, OK] if i == i0 else [ERR, ERR]), (i, acc)
    # U361: after a system reset every gate is closed again (re-driven),
    # TZMA1 secure again, the locks released
    t = out['after_reset']
    check_state(t, gated, opened=False)
    assert [x[1:] for x in t['sysram']] == [[ERR, ERR]] * 2, t['sysram']
    assert t['etzpc'] == [0x3ff, 0x3ff, 0, 0], t['etzpc']
    assert t['decprot'] == RESET_DECPROT, t['decprot']
    # a reset does not clear the RAMs
    assert out['contents'] == [0x5ec0_0000, 0xbad, 0xb4c0_0004], \
        out['contents']


def test_machine_synthetic():
    """The secure map of the DK2 built over the synthetic SVD."""
    out = run_child(CHILD, 'synthetic')
    assert len(out['gated']) == SYNTH_GATE_COUNT and 'usart2' in out, \
        (len(out['gated']), out['gated'])
    check_machine(out)
    check_tt_fdcan(out, svd_blocks=False)


test_machine_synthetic.machine = True


def test_machine():
    """The secure map of the DK2 built over the pinned ST SVD."""
    out = run_child(CHILD, os.environ.get(SVD_ENV, ''))
    assert len(out['gated']) == ST_GATE_COUNT, \
        f'gate count pin: {len(out["gated"])} != {ST_GATE_COUNT}'
    assert 'usart3' in out
    check_machine(out)
    check_tt_fdcan(out, svd_blocks=True)


test_machine.machine = True
test_machine.svd = True


# A guest executing from behind a TZMA port

GUEST = r'''
import json, struct, sys
from pyqemu.board import *
target = sys.argv[1]

CPU = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_SMC = 1
ETZPC = 0x5c00_7000
SYSRAM = 0x2ffc_0000
ROMPORT = 0x0010_0000      # TZMA0 port, no downstream
RESULT = 0x100
S, NS = Attrs(secure=True), Attrs(secure=False)


def movw(rd, imm):
    return 0xe3000000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


# at 0 (RAM): jump to SYSRAM
BOOT = struct.pack('<3I', movw(0, SYSRAM & 0xffff), movt(0, SYSRAM >> 16),
                   0xe12fff10)                         # bx r0
# in SYSRAM (secure at reset): store a marker and the word at SYSRAM +
# 0x100, PSCI SYSTEM_OFF
CODE = struct.pack('<11I',
    movw(1, RESULT), movt(1, 0),
    movw(2, 0x600d), movt(2, 0xc0de),
    0xe5812000,                         # str r2, [r1]
    0xe59f3010,                         # ldr r3, [pc, #16] (CODE + 0x2c)
    0xe5813004,                         # str r3, [r1, #4]
    movw(0, 0x0008), movt(0, 0x8400),   # r0 = PSCI SYSTEM_OFF
    0xe1600070,                         # smc #0
    0xeafffffe)                         # b .
CODE += struct.pack('<I', 0x5a5a_a5a5)
keep = {}


def build(m):
    m.add_cpu(CPU, has_el3=True, **{'psci-conduit': PSCI_CONDUIT_SMC})
    m.add_ram('ram', 0, 0x1_0000)
    m.memory.write(0, BOOT)
    bus = m.add_view('sysram-bus', base=None)
    keep['sysram'] = m.add_ram('sysram', 0, 0x4_0000, container=bus)
    etzpc = Device('stm32mp1-etzpc', **{'tzma1-downstream': bus})
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    etzpc.mmio[1].map(ROMPORT)
    etzpc.mmio[2].map(SYSRAM)
    # the unrealize of an ETZPC with a linked, mapped port
    extra = Device('stm32mp1-etzpc', **{'tzma1-downstream': bus,
                                        'tzma1-size': 0x1000})
    m.attach(extra, name='etzpc_extra')
    extra.mmio[0].map(0x5d00_0000)
    extra.mmio[2].map(0x5d10_0000)
    extra.destroy()
    keep['bus'] = bus


m = Machine.local(target, build)
ext = m._ext


def rd(addr, attrs=S):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return ['err', e.result]


out = {}
m.memory.write(SYSRAM, CODE, attrs=S)
out['load'] = [rd(SYSRAM + 0x2c), rd(SYSRAM + 0x2c, NS),
               int.from_bytes(keep['bus'].read(0x2c, 4), 'little')]
out['romport'] = [rd(ROMPORT), rd(ROMPORT, NS)]
# an unspecified access (an image loader) counts as secure on a port
out['unspecified'] = rd(SYSRAM + 0x2c, None)
out['status'] = m.run()
out['guest'] = [rd(RESULT), rd(RESULT + 4)]
m.close()
print(json.dumps(out))
'''


def test_guest():
    """A secure CPU runs from a RAM behind a TZMA port; port edge cases."""
    out = run_child(GUEST, MODULE.split('_qemu_', 1)[-1])
    assert out['load'] == [0x5a5a_a5a5, ERR, 0x5a5a_a5a5], out
    assert out['romport'] == [['err', 2], ['err', 2]], out
    assert out['unspecified'] == 0x5a5a_a5a5, out
    assert out['status'] == 0, out
    assert out['guest'] == [0xc0de_600d, 0x5a5a_a5a5], out


test_guest.machine = True


# The vCPU TLB sees a TZMA1 reconfiguration

TLB_GUEST = r'''
import json, struct, sys
from pyqemu.board import *
target = sys.argv[1]

CPU = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_SMC = 1
ETZPC = 0x5c00_7000
SYSRAM = 0x2ffc_0000
TTB = 0x4000
RESULT = 0x8000            # slot k at RESULT + 8k: [abort flag, value]
PASS = RESULT + 0x80       # 0 in the first pass, 1 after the reset
A = SYSRAM + 0x1_0000      # page 16 of SYSRAM
B = SYSRAM + 0x3_0000      # page 48 of SYSRAM
S, NS = Attrs(secure=True), Attrs(secure=False)


def movw(rd, imm):
    return 0xe3000000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def li(rd, imm):
    return [movw(rd, imm & 0xffff), movt(rd, imm >> 16)]


def branch(at, to, cond=0xe):
    return cond << 28 | 0x0a000000 | ((to - at - 8) >> 2) & 0xffffff


HANG = 0xeafffffe
SMC = 0xe1600070


def step(base_reg, slot):
    # r9 = 0; r3 = 0xdead; ldr r3, [base]; RESULT[slot] = r9, r3
    return [0xe3a09000, movw(3, 0xdead), 0xe5903000 | base_reg << 16,
            0xe5819000 | 8 * slot, 0xe5813000 | (8 * slot + 4)]


def tzma1(pages):
    # mov r4, #pages; str r4, [r5, #4] (ETZPC TZMA1_SIZE)
    return [0xe3a04000 | pages, 0xe5854004]


# Secure SVC with the MMU on, SYSRAM mapped by a section with NS = 1,
# so its loads are non-secure while the CPU stays secure and writes
# the ETZPC.  Pass 1: A closed (reset), TZMA1 = 16 pages: A open,
# TZMA1 = 32 pages: A closed again, B open; PSCI SYSTEM_RESET.  Pass 2
# (TZMA1 0x3FF again): B closed; PSCI SYSTEM_OFF.  A data abort sets
# r9 and returns to the next instruction.
words = [0] * 16
words[0] = branch(0, 0x40)
for k in range(1, 16):
    words[k] = HANG
words[4] = branch(0x10, 0x30)              # data abort vector
words[12] = 0xe3a09001                     # 0x30: mov r9, #1
words[13] = 0xe25ef004                     # subs pc, lr, #4
start = li(0, TTB) + [0xee020f10,          # TTBR0
                      0xe3a00001, 0xee030f10,   # DACR: domain 0 client
                      0xee110f10, 0xe3800001, 0xee010f10,  # SCTLR.M
                      0xf57ff06f]          # isb
start += li(1, RESULT) + li(5, ETZPC) + li(2, A) + li(6, B)
start += [0xe5917080, 0xe3570000]          # ldr r7, [r1, #0x80]; cmp
pass1 = (step(2, 0) + tzma1(0x10) + step(2, 1) + tzma1(0x20) +
         step(2, 2) + step(6, 3) +
         [0xe3a08001, 0xe5818080] +         # PASS = 1
         li(0, 0x8400_0009) + [SMC, HANG])  # PSCI SYSTEM_RESET
pass2 = step(6, 4) + li(0, 0x8400_0008) + [SMC, HANG]   # SYSTEM_OFF
bne_at = 0x40 + 4 * len(start)
pass2_at = bne_at + 4 + 4 * len(pass1)
code = words + start + [branch(bne_at, pass2_at, 0x1)] + pass1 + pass2
PROGRAM = struct.pack(f'<{len(code)}I', *code)
assert len(PROGRAM) < TTB
SECTION = 0xc02                            # section, AP full access
TABLE = {0x000: SECTION, 0x2ff: 0x2ff0_0000 | SECTION | 1 << 19,
         0x5c0: 0x5c00_0000 | SECTION}


def build(m):
    m.add_cpu(CPU, has_el3=True, **{'psci-conduit': PSCI_CONDUIT_SMC})
    m.add_ram('ram', 0, 0x1_0000)
    m.memory.write(0, PROGRAM)
    for idx, desc in TABLE.items():
        m.memory.write(TTB + 4 * idx, desc.to_bytes(4, 'little'))
    bus = m.add_view('sysram-bus', base=None)
    m.add_ram('sysram', 0, 0x4_0000, container=bus)
    etzpc = Device('stm32mp1-etzpc', **{'tzma1-downstream': bus})
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    etzpc.mmio[2].map(SYSRAM)


m = Machine.local(target, build)
m.memory.write(A, (0xa0a0_a0a0).to_bytes(4, 'little'), attrs=S)
m.memory.write(B, (0xb0b0_b0b0).to_bytes(4, 'little'), attrs=S)
out = {'status': m.run()}
out['slots'] = [list(struct.unpack('<2I', m.memory.read(RESULT + 8 * k, 8)))
                for k in range(5)]
out['pass'] = int.from_bytes(m.memory.read(PASS, 4), 'little')
out['tzma1'] = int.from_bytes(m.memory.read(ETZPC + 4, 4, attrs=S),
                              'little')
m.close()
print(json.dumps(out))
'''


def test_tlb():
    """The vCPU TLB sees TZMA1 writes and the reset (U380 review)."""
    out = run_child(TLB_GUEST, MODULE.split('_qemu_', 1)[-1])
    fault = [1, 0xdead]
    assert out['status'] == 0 and out['pass'] == 1, out
    assert out['tzma1'] == 0x3ff, out
    assert out['slots'] == [
        fault,                  # reset: A secure
        [0, 0xa0a0_a0a0],       # TZMA1 16 pages: A open (TLB refilled)
        fault,                  # TZMA1 32 pages: A secure again
        [0, 0xb0b0_b0b0],       # B open
        fault,                  # after the system reset: B secure
    ], out


test_tlb.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        reason = None
        if getattr(fn, 'machine', False):
            reason = _skip_machine()
        if reason is None and getattr(fn, 'svd', False) and svd() is None:
            reason = 'the pinned STM32MP157 SVD is not available locally'
        if reason:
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
