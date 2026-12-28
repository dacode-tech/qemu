#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The startup and remap cost of the 81 pyqemu-attrs-gate views of the
# STM32MP157C-DK2 machine over the pinned ST SVD (E11 W4, qemu:U401).
# A measurement, not a timing gate (no threshold is asserted).
#
# What is measured:
#
# - startup: in a fresh child process per run, load_svd(), machine_ir()
#   and prepare() (pure Python), then Machine.local() (qemu_init(), the
#   construction hook lowering the plan, device realize, to a ready
#   machine with all 81 gates): the wall times of the four phases and
#   the construct (QEMU) time.
# - remap: on a ready 81-gate machine, one topology commit:
#   Region.unmap() of a machine-owned 4 KiB RAM region from the system
#   memory (memory_region_del_subregion() -> memory_region_transaction_
#   commit() -> flatviews_reset()), which re-renders the FlatView of
#   every AddressSpace, the 81 gate views among them.  An ETZPC DECPROT
#   write only drives the gate deny GPIO lines and commits no memory
#   topology, so it is not the event measured here.  COMMITS such
#   unmaps are timed in one child (each its own commit).
# - nogates control: the same machine IR with only the 81 DECPROT gate
#   overrides removed (their <id>-bus views, moved memory/device
#   mappings, <id>-gate devices and 243 ETZPC IRQ links); the boot-ROM
#   secure-only override, the TZMA1 sysram-bus view and the ETZPC
#   wiring are kept, so the difference isolates the 81 gates.  The
#   control's machine_ir() still builds and discards the gate override
#   tuples, so only the construct/remap and prepare differences are
#   read as the gate cost.
#
# Topology: the pinned ST SVD (stm32mp157-svd, ST v1.7, sha256
# 141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f)
# and all 81 assigned DECPROT indices (pyqemu.machines.
# stm32mp15_etzpc.DECPROT): 6 memory nodes, 72 one-block devices and
# the TT_FDCAN/ADC/ETH groups, each behind its own pyqemu-attrs-gate and
# view <id>-bus.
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
# --commits N, --variants gates,nogates.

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
VARIANTS = ('gates', 'nogates')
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


def without_gate_overrides(ir):
    """The DK2 IR with only the 81 DECPROT gate overrides removed."""
    mem_ids = {k for k, *_ in dk2.MEMORY}
    gate_targets = set()
    for _n, gid in GATED_IDS:
        gate_targets.add(f'views.{gid}-bus')
        gate_targets.add(f'{gid}-gate')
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
    want_gates = sorted(f'{n}-gate' for _, n in GATED_IDS)
    want_views = sorted(f'{n}-bus' for _, n in GATED_IDS)
    views = sorted(v.id for v in plan.machine.views if v.id in set(want_views))
    if VARIANT == 'gates':
        if gates != want_gates or views != want_views:
            raise SystemExit(f'topology mismatch: {len(gates)} gates, '
                             f'{len(views)} gate views')
        if dropped:
            raise SystemExit(f'gates variant dropped {dropped} overrides')
    else:
        if gates or views:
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


plan, topo, phases = prepare_plan()
builder = IRBuilder(plan, warn=None)

if MODE == 'startup':
    t0 = time.perf_counter_ns()
    m = Machine.local(TARGET, builder, **builder.local_options())
    construct_ns = time.perf_counter_ns() - t0
    c = builder.result
    realized = [k for k in c.devices if k.endswith('-gate')]
    if len(realized) != topo['gates']:
        raise SystemExit(f'realized {len(realized)} gates, want '
                         f'{topo["gates"]}')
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
    realized = [k for k in c.devices if k.endswith('-gate')]
    if len(realized) != topo['gates']:
        raise SystemExit(f'realized {len(realized)} gates, want '
                         f'{topo["gates"]}')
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
else:
    raise SystemExit(f'unknown mode {MODE!r}')
'''


def child_env(pkgdir):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([pkgdir, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run_child(pkgdir, target, mode, variant, svd, commits, timeout=600):
    cmd = [sys.executable, os.path.abspath(__file__),
           '--child', mode, '--variant', variant, '--target', target,
           '--svd', svd or '', '--commits', str(commits)]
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
                      'gate_views', 'dropped_overrides')},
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
                      'gate_views', 'dropped_overrides')},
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
    parser.add_argument('--child', choices=('startup', 'remap'))
    parser.add_argument('--variant', choices=VARIANTS)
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
        }
        exec(CHILD, scope)  # pylint: disable=exec-used
        return 0
    if not args.pkgdir:
        parser.error('--pkgdir or PYQEMU_PKGDIR is required')
    variants = [v for v in args.variants.split(',') if v]
    if not variants or any(v not in VARIANTS for v in variants):
        parser.error(f'--variants must name only {", ".join(VARIANTS)}')
    if args.startup_runs < 1 or args.remap_runs < 1 or args.commits < 1:
        parser.error('runs and commits must be positive')
    command = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:]
    print('command: ' + shlex.join(command))
    result = {'variants': variants, 'startup': {}, 'remap': {}}
    for variant in variants:
        result['startup'][variant] = measure_startup(
            args.pkgdir, target, variant, args.svd, args.startup_runs,
            print)
    for variant in variants:
        result['remap'][variant] = measure_remap(
            args.pkgdir, target, variant, args.svd, args.remap_runs,
            args.commits, print)
    if 'gates' in variants and 'nogates' in variants:
        for phase in ('construct_ns', 'prepare_ns'):
            g = result['startup']['gates']['summary'][phase]['median_ns']
            n = result['startup']['nogates']['summary'][phase]['median_ns']
            result.setdefault('delta_median_ns', {})[phase] = g - n
        g = result['remap']['gates']['summary']['commit_ns']['median_ns']
        n = result['remap']['nogates']['summary']['commit_ns']['median_ns']
        result['delta_median_ns']['commit_ns'] = g - n
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
