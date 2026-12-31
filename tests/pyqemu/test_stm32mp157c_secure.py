#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP157C-DK2 secure map (qemu:U380, U383; G11 narrowed on
# 2026-12-25, D65, G6): the boot ROM is the only permanently secure-only
# memory; SYSRAM is behind the ETZPC TZMA1 port, and every peripheral
# and memory with an ETZPC DECPROT index (all 80 assigned indices, those
# secure at reset, DECPROT0 indices 0..12 but the reserved 6, and those
# non-secure at reset alike) behind a firewall driven by its DECPROT lines: a
# pyqemu-attrs-gate for a peripheral, a pyqemu-attrs-iommu IOMMU port for
# the six memories with an index of their own (BKPSRAM, SRAM1..4,
# RETRAM; qemu:U395).  GPIOZ has no DECPROT index (D90: RM0436 Table 94
# reserves index 6; GPIOZ is TrustZone-aware by its own SECCFGR): over
# the ST SVD it is the C stm32mp1-gpio with secure-pins, not gated, and a
# non-secure access to a secure pin's bits reads zero without an error.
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
#   padding past the RAM is a decode error; SRAM1 (index 80) and
#   BKPSRAM (index 1) follow all four DECPROT values behind their
#   IOMMU ports, and a DECPROT lock freezes a port's permission; once
#   the reset is over an attribute-less access (address_space_write_
#   rom(), an unspecified read) counts as non-secure there (D72), so it
#   reaches SRAM1 (0b11) and not BKPSRAM (0b00) (U395); TZMA1 opens the
#   top of SYSRAM page by page, TZMA0 does not open the ROM; non-secure
#   ETZPC writes are refused; DECPROT and TZMA locks; DECPROT1..5
#   cleared close every other index; a system reset restores the reset
#   DECPROT values (the gates clear their inputs, the ETZPC re-drives
#   them in its reset exit: U361), so the reset-secure targets are
#   closed and the others open again, and restores TZMA1, so the TZMA
#   port's translations are dropped;
# - guest RAM port (child process, U395): a secure CPU executes code
#   from a RAM behind a pyqemu-attrs-iommu port driven by ETZPC DECPROT
#   80 (SRAM1), through a secure and a non-secure (NS=1 section) mapping
#   of the same page, under each DECPROT value: the code runs where the
#   world may read (0b01 non-secure: through the port's filter region),
#   a fetch the port refuses is a prefetch abort and a refused store a
#   data abort; each DECPROT write after the code ran must reach the
#   vCPU TLB (the port unmaps its translations); the code is put in the
#   RAM by address_space_write_rom() on the ready machine (unspecified
#   attributes, non-secure: SRAM1 is 0b11); the unrealize of a linked,
#   mapped port under the sanitizers;
# - reset-time loaders (child process, U395): on the DK2 over the
#   synthetic SVD, "-device loader,file=" ELF segments (ROM blobs,
#   written by rom_reset() in the system reset's hold phase, after the
#   ports cleared their deny levels and before the ETZPC re-drives them
#   in its exit phase) reach BKPSRAM (DECPROT 0b00) and SRAM1 at the
#   first reset and at every later one, even with SRAM1 made secure;
#   "-device loader,data=" (a reset handler registered before the sysbus
#   tree) runs before the ports' hold phase and sees the levels of
#   before the reset: all low at the first reset, BKPSRAM's and a
#   secured SRAM1's high at a later one (refused), BKPSRAM opened
#   (0b11) before the reset low again;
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

