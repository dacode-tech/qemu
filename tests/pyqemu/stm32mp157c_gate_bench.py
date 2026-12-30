#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The startup, remap and execution cost of the 80 DECPROT firewalls of
# the STM32MP157C-DK2 machine over the pinned ST SVD (E11 W4,
# qemu:U401; the RAM IOMMU ports of qemu:U395).  A measurement, not a
# timing gate (no threshold is asserted).
#
# What is measured:
#
# - startup: in a fresh child process per run, load_svd(), machine_ir()
#   and prepare() (pure Python), then Machine.local() (qemu_init(), the
#   construction hook lowering the plan, device realize, to a ready
#   machine with all 80 firewalls): the wall times of the four phases
#   and the construct (QEMU) time.
# - remap: on a ready machine, one topology commit: Region.unmap() of a
#   machine-owned 4 KiB RAM region from the system memory
#   (memory_region_del_subregion() -> memory_region_transaction_
#   commit() -> flatviews_reset()), which re-renders the FlatView of
#   every AddressSpace, the 80 firewall views and the ports' own
#   address spaces among them.  An ETZPC DECPROT write only drives the
#   deny GPIO lines (on a port, it also unmaps the port's IOMMU
#   translations) and commits no memory topology, so it is not the
#   event measured here.  COMMITS such unmaps are timed in one child
#   (each its own commit).
# - variants of the DK2 IR (startup and remap):
#   - gates: the machine as built (U395): 74 pyqemu-attrs-gate devices
#     and 6 pyqemu-attrs-iommu ports (BKPSRAM, SRAM1..4, RETRAM), each
#     with its view <id>-bus;
#   - memgates: the topology before U395, the six memories behind
#     pyqemu-attrs-gate as well (80 gates, no port; the child sets
#     PORT_MEMORY of the SoC module, pyqemu.machines.stm32mp157, to ()
#     before machine_ir(), in its own process);
#   - nogates control: the same machine IR with only the 80 DECPROT
#     firewall overrides removed (their <id>-bus views, moved memory/
#     device mappings, <id>-gate/<id>-port devices and 240 ETZPC IRQ
#     links); the boot-ROM secure-only override, the TZMA1 sysram-bus
#     view and the ETZPC wiring are kept, so the difference isolates
#     the 80 firewalls.  The control's machine_ir() still builds and
#     discards the firewall override tuples, so only the construct/
#     remap and prepare differences are read as the firewall cost.
# - exec (U395): guest execution from a gated RAM, in a small machine
#   of its own (one cortex-a15 with EL3, a 64 KiB boot RAM at 0, a
#   128 KiB SRAM at 0x30000000 as on the DK2): a secure CPU runs, from
#   the SRAM, a loop of EXEC_ITERS iterations of five instructions (a
#   load, an add and a store of a word of the same SRAM, a subs and a
#   bne), then PSCI SYSTEM_OFF; the wall time of Machine.run() is
#   measured.  It includes a fixed cost (vCPU start, translation, PSCI
#   off; about 1 ms on the debug build), so the cost per iteration is
#   the slope between runs at two --exec-iters values, not run_ns /
#   iters.  Variants: control (the SRAM plain RAM in the system
#   memory), port (behind a pyqemu-attrs-iommu port, open), gate
#   (behind a pyqemu-attrs-gate, open: the pre-U395 path, every fetch
#   and access through MMIO) and port_ro (the port with
#   deny-nonsecure-write high and the SRAM reached through an NS = 1
#   section, so the non-secure fetches and loads go through the port's
#   filter region: the DECPROT 0b01 path; the loop's store then aborts,
#   so it stores to the boot RAM instead).
#
# Topology: the pinned ST SVD (stm32mp157-svd, ST v1.7, sha256
# 141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f)
# and all 80 assigned DECPROT indices (pyqemu.machines.
# stm32mp15_etzpc.DECPROT): 6 memory nodes, 71 one-block devices and
# the TT_FDCAN/ADC/ETH groups, each behind its own firewall and view
# <id>-bus.  The U395/U401 figures recorded in stm32mp1-bringup.md were
# measured with 81 (D90 removed the false GPIOZ index 6, reserved in
# RM0436 Table 94; GPIOZ is secured by its own SECCFGR).
#
# Run from the source tree root with the build's pyvenv and the
# tests/pyqemu/meson.build environment, e.g.:
#
#   LD_PRELOAD=$(gcc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#   PYQEMU_PKGDIR=<build>/pyqemu PYQEMU_MODULE=qemu._qemu_arm \
#   <build>/pyvenv/bin/python3 tests/pyqemu/stm32mp157c_gate_bench.py
#
# The pinned ST SVD must be in the per-user input cache
# (~/.local/state/qemu/inputs/sha256/141e7a4f...ed14f/STM32MP157x.svd)
# or supplied with --svd / PYQEMU_STM32MP157_SVD.  Options: --pkgdir,
# --module, --target, --svd, --startup-runs N, --remap-runs N,
# --commits N, --variants gates,memgates,nogates, --exec-runs N,
# --exec-iters N, --exec-variants control,port,gate,port_ro.

