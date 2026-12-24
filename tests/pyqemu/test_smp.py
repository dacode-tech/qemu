#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The multi-CPU pyqemu-board (D67): two Cortex-A7 CPUs, an
# a15mpcore_priv (num-cpu=2) and one A32 ELF built from a MachineIR.
# The loader puts the program at address 0 and sets CPU0's reset PC
# there; CPU1 resets at 0 too, so both read MPIDR and dispatch.  CPU1
# writes its MPIDR to RAM, enables its GIC CPU interface and its IRQ;
# CPU0 programs the GIC, waits for CPU1's MPIDR, sends SGI 5 to CPU1,
# waits for CPU1's handler to acknowledge it through GICC_IAR and write
# the value to RAM, then powers off through PSCI.  The test reads RAM
# after shutdown.  It runs under MTTCG (TCG auto with no icount) and
# under icount RR (one vCPU context at a time).  A third check exercises
# the lockstep tcg_thread validation without the protobuf runtime:
# lockstep forces RR (`-accel tcg,thread=single`) and refuses 'multi'.
#
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_smp.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the scenarios are skipped
# (exit 77).

import argparse
import json
import os
import subprocess
import sys
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenario uses Arm CPUs'
    return None


CHILD = r'''
import json, os, shutil, struct, sys, tempfile
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.ir import (
    DeviceNode, FirmwareImage, IRQInput, IRQLink, IRQOutput, IRQRef,
    MachineIR, MemoryNode, MMIOMapping, Provenance,
)

target, scenario = sys.argv[1], sys.argv[2]
CPU_TYPE = 'cortex-a7-arm-cpu'
PSCI_CONDUIT_HVC = 2
RAM_BASE = 0x0
RAM_SIZE = 0x10000
RESULT_MPIDR = 0x1000
RESULT_SGI = 0x1004
GIC_BASE = 0x2C00_0000
GICD_BASE = GIC_BASE + 0x1000
GICC_BASE = GIC_BASE + 0x2000
SGI_ID = 5

# A32 encoders (the minimal subset the program needs)
def movw(rd, imm):
    imm &= 0xffff
    return 0xe3000000 | ((imm >> 12) << 16) | (rd << 12) | (imm & 0xfff)


def movt(rd, imm):
    return movw(rd, imm) | 0x00400000


def ldr(rt, rn, off=0):
    return 0xe5900000 | (rn << 16) | (rt << 12) | off


def strw(rt, rn, off=0):
    return 0xe5800000 | (rn << 16) | (rt << 12) | off


def program():
    insns, labels, fixups = [], {}, []

    def emit(word):
        insns.append(word)

    def label(name):
        labels[name] = len(insns)

    def branch(cond_base, name):
        fixups.append((len(insns), cond_base, name))
        insns.append(cond_base)

    def mov32(rd, value):
        emit(movw(rd, value))
        emit(movt(rd, value >> 16))

    # Reset vector at 0: both CPUs start here.  Dispatch on MPIDR Aff0.
    emit(0xee100fb0)                # mrc p15, 0, r0, c0, c0, 5 (MPIDR)
    emit(0xe20010ff)                # and r1, r0, #0xff
    emit(0xe3510000)                # cmp r1, #0
    branch(0x1a000000, 'secondary')  # bne secondary
    branch(0xea000000, 'primary')    # b primary
    branch(0xea000000, 'reserved')   # 0x14: reserved vector: b .
    branch(0xea000000, 'irq')        # 0x18: IRQ vector
    branch(0xea000000, 'reserved')   # 0x1c: FIQ vector

    label('reserved')
    branch(0xea000000, 'reserved')

    label('primary')
    mov32(2, GICD_BASE)
    mov32(3, 1)
    emit(strw(3, 2, 0))             # GICD_CTLR = 1 (Group0)
    mov32(2, GICC_BASE)
    mov32(3, 0xff)
    emit(strw(3, 2, 4))             # GICC_PMR = 0xff
    mov32(3, 1)
    emit(strw(3, 2, 0))             # GICC_CTLR = 1 (Group0)
    mov32(4, RESULT_MPIDR)
    label('wait_ready')
    emit(ldr(1, 4, 0))
    emit(0xe3510000)                # cmp r1, #0
    branch(0x0a000000, 'wait_ready')  # beq wait_ready
    mov32(2, GICD_BASE)
    mov32(3, (1 << 17) | SGI_ID)     # target list: CPU1, SGI 5
    emit(strw(3, 2, 0xf00))         # GICD_SGIR
    mov32(4, RESULT_SGI)
    label('wait_ack')
    emit(ldr(1, 4, 0))
    emit(0xe3510000)                # cmp r1, #0
    branch(0x0a000000, 'wait_ack')   # beq wait_ack
    emit(movw(0, 8))                # PSCI SYSTEM_OFF
    emit(movt(0, 0x8400))
    emit(0xe1400070)                # hvc #0
    label('powered_off')
    branch(0xea000000, 'powered_off')

    label('secondary')
    mov32(2, GICC_BASE)
    mov32(3, 0xff)
    emit(strw(3, 2, 4))             # GICC_PMR = 0xff
    mov32(3, 1)
    emit(strw(3, 2, 0))             # GICC_CTLR = 1
    emit(0xf1080080)                # cpsie i
    emit(0xee100fb0)                # mrc p15, 0, r0, c0, c0, 5 (MPIDR)
    mov32(4, RESULT_MPIDR)
    emit(strw(0, 4, 0))             # publish MPIDR (CPU1 is ready)
    emit(0xf57ff05f)                # dmb sy
    label('secondary_loop')
    branch(0xea000000, 'secondary_loop')

    label('irq')
    mov32(2, GICC_BASE)
    emit(ldr(0, 2, 0x0c))           # GICC_IAR
    mov32(4, RESULT_SGI)
    emit(strw(0, 4, 0))             # acknowledge SGI to RAM
    emit(0xf57ff05f)                # dmb sy
    emit(strw(0, 2, 0x10))          # GICC_EOIR
    emit(0xe25ef004)                # subs pc, lr, #4

    for idx, base, name in fixups:
        imm = (labels[name] - (idx + 2)) & 0xffffff
        insns[idx] = base | imm
    return b''.join(w.to_bytes(4, 'little') for w in insns)


def elf32(code, entry=0):
    ident = b'\x7fELF' + bytes([1, 1, 1, 0]) + bytes(8)
    ehdr = struct.pack('<16sHHIIIIIHHHHHH', ident, 2, 40, 1, entry, 52, 0,
                       0x05000000, 52, 32, 1, 40, 0, 0)
    phdr = struct.pack('<8I', 1, 84, entry, entry, len(code), len(code), 5,
                       4)
    return ehdr + phdr + code


tmpdir = tempfile.mkdtemp(prefix='pyqemu-smp-')
try:
    elf = os.path.join(tmpdir, 'smp.elf')
    with open(elf, 'wb') as f:
        f.write(elf32(program()))
    prov = Provenance('ir', 'smp-test', 'test_smp.py')
    cpu_props = {'psci-conduit': PSCI_CONDUIT_HVC, 'has_el3': False,
                 'has_el2': False}
    ir = MachineIR(
        name='smp-test', target=target,
        memory=(MemoryNode('ram', 'ram', RAM_BASE, RAM_SIZE),),
        devices=(
            DeviceNode('cpu0', role='cpu', impl='qom', qom_type=CPU_TYPE,
                       props=cpu_props,
                       irq_in=(IRQInput('irq', 0),)),
            DeviceNode('cpu1', role='cpu', impl='qom', qom_type=CPU_TYPE,
                       props=cpu_props,
                       irq_in=(IRQInput('irq', 0),)),
            DeviceNode('mpcore', impl='qom', qom_type='a15mpcore_priv',
                       props={'num-cpu': 2, 'num-irq': 64},
                       mmio=(MMIOMapping(0, GIC_BASE),),
                       irq_out=(IRQOutput('irq0', 0),
                                IRQOutput('irq1', 1))),
        ),
        irq_links=(
            IRQLink('cpu0_irq', IRQRef('mpcore', 'irq0'),
                    IRQRef('cpu0', 0)),
            IRQLink('cpu1_irq', IRQRef('mpcore', 'irq1'),
                    IRQRef('cpu1', 0)),
        ),
        firmware=(FirmwareImage(elf, 'elf', prov, cpu='cpu0'),),
    )
    out = {}
    b = IRBuilder(ir, warn=None)
    opts = b.local_options()
    out['option_cpus'] = opts.get('cpus')
    if scenario == 'icount-rr':
        opts['icount'] = 'shift=3,sleep=off'
    with Machine.local(target, b, **opts) as m:
        out['cpus'] = [[c.index, c.path] for c in m.cpus]
        out['argv'] = m._construction.argv
        out['status'] = m.run()
        data = m.memory.read(RESULT_MPIDR, 8)
    out['mpidr'] = int.from_bytes(data[0:4], 'little')
    out['sgi'] = int.from_bytes(data[4:8], 'little')
    print(json.dumps(out))
finally:
    shutil.rmtree(tmpdir, True)
'''


