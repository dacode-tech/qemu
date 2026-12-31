#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP157C-DK2 direct-boot variant (D69, D78 option 5;
# qemu:U417): pyqemu.machines.stm32mp157c_dk2.prepare_machine(direct=)
# over the generic D69 lowering of pyqemu.construct, which this variant
# does not change.
#
# - pure Python: the variant's IR (the DDR window in the system memory at
#   DDR_BASE and the largest system RAM, so the lowering's boot RAM; no
#   TZC-400, no ddr-bus view; CPUs without view links; SYSRAM in the
#   system memory without its TZMA1 port; the ETZPC's decprot0-reset
#   property opening the reset-secure DECPROT indices, every gate and
#   RAM port still driven by the ETZPC; the RCC construction hook (D43);
#   the ROM still in the secure view only), the direct boot
#   plan (kernel at DDR_BASE + 0x10000, PSCI conduit smc by default for
#   a non-secure boot and /psci in the patched DTB), the inputs it
#   refuses, and the normal machine untouched;
# - built machine (child process): kernel, initrd and patched DTB in the
#   DDR, reachable through the system memory; CPU0's reset registers and
#   non-secure Hyp entry (the D69 1A drop, the CPUs keep EL3); RCC_BDCR
#   preconfigured by the hook (LSE, RTC clock on: rtc_ck at 32768 Hz
#   over the ST SVD); DECPROT0 reading the open value; a secure write
#   that closes BKPSRAM's index, which a system reset re-opens (the
#   ETZPC re-applies its reset profile and re-drives the lines); a guest
#   kernel that reads its DTB, BKPSRAM, DDRCTRL (both reset-secure),
#   SYSRAM, RCC_BDCR and the ETZPC DECPROT0 from non-secure Hyp, writes
#   BKPSRAM, wakes CPU1 by PSCI CPU_ON over SMC and powers off by PSCI
#   SYSTEM_OFF; the ROM unreachable but from the secure view; then a
#   system reset that restores the images and registers (D69 2B), keeps
#   RCC_BDCR (VSW domain), and a VSW domain reset (VSWRST) that restores
#   its SVD reset value;
# - the variant after earlier extra overrides (CAN wiring over the ST
#   SVD, an ETZPC output, an unrelated register), which its ETZPC
#   replacement keeps when they are passed as before=;
# - build(m, direct=<mapping of DirectBoot fields>): locally (the RCC
#   hook called once) and through Machine.spawn build_args (the JSON
#   form), both with the SVD of the default user cache.
#
# Each runs over the synthetic SVD (stm32mp157_synth.py) and again over
# the pinned ST SVD when it is available (PYQEMU_STM32MP157_SVD or the
# user input cache; never vendored, D22).  Run:
#
#   tests/pyqemu/test_stm32mp157c_direct.py
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_stm32mp157c_direct.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenarios are skipped.

import argparse
import dataclasses
import json
import os
import struct
import subprocess
import sys
import tempfile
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
from pyqemu import dts  # noqa: E402
from pyqemu.catalogue import InputCache  # noqa: E402
from pyqemu.construct import prepare  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    DirectBoot, IRQOutput, Override, Provenance, ProvenanceError,
    SchemaError,
)
from pyqemu.overrides import can_overrides  # noqa: E402
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
from pyqemu.machines import stm32mp15_etzpc as etzpc  # noqa: E402
import stm32mp157_synth as synth  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
_SVD = []
# removed when the interpreter exits (the finalizer of the object)
_TMPDIR = tempfile.TemporaryDirectory(prefix='pyqemu-dk2-direct-')
TMP = _TMPDIR.name

DDR = dk2.DDR_BASE
KERNEL = DDR + 0x1_0000          # the AArch32 Linux offset (D69)
MARK = DDR + 0x100               # the kernel's results, in the DDR
CPU1_ENTRY = KERNEL + 0x100
CPU1_MAGIC = 0xC0DE_0001
BKPSRAM = 0x5400_0000            # DECPROT 1, secure at reset
DDRCTRL_STAT = 0x5A00_3004       # DECPROT 10, secure at reset; reads 1
SYSRAM = 0x2FFC_0000             # TZMA1, all secure at reset
RCC_BDCR = 0x5000_0140
ETZPC = dk2.ETZPC_BASE
DECPROT0 = ETZPC + 0x10
NS_STORE = 0x600D_0001
#: DECPROT0 of the variant: the assigned indices 0..12 0b11, the
#: reserved 6 (D90) and 13..15 0b00
DECPROT0_OPEN = 0x03FF_CFFF


def svd():
    """The imported ST SVD, or None when it is not available locally."""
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


def raises(exc, fn, *args, contains=None, **kw):
    try:
        fn(*args, **kw)
    except exc as e:
        if contains is not None:
            assert contains in str(e), (contains, str(e))
        return e
    raise AssertionError(f'{fn.__name__} did not raise {exc.__name__}')


def _movw(rd, imm):
    return 0xe300_0000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _movt(rd, imm):
    return 0xe340_0000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _mov32(rd, value):
    return [_movw(rd, value & 0xffff), _movt(rd, value >> 16)]


def _load_store(addr, slot):
    """r6 = addr; r4 = [r6]; [r5 + 4 * slot] = r4."""
    return _mov32(6, addr) + [0xe596_4000, 0xe585_4000 | 4 * slot]