import argparse
import json
import os
import shlex
import subprocess
import sys
import time

TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
SVD_ENV = 'PYQEMU_STM32MP157_SVD'
SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
VARIANTS = ('gates', 'memgates', 'nogates')
EXEC_VARIANTS = ('control', 'port', 'gate', 'port_ro')
SCRATCH_BASE = 0x8000_0000
SCRATCH_STRIDE = 0x2000
SCRATCH_SIZE = 0x1000
USART2_BASE = 0x4000_E000

CHILD = r'''
import dataclasses, json, time
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder, prepare
from pyqemu.peripheral import Attrs
from pyqemu.machines import stm32mp157c_dk2 as dk2


FIREWALL = ('-gate', '-port')


def without_gate_overrides(ir):
    """The DK2 IR with only the 80 DECPROT firewall overrides removed."""
    mem_ids = {k for k, *_ in dk2.MEMORY}
    gate_targets = set()
    for _n, gid in GATED_IDS:
        gate_targets.add(f'views.{gid}-bus')
        gate_targets.add(f'{gid}-gate')
        gate_targets.add(f'{gid}-port')
        if gid in mem_ids:
            gate_targets.add(f'memory.{gid}')
        else:
            for member in dk2.GATE_MEMBERS[gid]:
                gate_targets.add(member)
            # the group's memory nodes (the FDCAN message RAM, U402)
            for member in dk2.GATE_MEMORY.get(gid, ()):
                gate_targets.add(f'memory.{member}')
        for suffix in ('s', 'ns_r', 'ns_w'):
            gate_targets.add(f'irq_links.etzpc_{gid}_{suffix}')
    kept = []
    dropped = 0
    for o in ir.overrides:
        if o.reason.startswith('G11: ') and o.target in gate_targets:
            dropped += 1
        else:
            kept.append(o)
    return dataclasses.replace(ir, overrides=tuple(kept)), dropped


def prepare_plan():
    t0 = time.perf_counter_ns()
    svd = dk2.load_svd(local=SVD_PATH or None)
    if VARIANT == 'memgates':
        # the pre-U395 topology: every firewall a pyqemu-attrs-gate (the
        # SoC module's table, which secure_overrides reads; U446)
        from pyqemu.machines import stm32mp157 as soc
        soc.PORT_MEMORY = ()
        dk2.PORT_MEMORY = ()
    t1 = time.perf_counter_ns()
    ir = dk2.machine_ir(svd, strict_gates=True)
    dropped = 0
    if VARIANT == 'nogates':
        ir, dropped = without_gate_overrides(ir)
    t2 = time.perf_counter_ns()
    plan = prepare(ir)
    t3 = time.perf_counter_ns()
    gates = sorted(d.id for d in plan.machine.devices
                   if d.id.endswith('-gate'))
    ports = sorted(d.id for d in plan.machine.devices
                   if d.id.endswith('-port'))
    want_gates = sorted(f'{n}-gate' for _, n in GATED_IDS
                        if n not in dk2.PORT_MEMORY)
    want_ports = sorted(f'{n}-port' for n in dk2.PORT_MEMORY)
    want_views = sorted(f'{n}-bus' for _, n in GATED_IDS)
    views = sorted(v.id for v in plan.machine.views if v.id in set(want_views))
    if VARIANT in ('gates', 'memgates'):
        if gates != want_gates or ports != want_ports or \
                views != want_views:
            raise SystemExit(f'topology mismatch: {len(gates)} gates, '
                             f'{len(ports)} ports, '
                             f'{len(views)} gate views')
        if (len(gates), len(ports)) != \
                ((74, 6) if VARIANT == 'gates' else (80, 0)):
            raise SystemExit(f'{VARIANT}: {len(gates)} gates, '
                             f'{len(ports)} ports')
        if dropped:
            raise SystemExit(f'gates variant dropped {dropped} overrides')
    else:
        if gates or ports or views:
            raise SystemExit(f'nogates control has {len(gates)} gates, '
                             f'{len(views)} gate views')
        if not dropped:
            raise SystemExit('nogates control dropped no gate overrides')
    mem = {n.id: n for n in plan.machine.memory}
    view_ids = {v.id for v in plan.machine.views}
    if mem['rom'].container != 'secure':
        raise SystemExit('boot ROM secure-only override missing')
    if 'sysram-bus' not in view_ids or \
            mem['sysram'].container != 'sysram-bus':
        raise SystemExit('TZMA1 sysram-bus override missing')
    topo = {
        'svd_sha256': svd.provenance.catalog_sha256,
        'svd_peripherals': len(svd.peripherals),
        'gates': len(gates),
        'ports': len(ports),
        'gate_views': len(views),
        'dropped_overrides': dropped,
    }
    phases = {
        'load_svd_ns': t1 - t0,
        'machine_ir_ns': t2 - t1,
        'prepare_ns': t3 - t2,
        'ir_total_ns': t3 - t0,
    }
    return plan, topo, phases


if MODE != 'exec':
    plan, topo, phases = prepare_plan()
    builder = IRBuilder(plan, warn=None)

if MODE == 'startup':
    t0 = time.perf_counter_ns()
    m = Machine.local(TARGET, builder, **builder.local_options())
    construct_ns = time.perf_counter_ns() - t0
    c = builder.result
    realized = [k for k in c.devices if k.endswith(FIREWALL)]
    if len(realized) != topo['gates'] + topo['ports']:
        raise SystemExit(f'realized {len(realized)} firewalls, want '
                         f'{topo["gates"]} + {topo["ports"]}')
    out = {'mode': MODE, 'variant': VARIANT, **topo, **phases,
           'construct_ns': construct_ns,
           'python_ns': phases['ir_total_ns'],
           'total_ns': phases['ir_total_ns'] + construct_ns}
    m.close()
    print(json.dumps(out, sort_keys=True))
elif MODE == 'remap':
    scratch = []

    def build(m):
        builder(m)
        for i in range(COMMITS):
            scratch.append(m.add_ram(
                f'u401-scratch{i}', SCRATCH_BASE + i * SCRATCH_STRIDE,
                SCRATCH_SIZE))

    t0 = time.perf_counter_ns()
    m = Machine.local(TARGET, build, **builder.local_options())
    build_ns = time.perf_counter_ns() - t0
    c = builder.result
    realized = [k for k in c.devices if k.endswith(FIREWALL)]
    if len(realized) != topo['gates'] + topo['ports']:
        raise SystemExit(f'realized {len(realized)} firewalls, want '
                         f'{topo["gates"]} + {topo["ports"]}')
    ext = m._ext
    S, NS = Attrs(secure=True), Attrs(secure=False)
    # the scratch region is mapped; USART2 (DECPROT 30, non-secure at
    # reset) is reachable through its gate from both worlds
    m.memory.write(SCRATCH_BASE, b'\x11\x22\x33\x44')
    if m.memory.read(SCRATCH_BASE, 4) != b'\x11\x22\x33\x44':
        raise SystemExit('scratch readback failed')
    before = m.memory.read(USART2_BASE, 4, attrs=NS)
    m.memory.read(USART2_BASE, 4, attrs=S)
    commit_ns = []
    for region in scratch:
        t0 = time.perf_counter_ns()
        region.unmap()
        commit_ns.append(time.perf_counter_ns() - t0)
    if len(commit_ns) != COMMITS:
        raise SystemExit(f'{len(commit_ns)} commits timed, want {COMMITS}')
    try:
        m.memory.read(SCRATCH_BASE, 4)
        unmapped = False
    except ext.MemoryAccessError:
        unmapped = True
    after = m.memory.read(USART2_BASE, 4, attrs=NS)
    out = {'mode': MODE, 'variant': VARIANT, **topo, **phases,
           'build_ns': build_ns, 'commit_ns': commit_ns,
           'scratch_unmapped': unmapped,
           'gate_read_stable': before == after}
    m.close()
    print(json.dumps(out, sort_keys=True))
elif MODE == 'exec':
    exec(EXEC_CHILD)  # pylint: disable=exec-used
else:
    raise SystemExit(f'unknown mode {MODE!r}')
'''