def run_child(scenario):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, _target(), scenario],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=180)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def test_smp_mttcg():
    """D67: two A7 CPUs + a15mpcore_priv under MTTCG (TCG auto)."""
    out = run_child('mttcg')
    assert out['option_cpus'] == 2, out
    assert out['cpus'] == [[0, '/machine/cpu[0]'],
                           [1, '/machine/cpu[1]']], out
    argv = out['argv']
    assert argv[argv.index('-smp') + 1] == 'cpus=2,maxcpus=2', argv
    assert '-accel' not in argv, argv
    assert out['status'] == 0, out
    assert out['mpidr'] != 0 and (out['mpidr'] & 0xff) == 1, hex(out['mpidr'])
    assert (out['sgi'] & 0x3ff) == 5, hex(out['sgi'])


def test_smp_icount_rr():
    """D67: the same machine under icount, QEMU's RR mode."""
    out = run_child('icount-rr')
    assert out['option_cpus'] == 2, out
    assert out['cpus'] == [[0, '/machine/cpu[0]'],
                           [1, '/machine/cpu[1]']], out
    argv = out['argv']
    assert argv[argv.index('-smp') + 1] == 'cpus=2,maxcpus=2', argv
    assert argv[argv.index('-icount') + 1] == 'shift=3,sleep=off', argv
    assert out['status'] == 0, out
    assert out['mpidr'] != 0 and (out['mpidr'] & 0xff) == 1, hex(out['mpidr'])
    assert (out['sgi'] & 0x3ff) == 5, hex(out['sgi'])