# Deliberate pins (U383 review, U396, U395): gate and port counts and
# multi-block gate window sizes are pinned so a change to the synthetic
# fixture (stm32mp157_synth.py) or the ST SVD pin (D22, D76) is noticed
# here.  Update them together with the fixture/SVD pin, not silently.
# The DECPROT targets are 19 (synthetic) and 80 (ST; 81 before D90
# removed the false GPIOZ index 6); the six memories with an index of
# their own (BKPSRAM, SRAM1..4, RETRAM) are behind an IOMMU port since
# U395, not a pyqemu-attrs-gate, so 13 and 74 gates; the synthetic
# fixture gained the ETH blocks in U492 (20 targets, 14 gates).
SYNTH_GATE_COUNT = 14
ST_GATE_COUNT = 74
PORT_COUNT = 6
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
    assert len(etzpc.DECPROT) == 80
    # indices reserved in the firmware headers, and 6 (RM0436 Table 94,
    # D90: not GPIOZ)
    for n in (6, 13, 14, 15, 42, 43, 45, 46, 47, 50, 63, 76, 77, 78, 79,
              95):
        assert n not in ids, n
    assert [name for _, name in etzpc.RESET_SECURE] == [
        'STGENC', 'BKPSRAM', 'IWDG1', 'USART1', 'SPI6', 'I2C4',
        'RNG1', 'HASH1', 'CRYP1', 'DDRCTRL', 'DDRPHYC', 'I2C6']
    # D90: GPIOZ is TrustZone-aware by its SECCFGR, not ETZPC-gated
    assert 'GPIOZ' not in {name for _, name in etzpc.DECPROT}
    assert 'gpioz' not in {i for _, i in dk2.GATED}
    assert dk2.GPIO_SECURE_PORTS == ('GPIOZ',)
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
    assert len(set(gids)) == 80
    assert dict(dk2.GATED)[30] == 'usart2' and dict(dk2.GATED)[16] == 'tim2'
    assert dict(dk2.GATED)[32] == 'usart4'
    # U492: the three ETH SVD blocks are the one C node eth
    assert dk2.GATE_MEMBERS['eth'] == ('eth',)
    assert dk2.GATE_MEMBERS['tt_fdcan'] == \
        ('fdcan1', 'fdcan2', 'ccu')
    # U402: the FDCAN message RAM, a memory node in the TT_FDCAN view
    assert dict(dk2.GATE_MEMORY) == {'tt_fdcan': ('fdcan_mram',)}
    assert ('fdcan_mram', 'ram', MRAM_BASE, MRAM_SIZE) in dk2.MEMORY
    assert dict(dk2.GATED)[62] == 'tt_fdcan'
    mem = {k for k, *_ in dk2.MEMORY}
    assert {i for i in gids if i in mem} == {
        'bkpsram', 'sram1', 'sram2', 'sram3', 'sram4', 'retram'}
    # U395: those six behind an IOMMU port each, in DECPROT order
    assert dk2.PORT_MEMORY == ('bkpsram', 'sram1', 'sram2', 'sram3',
                               'sram4', 'retram')
    assert (dk2.GATE_TYPE, dk2.PORT_TYPE) == ('pyqemu-attrs-gate',
                                              'pyqemu-attrs-iommu')
    assert set(dk2.GATE_MEMBERS) == set(gids) - mem


def _ir_gates(m):
    return {d.id[:-5] for d in m.devices if d.id.endswith(('-gate', '-port'))}


def _fw(i):
    """The firewall device id of DECPROT target ``i`` (U395)."""
    return f'{i}-port' if i in dk2.PORT_MEMORY else f'{i}-gate'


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
    # U492: the C ETH node sits at the ETH_MAC_MMC block's base
    if 'eth_mac_mmc' in svd_base:
        svd_base['eth'] = svd_base['eth_mac_mmc']
    gated = [(n, i) for n, i in dk2.GATED if i in mem or
             any(x in svd_base for x in dk2.GATE_MEMBERS[i]) or
             i in dk2.GATE_MEMORY]
    assert {i for _, i in gated} >= {'bkpsram', 'sram1', 'retram'}
    # a gate per peripheral target, an IOMMU port per memory (U395)
    assert sorted(f'{i}-gate' for _, i in gated
                  if i not in dk2.PORT_MEMORY) == \
        sorted(i for i in devs if i.endswith('-gate'))
    assert sorted(f'{i}-port' for _, i in gated if i in dk2.PORT_MEMORY) == \
        sorted(i for i in devs if i.endswith('-port'))
    links = {link.id: link for link in m.irq_links}
    for n, i in gated:
        g = devs[_fw(i)]
        kind = dk2.PORT_TYPE if i in dk2.PORT_MEMORY else dk2.GATE_TYPE
        assert (g.qom_type, g.links['downstream'].view) == \
            (kind, f'{i}-bus'), g
        assert i not in dk2.PORT_MEMORY or i in mem, i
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
                (_fw(i), gin)
    # + the TZC's tzcint; the U373 Python peripherals' GIC links on top
    py = [x for x in links.values()
          if x.source.device in {'bsec', 'hsem', 'ipcc', 'rng1', 'rng2',
                                 'rtc', 'tamp'}]
    # U425: and the C FDCAN controllers' two GIC links each
    py += [x for x in links.values()
           if x.source.device in {'fdcan1', 'fdcan2'}]
    # U443: and the C console UART's (UART4, SVD USART4) GIC link
    py += [x for x in links.values() if x.source.device == 'usart4']
    # U444: and the C SD/MMC host's (SDMMC1) GIC link
    py += [x for x in links.values() if x.source.device == 'sdmmc1']
    # U461: and the C I2C4 controller's (the STPMIC1's bus) GIC link
    py += [x for x in links.values() if x.source.device == 'i2c4']
    # U472: and the board inputs' USER button link (to GPIOA pin 14)
    py += [x for x in links.values() if x.source.device == 'inputs']
    # U492: and the C ETH node's GIC link (ETH1, SPI 61)
    py += [x for x in links.values() if x.source.device == 'eth']
    # U481: and the Python LPTIM1-5's GIC links
    py += [x for x in links.values()
           if x.source.device in {f'lptim{n}' for n in range(1, 6)}]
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
    # the memories: ports, no gate (U395)
    for i in dk2.PORT_MEMORY:
        assert f'{i}-gate' not in devs, i
    assert [(o.name, o.line) for o in e.irq_out
            if o.name.startswith('usart2_')] == [
        ('usart2_s', 'deny-secure[30]'),
        ('usart2_ns_r', 'deny-nonsecure-read[30]'),
        ('usart2_ns_w', 'deny-nonsecure-write[30]')]
    return gated