EXEC_CHILD = r'''
import struct
from pyqemu.board import Device

SRAM = 0x3000_0000
ETZPC = 0x5c00_7000
NS_VA = 0x4000_0000        # port_ro: SRAM through an NS = 1 section
SRAM_SIZE = 0x2_0000
TTB = 0x4000
DATA = 0x1000              # the loop's word, from the SRAM (or RAM) base


def movw(rd, imm):
    return 0xe3000000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def movt(rd, imm):
    return 0xe3400000 | ((imm >> 12) & 0xf) << 16 | rd << 12 | imm & 0xfff


def li(rd, imm):
    return [movw(rd, imm & 0xffff), movt(rd, imm >> 16)]


ro = VARIANT == 'port_ro'
# boot RAM at 0: (port_ro: MMU on, SRAM at NS_VA non-secure) jump to
# the loop
boot = []
if ro:
    boot += li(0, TTB) + [0xee020f10, 0xe3a00001, 0xee030f10,
                          0xee110f10, 0xe3800001, 0xee010f10, 0xf57ff06f]
base = NS_VA if ro else SRAM
boot += li(4, DATA if ro else SRAM + DATA) + li(1, EXEC_ITERS) + \
    li(0, base) + [0xe12fff10]                  # bx r0
BOOT = struct.pack(f'<{len(boot)}I', *boot)
# in the SRAM: the loop, then PSCI SYSTEM_OFF
LOOP = struct.pack('<9I',
    0xe5942000,                 # ldr r2, [r4]
    0xe2822001,                 # add r2, r2, #1
    0xe5842000,                 # str r2, [r4]
    0xe2511001,                 # subs r1, r1, #1
    0x1afffffa,                 # bne the ldr
    movw(0, 0x0008), movt(0, 0x8400),
    0xe1600070,                 # smc #0
    0xeafffffe)                 # b .
SECTION = 0xc02
TABLE = {0x000: SECTION, 0x300: SRAM | SECTION,
         0x400: SRAM | SECTION | 1 << 19, 0x5c0: 0x5c00_0000 | SECTION}
keep = {}


def build(m):
    m.add_cpu('cortex-a15-arm-cpu', has_el3=True, **{'psci-conduit': 1})
    m.add_ram('ram', 0, 0x1_0000)
    m.memory.write(0, BOOT)
    for idx, desc in TABLE.items():
        m.memory.write(TTB + 4 * idx, desc.to_bytes(4, 'little'))
    if VARIANT == 'control':
        m.add_ram('sram', SRAM, SRAM_SIZE)
        return
    bus = m.add_view('sram-bus', base=None)
    m.add_ram('sram', 0, SRAM_SIZE, container=bus)
    kind = 'pyqemu-attrs-gate' if VARIANT == 'gate' else \
        'pyqemu-attrs-iommu'
    fw = Device(kind, downstream=bus, size=SRAM_SIZE)
    m.attach(fw, name='fw')
    fw.mmio[0].map(SRAM)
    keep['fw'] = fw
    # driven by an ETZPC, DECPROT 80 (SRAM1's; 0b11 at reset)
    etzpc = Device('stm32mp1-etzpc')
    m.attach(etzpc, name='etzpc')
    etzpc.mmio[0].map(ETZPC)
    etzpc._connect_gpio_out(80, 'deny-secure', fw.gpio_in(0))
    for name in ('deny-nonsecure-read', 'deny-nonsecure-write'):
        etzpc._connect_gpio_out(80, name, fw.gpio_in(0, name))


S = Attrs(secure=True)
m = Machine.local(TARGET, build)
m.memory.write(SRAM, LOOP, attrs=S)
if ro:
    # DECPROT 80 = 0b01: non-secure read only (deny-nonsecure-write)
    m.memory.write(ETZPC + 0x24, (0xffff_fffd).to_bytes(4, 'little'),
                   attrs=S)
t0 = time.perf_counter_ns()
status = m.run()
run_ns = time.perf_counter_ns() - t0
word = int.from_bytes(m.memory.read((0 if ro else SRAM) + DATA, 4, attrs=S),
                      'little')
counters = [keep['fw'].props['blocked'], keep['fw'].props['forwarded']] \
    if 'fw' in keep else None
keep.clear()
m.close()
print(json.dumps({'mode': MODE, 'variant': VARIANT, 'iters': EXEC_ITERS,
                  'status': status, 'run_ns': run_ns, 'word': word,
                  'counters': counters}, sort_keys=True))
'''