def kernel_words():
    """
    The A32 test kernel, entered with r2 = the DTB (D69 registers).  CPU0
    stores at MARK: [0] the DTB's first word, [1] BKPSRAM, [2] DDRCTRL
    STAT, [3] SYSRAM, [4] RCC_BDCR, [7] the ETZPC DECPROT0 (all
    non-secure reads), writes NS_STORE to BKPSRAM, [5] the PSCI CPU_ON
    result (CPU1 at CPU1_ENTRY, MPIDR 1), waits for CPU1's [6] and
    powers off (PSCI SYSTEM_OFF).
    CPU1 stores CPU1_MAGIC at [6] and spins.
    """
    cpu0 = _mov32(5, MARK) + [0xe592_4000, 0xe585_4000]  # ldr r4, [r2]
    cpu0 += _load_store(BKPSRAM, 1)
    cpu0 += _load_store(DDRCTRL_STAT, 2)
    cpu0 += _load_store(SYSRAM, 3)
    cpu0 += _load_store(RCC_BDCR, 4)
    cpu0 += _load_store(DECPROT0, 7)
    cpu0 += _mov32(6, BKPSRAM) + _mov32(4, NS_STORE) + [0xe586_4000]
    cpu0 += (_mov32(0, 0x8400_0003) + [0xe3a0_1001] +   # CPU_ON; r1 = 1
             _mov32(2, CPU1_ENTRY) + [0xe3a0_3000,      # r3 = 0
                                      0xe160_0070,      # smc #0
                                      0xe585_0014])     # str r0, [r5, #20]
    cpu0 += [0xe595_4018,                               # ldr r4, [r5, #24]
             0xe354_0000,                               # cmp r4, #0
             0x0aff_fffc]                               # beq ldr
    cpu0 += _mov32(0, 0x8400_0008) + [0xe160_0070,      # SYSTEM_OFF
                                      0xeaff_fffe]
    assert len(cpu0) <= 0x40, len(cpu0)
    cpu0 += [0xeaff_fffe] * (0x40 - len(cpu0))
    cpu1 = _mov32(5, MARK) + _mov32(4, CPU1_MAGIC) + [0xe585_4018,
                                                      0xeaff_fffe]
    return cpu0 + cpu1


def board_dtb():
    """A small board DTB with a stale memory node and a /psci node."""

    def u32(*v):
        return b''.join(x.to_bytes(4, 'big') for x in v)
    node = dts.FdtNode
    root = node('', '/', {
        '#address-cells': u32(1), '#size-cells': u32(1),
        'model': b'STM32MP157C-DK2 direct-boot test\x00',
        'compatible': b'st,stm32mp157c-dk2\x00st,stm32mp157\x00'}, (
            node('chosen', '/chosen', {'bootargs': b'old\x00'}, ()),
            node('memory@c0000000', '/memory@c0000000', {
                'device_type': b'memory\x00',
                'reg': u32(DDR, 0x1000)}, ()),
            node('psci', '/psci', {'method': b'bogus\x00'}, ())))
    return dts.write_fdt(dts.FdtTree(root))


def inputs(tmp):
    """(kernel, initrd, dtb) paths of the test images under tmp."""
    paths = [os.path.join(tmp, n) for n in
             ('direct-kernel.bin', 'direct-initrd.bin', 'direct.dtb')]
    with open(paths[0], 'wb') as fh:
        fh.write(struct.pack(f'<{len(kernel_words())}I', *kernel_words()))
    with open(paths[1], 'wb') as fh:
        fh.write(b'INITRD' * 1000)
    with open(paths[2], 'wb') as fh:
        fh.write(board_dtb())
    return tuple(paths)


def direct(tmp, **kw):
    k, i, d = inputs(tmp)
    return DirectBoot(k, i, d, kw.pop('cmdline', 'console=ttySTM0'), **kw)


# The variant's IR and plan (pure Python)