def _check_counts(gated, gates):
    ports = [i for _, i in gated if i in dk2.PORT_MEMORY]
    assert len(ports) == PORT_COUNT, f'port count pin: {ports}'
    assert len(gated) - len(ports) == gates, \
        f'gate count pin: {len(gated) - len(ports)} != {gates}'


def test_ir_synthetic():
    """The secure map over the synthetic SVD (pure Python)."""
    gated = check_ir(synth.svd(), strict_gates=False)
    # Deliberate pin: the 12 reset-secure targets, USART2, SRAM1..4,
    # RETRAM, TT_FDCAN (the FDCAN message RAM alone, U402) and ETH
    # (U492) over the synthetic SVD; BKPSRAM, SRAM1..4 and RETRAM behind
    # ports (U395), the 14 others behind gates (SYNTH_GATE_COUNT).  The
    # synthetic
    # GPIOZ block has no SECCFGR: an ungated SVD stub (D90).
    _check_counts(gated, SYNTH_GATE_COUNT)
    assert sum(etzpc.reset_secure(n) for n, _ in gated) == 12


def test_ir():
    """The secure map over the pinned ST SVD (pure Python)."""
    gated = check_ir(svd())
    # Deliberate pin: every assigned DECPROT index, multi-block ones
    # included (U383), over the pinned ST SVD: 74 gates (ST_GATE_COUNT)
    # and the 6 memory ports (U395).
    _check_counts(gated, ST_GATE_COUNT)
    ids = {i for _, i in gated}
    assert {'tim2', 'usart2', 'usart4', 'hdmi_cec', 'quadspi', 'rng2',
            'tt_fdcan', 'adc', 'eth'} <= ids
    # D90: GPIOZ is the C GPIO with its SECCFGR pins, in the system
    # memory without a gate (RM0436 Table 87, 13.4.12: SEC0..7, reset
    # 0xFF)
    devs = {d.id: d for d in dk2.prepare_machine(svd()).machine.devices}
    z = devs['gpioz']
    assert (z.impl, z.qom_type) == ('qom', dk2.GPIO_TYPE), z
    assert (z.props['secure-pins'], z.props['seccfgr-reset']) == \
        (0xFF, 0xFF), z.props
    assert [(x.base, x.size, x.container) for x in z.mmio] == \
        [(0x5400_4000, dk2.GPIO_MMIO_SIZE, None)], z.mmio
    assert 'gpioz-gate' not in devs and 'gpioz' not in ids


test_ir.svd = True