def child_env(pkgdir):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([pkgdir, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run_child(pkgdir, target, mode, variant, svd, commits, timeout=600,
              iters=0):
    cmd = [sys.executable, os.path.abspath(__file__),
           '--child', mode, '--variant', variant, '--target', target,
           '--svd', svd or '', '--commits', str(commits),
           '--exec-iters', str(iters)]
    t0 = time.perf_counter_ns()
    proc = subprocess.run(cmd, env=child_env(pkgdir), cwd=pkgdir,
                          check=False, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=timeout)
    wall = time.perf_counter_ns() - t0
    if proc.returncode != 0:
        raise SystemExit(f'child {mode}/{variant} exited with '
                         f'{proc.returncode}:\n{proc.stderr}')
    if any(r in proc.stderr for r in SANITIZER_REPORTS):
        raise SystemExit(f'a sanitizer reported an error in {mode}/'
                         f'{variant}:\n{proc.stderr}')
    result = json.loads(proc.stdout.splitlines()[-1])
    result['child_wall_ns'] = wall
    return result


def median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def summary(values):
    return {'n': len(values), 'median_ns': median(values),
            'min_ns': min(values), 'max_ns': max(values)}


def measure_startup(pkgdir, target, variant, svd, runs, raw):
    results = []
    for rep in range(runs):
        result = run_child(pkgdir, target, 'startup', variant, svd, 0)
        results.append(result)
        raw(f'RAW mode=startup variant={variant} run={rep} '
            f'{json.dumps(result, sort_keys=True)}')
    keys = ('load_svd_ns', 'machine_ir_ns', 'prepare_ns', 'ir_total_ns',
            'construct_ns', 'total_ns', 'child_wall_ns')
    return {
        'runs': runs,
        'topology': {k: results[0][k] for k in
                     ('svd_sha256', 'svd_peripherals', 'gates',
                      'ports', 'gate_views', 'dropped_overrides')},
        'summary': {k: summary([r[k] for r in results]) for k in keys},
        'raw_ns': {k: [r[k] for r in results] for k in keys},
    }


def measure_remap(pkgdir, target, variant, svd, runs, commits, raw):
    results = []
    for rep in range(runs):
        result = run_child(pkgdir, target, 'remap', variant, svd, commits)
        results.append(result)
        raw(f'RAW mode=remap variant={variant} run={rep} '
            f'{json.dumps(result, sort_keys=True)}')
    all_commits = [t for r in results for t in r['commit_ns']]
    checks = {
        'scratch_unmapped': all(r['scratch_unmapped'] for r in results),
        'gate_read_stable': all(r['gate_read_stable'] for r in results),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise SystemExit(f'remap validation failed in {variant}: '
                         + ', '.join(failed))
    return {
        'runs': runs,
        'commits_per_run': commits,
        'topology': {k: results[0][k] for k in
                     ('svd_sha256', 'svd_peripherals', 'gates',
                      'ports', 'gate_views', 'dropped_overrides')},
        'summary': {
            'commit_ns': summary(all_commits),
            'run_median_ns': summary(
                [median(r['commit_ns']) for r in results]),
            'build_ns': summary([r['build_ns'] for r in results]),
        },
        'raw_ns': {'commits': [r['commit_ns'] for r in results],
                   'build_ns': [r['build_ns'] for r in results]},
        'checks': checks,
    }


def measure_exec(pkgdir, target, variant, runs, iters, raw):
    results = []
    for rep in range(runs):
        result = run_child(pkgdir, target, 'exec', variant, '', 0,
                           iters=iters)
        results.append(result)
        raw(f'RAW mode=exec variant={variant} run={rep} '
            f'{json.dumps(result, sort_keys=True)}')
    for r in results:
        if r['status'] != 0 or r['word'] != iters:
            raise SystemExit(f'exec {variant}: the loop did not complete: '
                             f'{r}')
    runs_ns = [r['run_ns'] for r in results]
    return {'runs': runs, 'iters': iters,
            'summary': {'run_ns': summary(runs_ns),
                        'ns_per_iter': median(runs_ns) / iters},
            'raw_ns': runs_ns, 'counters': results[0]['counters']}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=os.environ.get('PYQEMU_PKGDIR'))
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--target', default=None)
    parser.add_argument('--svd', default=os.environ.get(SVD_ENV, ''))
    parser.add_argument('--startup-runs', type=int, default=5)
    parser.add_argument('--remap-runs', type=int, default=3)
    parser.add_argument('--commits', type=int, default=10)
    parser.add_argument('--variants', default=','.join(VARIANTS))
    parser.add_argument('--exec-runs', type=int, default=3)
    parser.add_argument('--exec-iters', type=int, default=100000)
    parser.add_argument('--exec-variants', default=','.join(EXEC_VARIANTS))
    parser.add_argument('--child', choices=('startup', 'remap', 'exec'))
    parser.add_argument('--variant', choices=VARIANTS + EXEC_VARIANTS)
    args = parser.parse_args()
    target = args.target or args.module.split('_qemu_', 1)[-1]
    if args.child:
        if args.variant is None:
            parser.error('--child needs --variant')
        sys.path[:0] = [TESTS, SRCROOT]
        import pyqemu.machines.stm32mp157c_dk2 as dk2
        scope = {
            'TARGET': target, 'MODE': args.child,
            'VARIANT': args.variant, 'SVD_PATH': args.svd,
            'COMMITS': args.commits, 'SCRATCH_BASE': SCRATCH_BASE,
            'SCRATCH_STRIDE': SCRATCH_STRIDE, 'SCRATCH_SIZE': SCRATCH_SIZE,
            'USART2_BASE': USART2_BASE, 'GATED_IDS': dk2.GATED,
            'EXEC_CHILD': EXEC_CHILD, 'EXEC_ITERS': args.exec_iters,
        }
        exec(CHILD, scope)  # pylint: disable=exec-used
        return 0
    if not args.pkgdir:
        parser.error('--pkgdir or PYQEMU_PKGDIR is required')
    variants = [v for v in args.variants.split(',') if v]
    if any(v not in VARIANTS for v in variants):
        parser.error(f'--variants must name only {", ".join(VARIANTS)}')
    exec_variants = [v for v in args.exec_variants.split(',') if v]
    if any(v not in EXEC_VARIANTS for v in exec_variants):
        parser.error('--exec-variants must name only '
                     f'{", ".join(EXEC_VARIANTS)}')
    if not variants and not exec_variants:
        parser.error('nothing to measure')
    if args.startup_runs < 1 or args.remap_runs < 1 or args.commits < 1 \
            or args.exec_runs < 1 or args.exec_iters < 1:
        parser.error('runs, commits and iterations must be positive')
    command = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:]
    print('command: ' + shlex.join(command))
    result = {'variants': variants, 'exec_variants': exec_variants,
              'startup': {}, 'remap': {}, 'exec': {}}
    for variant in variants:
        result['startup'][variant] = measure_startup(
            args.pkgdir, target, variant, args.svd, args.startup_runs,
            print)
    for variant in variants:
        result['remap'][variant] = measure_remap(
            args.pkgdir, target, variant, args.svd, args.remap_runs,
            args.commits, print)
    for variant in exec_variants:
        result['exec'][variant] = measure_exec(
            args.pkgdir, target, variant, args.exec_runs, args.exec_iters,
            print)
    for a, b in (('gates', 'nogates'), ('memgates', 'nogates'),
                 ('gates', 'memgates')):
        if a not in variants or b not in variants:
            continue
        delta = result.setdefault('delta_median_ns', {}).setdefault(
            f'{a}-{b}', {})
        for phase in ('construct_ns', 'prepare_ns'):
            x = result['startup'][a]['summary'][phase]['median_ns']
            y = result['startup'][b]['summary'][phase]['median_ns']
            delta[phase] = x - y
        x = result['remap'][a]['summary']['commit_ns']['median_ns']
        y = result['remap'][b]['summary']['commit_ns']['median_ns']
        delta['commit_ns'] = x - y
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