def check_plan(source, **kw):
    """The direct-boot variant over the SVD ``source``."""
    if source is None:
        return
    normal = dk2.prepare_machine(source, **kw)
    plan = dk2.prepare_machine(source, direct=direct(TMP), **kw)
    m, nm = plan.machine, normal.machine
    devs = {d.id: d for d in m.devices}
    mem = {n.id: n for n in m.memory}
    # the normal machine: TZC, CPU view links, no boot
    assert 'tzc' in {d.id for d in nm.devices} and nm.boot is None
    assert normal.direct_boot is None
    ncpu = next(d for d in nm.devices if d.id == 'cpu0')
    assert set(ncpu.links) == {'memory', 'secure-memory'}, ncpu.links
    # the variant: no TZC, the DDR window in the system memory
    assert 'tzc' not in devs, sorted(devs)
    assert not any(x.id == 'tzc_tzcint' for x in m.irq_links)
    views = {v.id for v in m.views}
    assert 'ddr-bus' not in views and 'sysram-bus' not in views, views
    assert (mem['ddr-window'].container, mem['ddr-window'].base) == \
        (None, DDR), mem['ddr-window']
    assert (mem['ddr'].container, mem['ddr'].base) == ('ddr-window', 0)
    assert (mem['sysram'].container, mem['sysram'].base) == (None, SYSRAM)
    # the ROM stays secure-only, in the secure view
    assert mem['rom'].container == 'secure', mem['rom']
    for i in range(dk2.NUM_CPUS):
        assert not devs[f'cpu{i}'].links, devs[f'cpu{i}'].links
        assert devs[f'cpu{i}'].props['has_el3'] is True
    # SYSRAM's TZMA1 port is gone; the ETZPC opens the reset-secure
    # indices at reset and still drives every gate and port: the
    # variant has the normal machine's DECPROT lines
    etz = devs['etzpc']
    assert 'tzma1-downstream' not in etz.links, etz.links
    assert [x.region for x in etz.mmio] == [0], etz.mmio
    assert dk2.DIRECT_ETZPC_DECPROT0 == DECPROT0_OPEN
    assert dict(etz.props) == {'decprot0-reset': DECPROT0_OPEN}, etz.props
    nprops = next(d for d in nm.devices if d.id == 'etzpc').props
    assert 'decprot0-reset' not in nprops, nprops
    # D90: GPIOZ (no DECPROT index) opens its pins in its own SECCFGR
    # (over the ST SVD; the synthetic GPIOZ is an SVD stub)
    if 'gpioz' in devs and devs['gpioz'].qom_type == dk2.GPIO_TYPE:
        assert devs['gpioz'].props['seccfgr-reset'] == \
            dk2.DIRECT_GPIOZ_SECCFGR == 0, devs['gpioz'].props
        nz = next(d for d in nm.devices if d.id == 'gpioz').props
        assert nz['seccfgr-reset'] == 0xFF, nz
    links = {x.id for x in m.irq_links}
    assert links == {x.id for x in nm.irq_links} - {'tzc_tzcint'}
    opened = 0
    for _n, name in etzpc.RESET_SECURE:
        gate = dk2._gate_id(name)  # pylint: disable=protected-access
        if f'etzpc_{gate}_ns_w' in links:
            opened += 1
            for sfx in ('s', 'ns_r'):
                assert f'etzpc_{gate}_{sfx}' in links, gate
    assert opened, 'no reset-secure firewall in the machine'
    assert {x.name for x in etz.irq_out} == \
        {x.name for x in next(d for d in nm.devices
                              if d.id == 'etzpc').irq_out}
    # the RCC construction hook (D43), on the variant only
    hooks = [h for h in devs['rcc'].hooks if h.id == dk2.DIRECT_RCC_HOOK]
    assert len(hooks) == 1 and hooks[0].phase == 'construct' and \
        hooks[0].mode == 'construct', devs['rcc'].hooks
    assert dict(hooks[0].config) == {'bdcr': dk2.DIRECT_RCC_BDCR}
    assert [b.hook.id for b in plan.hooks
            if b.hook.phase == 'construct'] == [dk2.DIRECT_RCC_HOOK]
    assert not next(d for d in nm.devices if d.id == 'rcc').hooks
    # each change is in the merge report with its D78 reason
    for target in ('tzc', 'irq_links.tzc_tzcint', 'memory.ddr-window',
                   'views.ddr-bus', 'cpu0', 'cpu1', 'memory.sysram',
                   'etzpc', 'rcc', 'boot'):
        entries = [e for e in plan.report.entries if e.target == target]
        assert entries and 'D78' in entries[-1].reason, \
            (target, [e.target for e in plan.report.entries][-30:])
    # the generic D69 plan: the DDR is the boot RAM
    p = plan.direct_boot
    size = kw.get('ddr_size', dk2.DDR_SIZE)
    assert (p.ram, p.ram_base, p.ram_size) == ('ddr', DDR, size), p
    assert p.kernel_address == p.entry == KERNEL, p
    assert dict(p.registers) == {0: 0, 1: 0xffff_ffff, 2: p.dtb_address}
    assert dict(p.cpu_props['cpu0']) == {'psci-conduit': 1}, p
    assert dict(p.cpu_props['cpu1']) == {'psci-conduit': 1,
                                         'start-powered-off': True}, p
    assert m.boot.entry_cpu == dk2.DIRECT_ENTRY_CPU == 'cpu0'
    assert m.boot.direct.psci_conduit == dk2.DIRECT_PSCI_CONDUIT == 'smc'
    tree = dts.read_fdt(p.dtb)
    assert tree.node(f'/memory@{DDR:x}').prop_u32s('reg') == (DDR, size)
    assert tree.node('/psci').prop_string('method') == 'smc'
    assert tree.node('/chosen').prop_string('bootargs') == \
        'console=ttySTM0'
    assert not [d for d in plan.diagnostics
                if d.code == 'DIRECT-SMP-NO-PSCI'], plan.diagnostics
    return plan


def test_direct_plan_synthetic():
    """The direct-boot variant IR and plan over the synthetic SVD."""
    check_plan(synth.svd(), strict_gates=False)
    check_plan(synth.svd(), strict_gates=False, ddr_size=256 << 20)


def test_direct_plan():
    """The direct-boot variant IR and plan over the pinned ST SVD."""
    check_plan(svd())


test_direct_plan.svd = True


def test_direct_options():
    """The direct= forms, the conduit rule, refusals (pure Python)."""
    s = synth.svd()
    kw = {'strict_gates': False}
    d = direct(TMP)
    # a mapping of DirectBoot fields (the JSON form of a spawn)
    as_map = dk2.prepare_machine(s, direct=dataclasses.asdict(d), **kw)
    assert as_map.direct_boot == dk2.prepare_machine(
        s, direct=d, **kw).direct_boot
    raises(SchemaError, dk2.prepare_machine, s, direct={'kernal': 'x'},
           **kw)
    raises(TypeError, dk2.prepare_machine, s, direct=['x'], **kw)
    # an explicit conduit is kept; a secure boot (EL3) is left as given
    p = dk2.prepare_machine(s, direct=dataclasses.replace(
        d, psci_conduit='disabled'), **kw)
    assert p.machine.boot.direct.psci_conduit == 'disabled'
    # a secure boot (EL3) must name a conduit: CPU1 would otherwise run
    # from its reset vector, with no ROM mapped in this variant
    raises(SchemaError, dk2.prepare_machine, s, direct=dataclasses.replace(
        d, secure_boot=True), contains='psci_conduit="disabled"', **kw)
    p = dk2.prepare_machine(s, direct=dataclasses.replace(
        d, secure_boot=True, psci_conduit='disabled'), **kw)
    assert p.machine.boot.direct.psci_conduit == 'disabled'
    assert dict(p.direct_boot.cpu_props['cpu1']) == {
        'psci-conduit': 0, 'start-powered-off': True}, p.direct_boot
    # TypeError for a value that is no DirectBoot nor mapping
    raises(TypeError, dk2.direct_boot_overrides, None, 'kernel')
    # the lowering's own checks still apply (here: a missing kernel)
    raises(SchemaError, dk2.prepare_machine, s, direct=dataclasses.replace(
        d, kernel='/nonexistent'), contains='not a file', **kw)