def test_gpioz_strict():
    """
    D90: a strict build fails closed when the TrustZone-aware GPIOZ is
    absent, renamed or without SECCFGR (it has no DECPROT gate whose
    strict check would catch it); a subset build accepts the three.
    """
    s = svd()

    def variant(fn):
        return dataclasses.replace(s, peripherals=tuple(
            q for q in (fn(p) for p in s.peripherals) if q is not None))

    def no_seccfgr(p):
        if p.name != 'GPIOZ':
            return p
        regs = tuple(r for r in p.registers.registers
                     if not r.name.endswith('SECCFGR'))
        return dataclasses.replace(p, registers=dataclasses.replace(
            p.registers, registers=regs))

    for what, fn, want in (
            ('absent', lambda p: None if p.name == 'GPIOZ' else p,
             'no such block'),
            ('renamed', lambda p: dataclasses.replace(p, name='GPIOZZ')
             if p.name == 'GPIOZ' else p, 'no such block'),
            ('no SECCFGR', no_seccfgr, 'has no SECCFGR')):
        cut = variant(fn)
        try:
            dk2.machine_ir(cut)
        except SchemaError as e:
            assert want in str(e) and 'GPIOZ' in str(e), (what, e)
            assert e.at == 'devices.gpioz', (what, e.at)
        else:
            raise AssertionError(f'strict build accepted GPIOZ {what}')
        assert dk2.machine_ir(cut, strict_gates=False), what


test_gpioz_strict.svd = True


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
SRAM1 = 0x3000_0000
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
    def fw(i):
        return f'{i}-port' if i in dk2.PORT_MEMORY else f'{i}-gate'

    gated = [(n, i) for n, i in dk2.GATED if fw(i) in c.devices]
    bases = {i: c.devices[fw(i)].mmio[0].addr for _, i in gated}
    out['kinds'] = {i: c.devices[fw(i)].type for _, i in gated}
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
    # U395: once the reset is over, an attribute-less access (address_
    # space_write_rom(), as the loaders use, but after the reset; an
    # unspecified read) is non-secure on a port (D72): it reaches SRAM1
    # (0b11), not BKPSRAM (0b00).  The reset-time loaders are
    # test_reset_loaders.
    mem.write_rom(SRAM1 + 0x10, (0x10ad_0010).to_bytes(4, 'little'))
    mem.write_rom(BKPSRAM + 0x10, (0x10ad_0010).to_bytes(4, 'little'))
    out['attrless'] = [rd(mem, SRAM1 + 0x10, S), rd(mem, BKPSRAM + 0x10, S),
                     rd(mem, SRAM1 + 0x10, None),
                     rd(mem, BKPSRAM + 0x10, None)]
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
    # U395: SRAM1 (index 80, DECPROT5[1:0]) and BKPSRAM (index 1,
    # DECPROT0[3:2]) behind their IOMMU ports under the four DECPROT
    # values; the data is kept; then the reset values again
    def ram_port(off, shift, field, base, rest):
        r = ereg(off, rest & ~(3 << shift) | field << shift)
        return [r, ereg(off) >> shift & 3, access(base),
                access(base, 0x1_FFFC if base == SRAM1 else 0xFFC),
                rd(mem, base, None)]

    wr(mem, SRAM1 + 0x20, 0x5a41_0020, S)
    out['sram1'] = [ram_port(0x024, 0, f, SRAM1, 0xffff_ffff)
                    for f in (0b00, 0b01, 0b10, 0b11)]
    out['bkpsram'] = [ram_port(0x010, 2, f, BKPSRAM, 0)
                      for f in (0b00, 0b01, 0b10, 0b11)]
    ereg(0x010, 0)
    out['ram_kept'] = [rd(mem, SRAM1 + 0x20, NS), rd(mem, BKPSRAM + 4, S)]
    # the D74 ready values stay readable by the secure world
    # D90: GPIOZ (the C GPIO, no ETZPC gate) at reset, every pin secure:
    # a non-secure read of a secure pin's bits is zero, not a bus error
    # (Linux stm32_pmx_get_mode reads GPIOZ+0x20), a non-secure write
    # to SECCFGR is discarded, a secure one opens the pins
    if c.devices.get('gpioz') and c.devices['gpioz'].type == 'stm32mp1-gpio':
        Z = 0x5400_4000
        out['gpioz'] = [rd(mem, Z + 0x20, NS), rd(mem, Z + 0x30, NS),
                        rd(mem, Z + 0x30, S), rd(mem, Z, S), rd(mem, Z, NS),
                        wr(mem, Z + 0x30, 0, NS), rd(mem, Z + 0x30, S),
                        wr(mem, Z + 0x30, 0, S), rd(mem, Z, NS),
                        wr(mem, Z + 0x20, 0x7777_7777, NS),
                        rd(mem, Z + 0x20, S), wr(mem, Z + 0x30, 0xFF, S),
                        rd(mem, Z + 0x20, NS)]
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
    # U395: a lock on a RAM port's index: SRAM1 (80) 0b01, locked
    # (DECPROT_LOCK2 bit 16); later DECPROT5 writes change nothing
    lk = [ereg(0x024, 1), ereg(0x038, 1 << 16)]
    for value in (0xffff_ffff, 0, 0xffff_fffe):
        lk += [ereg(0x024) & 3, access(SRAM1, 0x40)]
        lk.append(ereg(0x024, value))
    out['ram_lock'] = lk[:-1]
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