def test_lockstep_tcg_thread():
    """
    D67: lockstep runs under icount, which disables MTTCG; the launch
    validation forces tcg_thread='single' (emitted as -accel
    tcg,thread=single) and refuses 'multi'.  Uses the real
    SpawnedMachine._check_sync() validation with a fake protobuf module:
    no protobuf runtime and no child launch are needed.
    """
    if SRCROOT not in sys.path:
        sys.path.insert(0, SRCROOT)
    from pyqemu import board
    from pyqemu.link import Coordinator
    from pyqemu.sync import SyncPolicy

    class FakeSpawn:
        _sync = None
        _peer_id = None
        _pacing = None

    def check_sync(opts, local):
        return board.SpawnedMachine._check_sync(FakeSpawn(), opts, local)

    coord = Coordinator(sync=SyncPolicy(), pb=object())
    try:
        coord.declare('a', None)
        local = {'tcg_thread': 'multi'}
        try:
            check_sync({'link': coord, 'peer_id': 'a'}, local)
        except ValueError as e:
            assert "tcg_thread='multi' is refused" in str(e), e
            assert 'RR is forced' in str(e), e
        else:
            raise AssertionError("lockstep tcg_thread='multi' not refused")
        for thread in (None, 'single'):
            local = {} if thread is None else {'tcg_thread': thread}
            link = check_sync({'link': coord, 'peer_id': 'a'}, local)
            assert link is coord
            assert local['tcg_thread'] == 'single', local
            checked = board._validate_local(
                'qemu._qemu_arm',
                {'icount': 'shift=3,sleep=off',
                 'tcg_thread': local['tcg_thread']},
                resolve_datadir=False)
            args = checked['args']
            i = args.index('-accel')
            assert args[i + 1] == 'tcg,thread=single', args
        # an explicit multi with icount is refused before QEMU as well
        try:
            board._validate_local(
                'qemu._qemu_arm',
                {'icount': 'shift=3,sleep=off', 'tcg_thread': 'multi'},
                resolve_datadir=False)
        except ValueError as e:
            assert 'MTTCG' in str(e), e
        else:
            raise AssertionError('tcg_thread=multi with icount not refused')
    finally:
        coord.close()


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    if reason:
        print(f'SKIP: {reason}')
        return 77
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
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