def test_direct_rcc_hook():
    """The RCC construction hook and the Rcc preset key (pure Python)."""
    # pylint: disable=import-outside-toplevel,protected-access
    from pyqemu.machines.stm32mp1 import Rcc
    plan = dk2.prepare_machine(synth.svd(), strict_gates=False,
                               direct=direct(TMP))
    rcc = next(d for d in plan.machine.devices if d.id == 'rcc')
    hook = next(h for h in rcc.hooks if h.id == dk2.DIRECT_RCC_HOOK)
    off = next(r for r in rcc.registers.registers
               if r.name == 'RCC_BDCR').offset

    class Ctx:
        node, config = rcc, dict(hook.config)
    ret = dk2._direct_rcc_construct(Ctx())
    assert ret == {'preset': f'{off:x}:{dk2.DIRECT_RCC_BDCR:x}'}, ret
    init = {**rcc.python.init, **ret}
    r = Rcc(**init)
    # the preset value before and after a system reset, then a VSW
    # domain reset restores the SVD reset value
    bdcr_reset = Rcc(**rcc.python.init).peek(off)
    assert r.peek(off) == dk2.DIRECT_RCC_BDCR | 1 << 2, hex(r.peek(off))
    assert r.rtc_hz == 32768
    r.reset(None)
    assert r.peek(off) == dk2.DIRECT_RCC_BDCR | 1 << 2
    r.backup_reset()
    assert r.peek(off) == bdcr_reset, hex(r.peek(off))
    # a preset outside the VSW domain, twice, or malformed
    raises(ValueError, Rcc, **{**init, 'preset': '0:1'})
    raises(ValueError, Rcc, **{**init, 'preset': f'{off:x}:1,{off:x}:2'})
    raises(ValueError, Rcc, **{**init, 'preset': f'{off:x}'})
    # bits a firmware cannot write: VSWRST (bit 31), LSERDY (bit 2, read
    # only); the write-once RTCSRC (SVD read-only) is accepted
    raises(ValueError, Rcc, **{**init, 'preset': f'{off:x}:80110021'},
           contains='not writable')
    raises(ValueError, Rcc, **{**init, 'preset': f'{off:x}:110025'},
           contains='not writable')
    assert Rcc(**{**init, 'preset': f'{off:x}:10000'}).peek(off) & \
        0x3_0000 == 0x1_0000
    # the DECPROT0 bound of the profile
    assert dk2._decprot0_open([0, 12]) == 3 | 3 << 24
    raises(ValueError, dk2._decprot0_open, [16])
    # a block without RCC_BDCR
    Ctx.node = dataclasses.replace(rcc, registers=dataclasses.replace(
        rcc.registers, registers=tuple(
            x for x in rcc.registers.registers if x.name != 'RCC_BDCR')))
    raises(SchemaError, dk2._direct_rcc_construct, Ctx(),
           contains='RCC_BDCR')


def _probe_extras(ir):
    """
    Extras before the variant: on the ETZPC and on the first register
    of USART2 (unrelated); returns them and that register's name.
    """
    reg = next(x for x in ir.devices
               if x.id == 'usart2').registers.registers[0].name
    prov = Provenance('override', 'test', 'test_stm32mp157c_direct.py')
    return (Override('etzpc', 'merge', {'irq_out': (
                IRQOutput('probe_s', 'deny-secure[13]'),)},
                'test: an earlier extra on the ETZPC', prov),
            Override(f'usart2.{reg}', 'merge', {'reset': 5},
                     'test: an earlier extra on another device', prov)), reg


def check_extras(source, can=None, **kw):
    """
    The variant after earlier extras (CAN wiring with ``can``, an ETZPC
    output, a register reset): its ETZPC replacement keeps them when
    they are passed as ``before``; prepare_machine passes its CAN ones.
    """
    if source is None:
        return
    ir = dk2.machine_ir(source, **kw)
    d = direct(TMP)
    extras, reg = _probe_extras(ir)
    if can is not None:
        extras = can_overrides(ir, can) + extras
    plan = prepare(ir, extra=extras + dk2.direct_boot_overrides(
        ir, d, before=extras))
    devs = {x.id: x for x in plan.machine.devices}
    etz = devs['etzpc']
    assert 'probe_s' in {x.name for x in etz.irq_out}, etz.irq_out
    assert 'tzma1-downstream' not in etz.links, etz.links
    assert etz.props['decprot0-reset'] == DECPROT0_OPEN, etz.props
    assert any(x.name.startswith('bkpsram_') for x in etz.irq_out)
    r0 = next(r for r in devs['usart2'].registers.registers
              if r.name == reg)
    assert r0.reset == 5, r0
    assert plan.direct_boot.ram == 'ddr', plan.direct_boot
    # an earlier extra left out of before= is undone by the replace
    # (the documented contract of direct_boot_overrides)
    lost = prepare(ir, extra=extras + dk2.direct_boot_overrides(ir, d))
    assert 'probe_s' not in {x.name for x in next(
        x for x in lost.machine.devices if x.id == 'etzpc').irq_out}
    if can is None:
        return
    for c in ('fdcan1', 'fdcan2'):
        assert devs[c].links['canbus'].can_bus == 'can0', devs[c].links
    # prepare_machine: the CAN extras, then the variant (before=)
    plan = dk2.prepare_machine(source, can=can, direct=d, **kw)
    devs = {x.id: x for x in plan.machine.devices}
    assert devs['fdcan1'].links['canbus'].can_bus == 'can0'
    assert 'tzc' not in devs and plan.direct_boot.ram == 'ddr'