def check_ram_ports(out):
    """
    U395: BKPSRAM, SRAM1..4 and RETRAM behind IOMMU ports; SRAM1 and
    BKPSRAM under each DECPROT value; after the reset the D72 rule for
    unspecified attributes (non-secure), so an attribute-less write
    reaches a port RAM only while the non-secure world may write it; a
    DECPROT lock on SRAM1 freezes its port.
    """
    for i, kind in out['kinds'].items():
        want = dk2.PORT_TYPE if i in dk2.PORT_MEMORY else dk2.GATE_TYPE
        assert kind == want, (i, kind)
    assert sorted(i for i in out['kinds'] if i in dk2.PORT_MEMORY) == \
        sorted(dk2.PORT_MEMORY), out['kinds']
    assert out['attrless'] == [0x10ad_0010, 0, 0x10ad_0010, ERR], \
        out['attrless']
    for name in ('sram1', 'bkpsram'):
        for got, field, want in zip(out[name], (0b00, 0b01, 0b10, 0b11),
                                    (CLOSED, RO, DENIED, OPEN)):
            r, value, first, last, unspecified = got
            assert (r, value) == (OK, field), (name, got)
            assert first == want and last == want, (name, field, got)
            # an unspecified read is a non-secure one
            assert (unspecified == ERR) == (field in (0b00, 0b10)), \
                (name, field, got)
    assert out['ram_kept'] == [0x5a41_0020, 0xb4c0_0004], out['ram_kept']
    # SRAM1 0b01 locked (DECPROT_LOCK2 bit 16): DECPROT5 writes of 0b11
    # and 0b00 leave the field and the port's permission at 0b01
    assert out['ram_lock'] == [OK, OK, 1, RO, OK, 1, RO, OK, 1, RO], \
        out['ram_lock']


def check_machine(out):
    gated = out['gated']
    check_ram_ports(out)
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
    if 'gpioz' in out:
        # D90: SECCFGR 0xFF at reset, readable by both worlds; secure
        # pins 0..7 RAZ/WI for non-secure accesses, no bus error
        assert out['gpioz'] == [0, 0xFF, 0xFF, 0xFFFF_FFFF, 0xFFFF_0000,
                                OK, 0xFF, OK, 0xFFFF_FFFF, OK,
                                0x7777_7777, OK, 0], out['gpioz']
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
    assert len(out['gated']) == SYNTH_GATE_COUNT + PORT_COUNT and \
        'usart2' in out, (len(out['gated']), out['gated'])
    check_machine(out)
    check_tt_fdcan(out, svd_blocks=False)


test_machine_synthetic.machine = True


def test_machine():
    """The secure map of the DK2 built over the pinned ST SVD."""
    out = run_child(CHILD, os.environ.get(SVD_ENV, ''))
    assert 'gpioz' in out, 'D90: GPIOZ is not the C GPIO'
    assert len(out['gated']) == ST_GATE_COUNT + PORT_COUNT, \
        f'target count pin: {len(out["gated"])} != ' \
        f'{ST_GATE_COUNT} + {PORT_COUNT}'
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


# A guest executing from a RAM behind a DECPROT IOMMU port (U395)

PORT_GUEST = r"""
import json, struct, sys
from pyqemu.board import *
target = sys.argv[1]

CPU = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_SMC = 1
PORT = 'pyqemu-attrs-iommu'
ETZPC = 0x5c00_7000
SRAM1 = 0x3000_0000        # the port, ETZPC DECPROT 80 (DECPROT5[1:0])
NS_VA = 0x4000_0000        # SRAM1 again, through an NS = 1 section
SIZE = 0x2_0000
TTB = 0x4000
RESULT = 0x8000            # slot k at RESULT + 8k: [abort, value]
S, NS = Attrs(secure=True), Attrs(secure=False)


def movw(rd, imm):
    return 0xe3000000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def li(rd, imm):
    return [movw(rd, imm & 0xffff), movt(rd, imm >> 16)]


def branch(at, to):
    return 0xea000000 | ((to - at - 8) >> 2) & 0xffffff


HANG = 0xeafffffe
SMC = 0xe1600070
# the function in SRAM1: r0 = 0xf00d1234; bx lr
FUNC = struct.pack('<3I', movw(0, 0x1234), movt(0, 0xf00d), 0xe12fff1e)

# vectors: prefetch abort r9 = 1, back to r8 (the return address of the
# call); data abort r9 = 2, back to the next instruction
words = [HANG] * 16
words[0] = branch(0, 0x40)
words[3] = branch(0x0c, 0x20)
words[4] = branch(0x10, 0x28)
words[8:10] = [0xe3a09001, 0xe1b0f008]     # mov r9, #1; movs pc, r8
words[10:12] = [0xe3a09002, 0xe25ef004]    # mov r9, #2; subs pc, lr, #4
code = list(words)
code += li(0, TTB) + [0xee020f10,          # TTBR0
                      0xe3a00001, 0xee030f10,   # DACR: domain 0 client
                      0xee110f10, 0xe3800001, 0xee010f10,  # SCTLR.M
                      0xf57ff06f]          # isb
code += li(1, RESULT) + li(5, ETZPC) + li(4, SRAM1) + li(6, NS_VA)
slots = []


def call(reg, what):
    # r9 = 0; r0 = 0xdead; r8 = after; blx reg; after: RESULT[k] = r9, r0
    k = len(slots)
    slots.append(what)
    after = 4 * len(code) + 4 * 5
    code.extend([0xe3a09000, movw(0, 0xdead)] + li(8, after) +
                [0xe12fff30 | reg, 0xe5819000 | 8 * k,
                 0xe5810000 | (8 * k + 4)])


def store(reg, what):
    # r9 = 0; [reg + 0x100 + 4k] = 0x5100 + k; RESULT[k] = r9, 0
    k = len(slots)
    slots.append(what)
    code.extend([0xe3a09000, movw(3, 0x5100 + k),
                 0xe5803000 | reg << 16 | (0x100 + 4 * k),
                 0xe5819000 | 8 * k])


def decprot(field):
    # DECPROT5: index 80 = field, the others 0b11
    code.extend(li(7, 0xffff_fffc | field) + [0xe5857024])


call(4, 's 11')
call(6, 'ns 11')
decprot(0b00)
call(4, 's 00')
call(6, 'ns 00')
store(6, 'ns store 00')
decprot(0b01)
call(6, 'ns 01')
store(6, 'ns store 01')
call(4, 's 01')
decprot(0b10)
call(4, 's 10')
call(6, 'ns 10')
store(4, 's store 10')
decprot(0b11)
call(4, 's 11 again')
call(6, 'ns 11 again')
store(6, 'ns store 11')
code += li(0, 0x8400_0008) + [SMC, HANG]     # PSCI SYSTEM_OFF
PROGRAM = struct.pack(f'<{len(code)}I', *code)
assert len(PROGRAM) < TTB
SECTION = 0xc02                            # section, AP full access
TABLE = {0x000: SECTION, 0x300: SRAM1 | SECTION,
         0x400: SRAM1 | SECTION | 1 << 19, 0x5c0: 0x5c00_0000 | SECTION}
keep = {}


def build(m):
    m.add_cpu(CPU, has_el3=True, **{'psci-conduit': PSCI_CONDUIT_SMC})
    m.add_ram('ram', 0, 0x1_0000)
    m.memory.write(0, PROGRAM)
    for idx, desc in TABLE.items():
        m.memory.write(TTB + 4 * idx, desc.to_bytes(4, 'little'))
    bus = m.add_view('sram1-bus', base=None)
    m.add_ram('sram1', 0, SIZE, container=bus)
    etzpc = Device('stm32mp1-etzpc')
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    port = Device(PORT, downstream=bus, size=SIZE)
    m.attach(port, name='sram1-port')
    port.mmio[0].map(SRAM1)
    etzpc._connect_gpio_out(80, 'deny-secure', port.gpio_in(0))
    for name in ('deny-nonsecure-read', 'deny-nonsecure-write'):
        etzpc._connect_gpio_out(80, name, port.gpio_in(0, name))
    # the unrealize of a linked, mapped port
    extra = Device(PORT, downstream=bus, size=0x1000)
    m.attach(extra, name='extra-port')
    extra.mmio[0].map(0x5d00_0000)
    extra.destroy()
    keep['port'] = port


m = Machine.local(target, build)
ext = m._ext


def rd(addr, attrs=S):
    try:
        return int.from_bytes(m.memory.read(addr, 4, attrs=attrs), 'little')
    except ext.MemoryAccessError as e:
        return ['err', e.result]


out = {}
# address_space_write_rom() on the ready machine (unspecified
# attributes: non-secure, D72) fills SRAM1, 0b11 after the reset
m.memory.write_rom(SRAM1, FUNC)
out['load'] = [rd(SRAM1 + 8), rd(SRAM1 + 8, NS), rd(SRAM1 + 8, None)]
port = keep['port']
out['status'] = m.run()
out['slots'] = dict(zip(slots, (list(struct.unpack(
    '<2I', m.memory.read(RESULT + 8 * k, 8))) for k in range(len(slots)))))
out['stores'] = {w: rd(SRAM1 + 0x100 + 4 * k)
                 for k, w in enumerate(slots) if 'store' in w}
out['counters'] = [port.props['blocked'], port.props['forwarded']]
# a system reset: the port clears its levels, the ETZPC re-drives index
# 80 at its reset value (0b11): both worlds again
m.memory.write(ETZPC + 0x24, (0xffff_fffc).to_bytes(4, 'little'), attrs=S)
out['closed'] = [rd(SRAM1 + 8, S), rd(SRAM1 + 8, NS)]
m.reset()
out['after_reset'] = [rd(SRAM1 + 8, S), rd(SRAM1 + 8, NS)]
keep.clear()
del port
m.close()
print(json.dumps(out))
"""