def test_direct_extras_synthetic():
    """Earlier extras survive the variant (synthetic SVD, no FDCAN)."""
    check_extras(synth.svd(), strict_gates=False)


def test_direct_extras():
    """Earlier extras and the CAN wiring survive the variant (ST SVD)."""
    check_extras(svd(), can={'fdcan1': {'bus': 'can0'},
                             'fdcan2': {'bus': 'can0'}})


test_direct_extras.svd = True


# The variant, built

CHILD = r"""
import json, sys
from pyqemu.board import Machine
from pyqemu.construct import construct_from_ir
from pyqemu.ir import DirectBoot
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.peripheral import Attrs
import test_stm32mp157c_direct as t

source, tmp = sys.argv[1], sys.argv[2]
if source == 'synthetic':
    import stm32mp157_synth
    svd, strict = stm32mp157_synth.svd(), False
else:
    svd, strict = dk2.load_svd(local=source or None), True
plan = dk2.prepare_machine(svd, strict_gates=strict, direct=t.direct(tmp))
p = plan.direct_boot
d = plan.machine.boot.direct
keep = {}


def build(m):
    # the plan alone: its RCC step is a construction hook (D43)
    keep['c'] = construct_from_ir(m, plan, warn=None)


S, NS = Attrs(secure=True), Attrs(secure=False)


def rd(v, a, attrs=None):
    try:
        return int.from_bytes(v.read(a, 4, attrs=attrs), 'little')
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__


def wr(v, a, x, attrs=None):
    v.write(a, x.to_bytes(4, 'little'), attrs=attrs)


def file_at(m, addr, path):
    with open(path, 'rb') as fh:
        data = fh.read()
    return m.memory.read(addr, len(data)) == data


def images(m):
    return [file_at(m, p.kernel_address, d.kernel),
            file_at(m, p.initrd_address, d.initrd),
            m.memory.read(p.dtb_address, len(p.dtb)) == p.dtb]


out = {}
with Machine.local('arm', build, cpus=plan.cpus) as m:
    c = keep['c']
    cpu0, cpu1 = c.devices['cpu0'], c.devices['cpu1']

    def regs():
        return [cpu0.register(0), cpu0.register(1), cpu0.register(2),
                cpu0.pc]

    def state():
        return {'images': images(m), 'regs': regs(),
                'mode': [cpu0.register(25) & 0x1f,
                         cpu1.register(25) & 0x1f],
                'bdcr': rd(m.memory, t.RCC_BDCR, S)}

    out['expect'] = [0, 0xffffffff, p.dtb_address, p.entry]
    out['entry_el'] = c.entry_el
    out['ready'] = state()
    rtc = c.devices.get('rtc')
    if rtc is not None:
        out['rtc_hz'] = rtc.clock_in('rtc_ck').hz
    # the ROM: in the secure view only; no CPU path reaches it
    out['rom'] = [isinstance(rd(c.views['secure'], 0, S), int),
                  rd(c.views['nonsecure'], 0, NS), rd(m.memory, 0, NS),
                  rd(m.memory, 0, S)]
    out['hook'] = [k for k in c.hook_results]
    # the ETZPC registers describe the open profile (TZMA1 at reset)
    out['etzpc'] = [rd(m.memory, t.DECPROT0, S),
                    rd(m.memory, t.DECPROT0, NS),
                    rd(m.memory, t.ETZPC + 0x4, S)]
    # the pinned DTB's hash@54002000 (HASH1, index 8), when modelled
    if 'hash1' in c.devices:
        out['hash1'] = isinstance(rd(m.memory, 0x5400_2000, NS), int)
    # the reset-secure targets pass non-secure accesses
    wr(m.memory, t.BKPSRAM, 0xB4B5_0001, S)
    wr(m.memory, t.SYSRAM, 0x5A5A_0001, S)
    out['ns'] = [rd(m.memory, t.BKPSRAM, NS), rd(m.memory, t.SYSRAM, NS),
                 rd(m.memory, t.DDRCTRL_STAT, NS)]
    # a secure world closes BKPSRAM (index 1, 0b00); the non-secure
    # write of the ETZPC is refused; a system reset re-opens it
    wr(m.memory, t.DECPROT0, t.DECPROT0_OPEN & ~(3 << 2), S)
    out['closed'] = [rd(m.memory, t.DECPROT0, NS),
                     rd(m.memory, t.BKPSRAM, NS),
                     rd(m.memory, t.BKPSRAM, S)]
    try:
        wr(m.memory, t.DECPROT0, t.DECPROT0_OPEN, NS)
        out['closed'].append('ok')
    except Exception as e:  # pylint: disable=broad-except
        out['closed'].append(type(e).__name__)


    def clobber_and_reset():
        # images overwritten (as by the guest), CPU0 moved; a system
        # reset restores them (D69 2B)
        wr(m.memory, p.kernel_address, 0xFFFF_FFFF)
        wr(m.memory, p.initrd_address, 0)
        wr(m.memory, p.dtb_address, 0)
        cpu0.pc = 0x1234
        res = {'clobbered': images(m)}
        m.reset()
        res['reset'] = state()
        return res

    # a reset before the run: the run is that of the restored images
    out['before_run'] = clobber_and_reset()
    # the ETZPC reset restored the open profile and re-drove the lines
    out['ns_after_reset'] = [rd(m.memory, t.BKPSRAM, NS),
                             rd(m.memory, t.SYSRAM, NS),
                             rd(m.memory, t.DECPROT0, NS)]
    out['run'] = m.run()
    out['mark'] = [rd(m.memory, t.MARK + 4 * i) for i in range(8)]
    out['bkpsram'] = rd(m.memory, t.BKPSRAM, S)
    out['after_run'] = clobber_and_reset()
    # a VSW domain reset (VSWRST set, then cleared) restores the SVD
    # reset value of RCC_BDCR: the preset is a value, not a reset value
    wr(m.memory, t.RCC_BDCR, 1 << 31, S)
    wr(m.memory, t.RCC_BDCR, 0, S)
    out['vswrst'] = rd(m.memory, t.RCC_BDCR, S)
    rcc = next(x for x in plan.machine.devices if x.id == 'rcc')
    out['bdcr_reset'] = next(r.reset for r in rcc.registers.registers
                             if r.name == 'RCC_BDCR')
print(json.dumps(out))
"""


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def run_build(source):
    """The built-variant checks; ``source`` is 'synthetic' or a path."""
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    with tempfile.TemporaryDirectory(prefix='pyqemu-dk2-direct-') as tmp:
        proc = subprocess.run([sys.executable, '-c', CHILD, source, tmp],
                              env=env, cwd=PKGDIR, check=False, text=True,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    assert 'Traceback' not in proc.stderr, proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    bdcr = dk2.DIRECT_RCC_BDCR | 1 << 2           # LSERDY follows LSEON
    ready = out['ready']
    # D69 on the DK2: the images in the DDR, reachable in the system
    # memory; CPU0's registers; both CPUs dropped to non-secure Hyp
    assert ready['images'] == [True] * 3, out
    assert ready['regs'] == out['expect'], out
    assert out['entry_el'] == 2 and ready['mode'] == [0x1a, 0x1a], out
    assert ready['bdcr'] == bdcr, out
    if 'rtc_hz' in out:
        assert out['rtc_hz'] == 32768, out
    assert out['rom'] == [True, 'MemoryAccessError', 'MemoryAccessError',
                          'MemoryAccessError'], out
    assert out['hook'] == [dk2.DIRECT_RCC_HOOK], out
    assert out['etzpc'] == [DECPROT0_OPEN, DECPROT0_OPEN, 0x3FF], out
    assert out.get('hash1', True) is True, out
    assert out['ns'] == [0xB4B5_0001, 0x5A5A_0001, 1], out
    # closed by a secure write: DECPROT0 reads it, the non-secure access
    # is refused, the secure one passes, a non-secure ETZPC write fails
    assert out['closed'] == [DECPROT0_OPEN & ~(3 << 2), 'MemoryAccessError',
                             0xB4B5_0001, 'MemoryAccessError'], out
    # a system reset, before and after the run: images, registers and
    # the non-secure Hyp entry back, RCC_BDCR kept (VSW domain); BKPSRAM
    # and SYSRAM keep their contents and stay open
    for when in ('before_run', 'after_run'):
        r = out[when]
        assert r['clobbered'] == [False] * 3, (when, r)
        assert r['reset'] == ready, (when, r)
    assert out['ns_after_reset'] == [0xB4B5_0001, 0x5A5A_0001,
                                     DECPROT0_OPEN], out
    # the guest, entered after that reset: its DTB, BKPSRAM, DDRCTRL
    # STAT, SYSRAM and RCC_BDCR read non-secure; PSCI CPU_ON returns
    # SUCCESS (0) and CPU1 runs at its entry; SYSTEM_OFF stops the
    # machine with status 0
    assert out['run'] == 0, out
    assert out['mark'] == [0xEDFE_0DD0, 0xB4B5_0001, 1, 0x5A5A_0001,
                           bdcr, 0, CPU1_MAGIC, DECPROT0_OPEN], out
    assert out['bkpsram'] == NS_STORE, out
    assert out['vswrst'] == out['bdcr_reset'], out


def test_direct_machine_synthetic():
    """The direct-boot variant over the synthetic SVD, run in a child."""
    run_build('synthetic')


test_direct_machine_synthetic.machine = True


def test_direct_machine():
    """The direct-boot variant over the pinned ST SVD, run in a child."""
    run_build(os.environ.get(SVD_ENV, ''))


test_direct_machine.machine = True
test_direct_machine.svd = True


# build(direct=): the JSON mapping form, locally and through spawn.
# build() loads the SVD from the default user cache (load_svd()), not
# from PYQEMU_STM32MP157_SVD, so these need it there.

BUILD_CHILD = r"""
import dataclasses, json, sys
from pyqemu.board import Machine
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.peripheral import Attrs
import test_stm32mp157c_direct as t

d = t.direct(sys.argv[1])
p = dk2.prepare_machine(direct=d).direct_boot   # the plan build() makes
calls = []
hook = dk2._direct_rcc_construct


def counting(ctx):
    calls.append(ctx.node.id)
    return hook(ctx)


# the hook is imported by its path at build time
dk2._direct_rcc_construct = counting
S = Attrs(secure=True)


def rd(a):
    return int.from_bytes(m.memory.read(a, 4, attrs=S), 'little')


def file_at(addr, path):
    with open(path, 'rb') as fh:
        data = fh.read()
    return m.memory.read(addr, len(data)) == data


with Machine.local('arm', lambda m: dk2.build(
        m, direct=dataclasses.asdict(d)), cpus=2) as m:
    out = {'calls': calls, 'bdcr': rd(t.RCC_BDCR),
           'images': [file_at(p.kernel_address, d.kernel),
                      file_at(p.initrd_address, d.initrd),
                      m.memory.read(p.dtb_address, len(p.dtb)) == p.dtb],
           'run': m.run(),
           'mark': [rd(t.MARK + 4 * i) for i in range(8)]}
print(json.dumps(out))
"""


def _skip_default_svd():
    try:
        dk2.load_svd()
    except ProvenanceError as e:
        return f'build() needs the ST SVD in the default user cache ({e})'
    return None


def test_direct_build():
    """build(m, direct=<mapping>) lowers the variant, RCC hook included."""
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    with tempfile.TemporaryDirectory(prefix='pyqemu-dk2-direct-') as tmp:
        proc = subprocess.run([sys.executable, '-c', BUILD_CHILD, tmp],
                              env=env, cwd=PKGDIR, check=False, text=True,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    # the RCC construction hook ran once, on the rcc node
    assert out['calls'] == ['rcc'], out
    assert out['bdcr'] == dk2.DIRECT_RCC_BDCR | 1 << 2, out
    assert out['images'] == [True] * 3, out
    assert out['run'] == 0, out
    # the guest as in run_build (BKPSRAM and SYSRAM left at 0 here)
    assert out['mark'] == [0xEDFE_0DD0, 0, 1, 0,
                           dk2.DIRECT_RCC_BDCR | 1 << 2, 0, CPU1_MAGIC,
                           DECPROT0_OPEN], out


test_direct_build.machine = True
test_direct_build.skip = _skip_default_svd


SPIN_MAGIC = 0x5917_0001


def spin_kernel_words():
    """[0] the DTB's first word, [4] RCC_BDCR, [6] SPIN_MAGIC; spin."""
    return (_mov32(5, MARK) + [0xe592_4000, 0xe585_4000] +
            _load_store(RCC_BDCR, 4) + _mov32(4, SPIN_MAGIC) +
            [0xe585_4018, 0xeaff_fffe])


def test_direct_spawn():
    """Machine.spawn of build with build_args={'direct': {...}}."""
    # pylint: disable=import-outside-toplevel
    import re
    import time
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    with tempfile.TemporaryDirectory(prefix='pyqemu-dk2-direct-') as tmp:
        _k, initrd, dtb = inputs(tmp)
        kernel = os.path.join(tmp, 'spin-kernel.bin')
        words = spin_kernel_words()
        with open(kernel, 'wb') as fh:
            fh.write(struct.pack(f'<{len(words)}I', *words))
        args = dataclasses.asdict(DirectBoot(kernel, initrd, dtb))
        with board.Machine.spawn(
                target, 'pyqemu.machines.stm32mp157c_dk2:build', cpus=2,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'direct': args}) as p:
            deadline = time.monotonic() + 60
            while True:
                out = p.qmp('human-monitor-command', **{
                    'command-line': f'xp /7wx {MARK:#x}'})
                mark = [int(x, 16)
                        for x in re.findall(r'0x([0-9a-fA-F]{8})\b',
                                            out.split(':', 1)[-1])]
                assert len(mark) == 7, out
                if mark[6] == SPIN_MAGIC:
                    break
                assert time.monotonic() < deadline, out
                time.sleep(0.05)
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    assert mark == [0xEDFE_0DD0, 0, 0, 0, dk2.DIRECT_RCC_BDCR | 1 << 2, 0,
                    SPIN_MAGIC], mark


test_direct_spawn.machine = True
test_direct_spawn.skip = _skip_default_svd


# The GIC side of the direct boot (qemu:U440): hw/arm/boot.c's
# do_arm_linux_init() equivalent.  The DK2's GIC has the security
# extensions (its CPUs have EL3); a non-secure boot makes every
# interrupt group 1 at reset, so the non-secure kernel can enable and
# take its timer interrupt; a secure boot leaves them group 0.

GICD = dk2.GIC_BASE + 0x1000
GICC = dk2.GIC_BASE + 0x2000
GIC_MARK = DDR + 0x200
GIC_DONE = 0x6100_0001
TIMER_PPI = 30                   # the non-secure physical timer
POLL = 0x40_0000


def _b(cond, at, to):
    """A32 B<cond> from word index ``at`` to word index ``to``."""
    return cond << 28 | 0x0A00_0000 | (to - at - 2) & 0xFF_FFFF


def gic_kernel_words():
    """
    The non-secure A32 test kernel (Hyp, IRQs masked): enables group 1
    in GICD/GICC, PPI 30 in GICD_ISENABLER0 and the physical timer, then
    polls ISR.I (bounded).  At GIC_MARK: [0] GICD_ISENABLER0 read back,
    [1] ISR, [2] GICC_IAR, [3] the polls left (0: timed out),
    [4] GIC_DONE; it ends the IRQ (timer off, EOIR) and powers off (PSCI
    SYSTEM_OFF).
    """
    w = _mov32(5, GIC_MARK) + _mov32(6, GICD)
    w += [0xe3a0_4001, 0xe586_4000]                     # GICD_CTLR = 1
    w += _mov32(4, 1 << TIMER_PPI) + [0xe586_4100]      # ISENABLER0
    w += [0xe596_4100, 0xe585_4000]                     # [0] = ISENABLER0
    w += _mov32(6, GICC)
    w += [0xe3a0_40ff, 0xe586_4004,                     # GICC_PMR = 0xff
          0xe3a0_4001, 0xe586_4000]                     # GICC_CTLR = 1
    w += [0xe3a0_4c01, 0xee0e_4f12,                     # CNTP_TVAL = 0x100
          0xe3a0_4001, 0xee0e_4f32]                     # CNTP_CTL = ENABLE
    w += _mov32(7, POLL)
    loop = len(w)
    w += [0xee1c_4f11,                                  # mrc ISR
          0xe314_0080]                                  # tst r4, #0x80
    w += [_b(0x1, len(w), len(w) + 4)]                  # bne got
    w += [0xe257_7001]                                  # subs r7, r7, #1
    w += [_b(0x1, len(w), loop)]                        # bne loop
    w += [0xeaff_ffff]                                  # b got (next)
    w += [0xe585_4004,                                  # got: [1] = ISR
          0xe596_400c, 0xe585_4008,                     # [2] = GICC_IAR
          0xe3a0_8000, 0xee0e_8f32,                     # CNTP_CTL = 0
          0xe586_4010,                                  # GICC_EOIR
          0xe585_700c]                                  # [3] = polls left
    w += _mov32(4, GIC_DONE) + [0xe585_4010]            # [4] = GIC_DONE
    w += _mov32(0, 0x8400_0008) + [0xe160_0070,         # SYSTEM_OFF
                                   0xeaff_fffe]
    return w


def secure_gic_kernel_words():
    """
    The Secure A32 test kernel (SVC): [0] GICD_IGROUPR0, [1]
    GICD_IGROUPR1 (Secure reads), [4] GIC_DONE; spins (no PSCI at EL3).
    """
    return (_mov32(5, GIC_MARK) + _mov32(6, GICD) +
            [0xe596_4080, 0xe585_4000, 0xe596_4084, 0xe585_4004] +
            _mov32(4, GIC_DONE) + [0xe585_4010, 0xeaff_fffe])


def gic_plan(tmp, secure):
    """The variant over the synthetic SVD with the GIC test kernel."""
    words = secure_gic_kernel_words() if secure else gic_kernel_words()
    kernel = os.path.join(tmp, 'gic-kernel.bin')
    with open(kernel, 'wb') as fh:
        fh.write(struct.pack(f'<{len(words)}I', *words))
    d = dataclasses.replace(direct(tmp), kernel=kernel)
    if secure:
        d = dataclasses.replace(d, secure_boot=True, psci_conduit='disabled')
    return dk2.prepare_machine(synth.svd(), strict_gates=False, direct=d)


def gic_build(m, tmp, secure):
    """
    Machine.spawn build of the GIC scenario: the lowering's entry EL and
    linux_boot_devices are written to ``tmp``/gic-build.json.
    """
    # pylint: disable=import-outside-toplevel
    from pyqemu.construct import construct_from_ir
    c = construct_from_ir(m, gic_plan(tmp, secure), warn=None)
    with open(os.path.join(tmp, 'gic-build.json'), 'w',
              encoding='utf-8') as fh:
        json.dump({'entry_el': c.entry_el,
                   'linux_init': getattr(c, 'linux_boot_devices', None)},
                  fh)


GIC_CHILD = r"""
import json, sys
from pyqemu.board import Machine
from pyqemu.construct import construct_from_ir
import test_stm32mp157c_direct as t

plan = t.gic_plan(sys.argv[1], False)
keep = {}


def build(m):
    keep['c'] = construct_from_ir(m, plan, warn=None)


out = {}
with Machine.local('arm', build, cpus=plan.cpus) as m:
    c = keep['c']
    out['entry_el'] = c.entry_el
    out['linux_init'] = getattr(c, 'linux_boot_devices', None)
    out['run'] = m.run()
    out['mark'] = [int.from_bytes(m.memory.read(t.GIC_MARK + 4 * i, 4),
                                  'little') for i in range(5)]
print(json.dumps(out))
"""


def test_direct_gic_timer_irq():
    """
    A non-secure direct-boot kernel gets its GIC timer IRQ delivered
    (U440): with IRQs masked it sees ISR.I and acknowledges PPI 30 at
    GICC_IAR, which needs the PPI to reset as group 1.
    """
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    with tempfile.TemporaryDirectory(prefix='pyqemu-dk2-direct-') as tmp:
        proc = subprocess.run([sys.executable, '-c', GIC_CHILD, tmp],
                              env=env, cwd=PKGDIR, check=False, text=True,
                              stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    assert 'Traceback' not in proc.stderr, proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    assert out['entry_el'] == 2 and out['run'] == 0, out
    enabled, isr, iar, left, done = out['mark']
    # PPI 30 is group 1, so the non-secure enable sticks; the CPU sees
    # the pending IRQ (ISR.I) before the poll runs out and acknowledges
    # it (GICC_IAR), IRQs masked throughout
    assert done == GIC_DONE, out
    assert enabled & 1 << TIMER_PPI, out
    assert isr & 0x80 and left > 0, out
    assert iar & 0x3ff == TIMER_PPI, out
    # the one device told of the non-secure boot: a15mpcore_priv's GIC
    assert out['linux_init'] == 1, out


test_direct_gic_timer_irq.machine = True


def test_direct_gic_secure():
    """
    A secure direct boot leaves the GIC's interrupts group 0 (U440).  The
    Secure kernel has no PSCI SYSTEM_OFF, so a spawned machine runs it
    and QMP polls its completion mark (bounded), then quits.
    """
    # pylint: disable=import-outside-toplevel
    import re
    import time
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    mark = None
    with tempfile.TemporaryDirectory(prefix='pyqemu-dk2-direct-') as tmp:
        with board.Machine.spawn(
                target, 'test_stm32mp157c_direct:gic_build', cpus=2,
                pythonpath=[PKGDIR, SRCROOT, TESTS],
                build_args={'tmp': tmp, 'secure': True}) as p:
            deadline = time.monotonic() + 60
            while True:
                out = p.qmp('human-monitor-command', **{
                    'command-line': f'xp /5wx {GIC_MARK:#x}'})
                mark = [int(x, 16)
                        for x in re.findall(r'0x([0-9a-fA-F]{8})\b',
                                            out.split(':', 1)[-1])]
                assert len(mark) == 5, out
                if mark[4] == GIC_DONE:
                    break
                assert time.monotonic() < deadline, ('no mark', out)
                time.sleep(0.05)
        with open(os.path.join(tmp, 'gic-build.json'),
                  encoding='utf-8') as fh:
            built = json.load(fh)
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    # told, as hw/arm/boot.c tells it, of a Secure entry: no change
    assert built == {'entry_el': 3, 'linux_init': 1}, built
    assert mark[:2] == [0, 0], mark


test_direct_gic_secure.machine = True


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
        if reason is None and getattr(fn, 'skip', None) is not None:
            reason = fn.skip()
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