def test_ram_port_guest():
    """
    U395: a guest executes code from a RAM behind a DECPROT IOMMU port,
    in both worlds, under each DECPROT value, and its TLB sees each
    change.
    """
    out = run_child(PORT_GUEST, MODULE.split('_qemu_', 1)[-1])
    ret, pabt, dabt = 0xf00d_1234, [1, 0xdead], [2, 0]
    assert out['load'] == [0xe12f_ff1e] * 3, out['load']
    assert out['status'] == 0, out
    assert out['slots'] == {
        's 11': [0, ret], 'ns 11': [0, ret],
        # 0b00: the non-secure fetch and store abort (TLB invalidated
        # after both worlds executed from the page)
        's 00': [0, ret], 'ns 00': pabt, 'ns store 00': dabt,
        # 0b01: the non-secure world executes (through the filter), its
        # store aborts
        'ns 01': [0, ret], 'ns store 01': dabt, 's 01': [0, ret],
        # 0b10: secure denied as well
        's 10': pabt, 'ns 10': pabt, 's store 10': dabt,
        # 0b11: both worlds again
        's 11 again': [0, ret], 'ns 11 again': [0, ret],
        'ns store 11': [0, 0],
    }, out['slots']
    # the refused stores never reached the RAM
    assert out['stores'] == {'ns store 00': 0, 'ns store 01': 0,
                             's store 10': 0,
                             'ns store 11': 0x5100 + 13}, out['stores']
    blocked, forwarded = out['counters']
    # the filter region refused the six aborted accesses and forwarded
    # the three instruction fetches of the 0b01 non-secure call; the
    # fast path is not counted
    assert (blocked, forwarded) == (6, 3), out['counters']
    assert out['closed'] == [0xe12f_ff1e, ERR], out['closed']
    assert out['after_reset'] == [0xe12f_ff1e] * 2, out['after_reset']


test_ram_port_guest.machine = True


# Reset-time loaders and the RAM ports (U395)

LOADER_CHILD = r"""
import json, sys
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.peripheral import Attrs
import stm32mp157_synth

elf = sys.argv[1]
S, NS = Attrs(secure=True), Attrs(secure=False)
ETZPC = dk2.ETZPC_BASE
BKPSRAM, SRAM1 = 0x5400_0000, 0x3000_0000
ELF_WORD, DATA_BKP, DATA_SRAM = 0x10ad_e1f0, 0x0da7_a0b0, 0x0da7_a051
args = ['-device', f'loader,file={elf}',
        '-device', f'loader,data={DATA_BKP:#x},data-len=4,'
                   f'addr={BKPSRAM + 0x20:#x}',
        '-device', f'loader,data={DATA_SRAM:#x},data-len=4,'
                   f'addr={SRAM1 + 0x20:#x}']
b = IRBuilder(dk2.machine_ir(stm32mp157_synth.svd(), strict_gates=False),
              warn=None)
m = Machine._local('arm', b, b.local_options(), args)
mem = m.memory
WORDS = (BKPSRAM + 0x10, BKPSRAM + 0x20, SRAM1 + 0x10, SRAM1 + 0x20)


def rd(a, attrs=S):
    try:
        return int.from_bytes(mem.read(a, 4, attrs=attrs), 'little')
    except m._ext.MemoryAccessError as e:
        return ['err', e.result]


def state():
    # the four words (secure reads), then non-secure reads of BKPSRAM and
    # SRAM1, then DECPROT0 and DECPROT5
    return [[rd(a) for a in WORDS], rd(BKPSRAM + 0x10, NS),
            rd(SRAM1 + 0x10, NS), rd(ETZPC + 0x10), rd(ETZPC + 0x24)]


def clear():
    for a in WORDS:
        mem.write(a, bytes(4), attrs=S)


out = {'cold': state()}
# a warm reset: BKPSRAM 0b00 (reset value), SRAM1 made secure (0b00)
# before it; the words cleared first
mem.write(ETZPC + 0x24, (0xffff_fffc).to_bytes(4, 'little'), attrs=S)
clear()
out['cleared'] = state()
m.reset()
out['warm_closed'] = state()
# a warm reset with BKPSRAM opened (0b11) before it
mem.write(ETZPC + 0x10, (3 << 2).to_bytes(4, 'little'), attrs=S)
clear()
m.reset()
out['warm_open'] = state()
m.close()
print(json.dumps(out))
"""


def _arm_elf(segments):
    """A minimal little-endian ELF32 ARM executable of PT_LOAD segments
    [(address, bytes)], for "-device loader,file=" (load_elf_as)."""
    import struct  # pylint: disable=import-outside-toplevel
    ehsize, phsize = 52, 32
    off = ehsize + phsize * len(segments)
    phdrs, data = b'', b''
    for addr, blob in segments:
        phdrs += struct.pack('<8I', 1, off + len(data), addr, addr,
                             len(blob), len(blob), 6, 4)
        data += blob
    ident = b'\x7fELF' + bytes([1, 1, 1]) + bytes(9)
    head = ident + struct.pack('<2H5I6H', 2, 40, 1, segments[0][0], ehsize,
                               0, 0x0500_0000, ehsize, phsize,
                               len(segments), 40, 0, 0)
    return head + phdrs + data


def test_reset_loaders():
    """
    U395: the reset window of the RAM ports.  "-device loader,file="
    (ROM blobs, rom_reset() in the hold phase after the ports cleared
    their levels) reaches BKPSRAM at DECPROT 0b00 and a secured SRAM1 at
    every reset; "-device loader,data=" (registered before the sysbus
    tree) sees the ports' levels of before the reset.
    """
    import tempfile  # pylint: disable=import-outside-toplevel
    word = (0x10ad_e1f0).to_bytes(4, 'little')
    with tempfile.TemporaryDirectory(prefix='pyqemu-u395-') as tmp:
        elf = os.path.join(tmp, 'blobs.elf')
        with open(elf, 'wb') as f:
            f.write(_arm_elf([(0x5400_0010, word), (0x3000_0010, word)]))
        out = run_child(LOADER_CHILD, elf)
    elf_w, bkp, sram = 0x10ad_e1f0, 0x0da7_a0b0, 0x0da7_a051
    # first reset: every loader write lands (levels all low before it);
    # after it BKPSRAM is closed to the non-secure world, SRAM1 open
    assert out['cold'] == [[elf_w, bkp, elf_w, sram], ERR, elf_w, 0,
                           0xffff_ffff], out['cold']
    assert out['cleared'] == [[0] * 4, ERR, ERR, 0, 0xffff_fffc], \
        out['cleared']
    # warm reset after BKPSRAM 0b00 and SRAM1 0b00: the ELF blobs land in
    # both (the hold-phase window), the data= writes see the closed ports
    # of before the reset and are refused; then the reset values again
    assert out['warm_closed'] == [[elf_w, 0, elf_w, 0], ERR, elf_w, 0,
                                  0xffff_ffff], out['warm_closed']
    # warm reset after BKPSRAM 0b11: its data= write lands as well
    assert out['warm_open'] == [[elf_w, bkp, elf_w, sram], ERR, elf_w, 0,
                                0xffff_ffff], out['warm_open']


test_reset_loaders.machine = True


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
