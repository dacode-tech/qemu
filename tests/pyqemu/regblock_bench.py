#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The OC6-B callback-cost measurement of the per-register/field Python
# hooks of the generic register block (U266), after the D4 baseline of
# the Python peripherals (peripheral_bench.py, U233).
#
# Every mode reads one 32-bit register of a pyqemu-regblock N times
# (regblock_build.COST_*):
#
# - hooked: register R of the hooked block "cost", whose one observe
#   hook (regblock_build.hook_count) counts its calls: each read runs
#   prb_read_hooked(), register_read(), the post_read callback, the
#   noexcept-with-gil trampoline (BQL check, callback-depth pair) and
#   RegisterHooks.access() with one hook call.
# - unhooked: register Q of the same block, which has no hook: the
#   hooked ops find the register and fall through to prb_read(); no
#   Python runs.
# - plain: register R of the block "costp", which has no hook at all:
#   the unchanged no-hook fast path (ops.read = prb_read).
#
# Each mode runs twice: from a guest loop on the vCPU thread (ldr, subs,
# bne; then PSCI off), one child process per access count, timing
# Machine.run(); and from the Python thread that built the machine
# (Machine.memory.read, which holds the GIL already), all modes in one
# child.  Two access counts give a slope that cancels the fixed cost of
# a run and of the loop.  The slope differences are the costs:
# hooked - plain is the added cost of a hooked read, unhooked - plain
# the cost the hooked ops add to a register without hooks.  The child
# checks the hook ran exactly N times on the expected thread and that
# the no-hook block called no hook phase.  This is a measurement, not a
# timing gate.
#
# Run with the build's pyvenv and PYQEMU_PKGDIR (as test_regblock.py),
# e.g.:
#
#   PYQEMU_PKGDIR=<build>/pyqemu \
#       <build>/pyvenv/bin/python3 tests/pyqemu/regblock_bench.py
#
# On an ASan/UBSan build, pass the same LD_PRELOAD/ASAN_OPTIONS/
# UBSAN_OPTIONS environment as tests/pyqemu/meson.build.
#
# Options: --pkgdir, --module, --target, --counts LO,HI (default
# 2000,12000), --repeat N (default 1).  test_regblock.py's
# test_hook_cost runs measure() with small counts under meson.

import argparse
import json
import os
import shlex
import subprocess
import sys

TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
MODES = ('hooked', 'unhooked', 'plain')

CHILD = r'''
import json, struct, sys, threading, time
import regblock_build as rb
from pyqemu.board import Machine

target = TARGET
mode = MODE
counts = [int(x) for x in COUNTS.split(',')]
PSCI_CONDUIT_HVC = 2
ADDR = {'hooked': rb.COST_BASE, 'unhooked': rb.COST_BASE + 4,
        'plain': rb.COST_PLAIN_BASE}
out = {}
held = {}


def movw(rd, imm):
    imm &= 0xffff
    return (0xe3000000 | (((imm >> 12) & 0xf) << 16) |
            ((rd & 0xf) << 12) | (imm & 0xfff))


def movt(rd, imm):
    imm &= 0xffff
    return (0xe3400000 | (((imm >> 12) & 0xf) << 16) |
            ((rd & 0xf) << 12) | (imm & 0xfff))


def loop_program(addr, count):
    insns = [
        movw(1, addr), movt(1, addr >> 16),
        movw(2, count), movt(2, count >> 16),
        0xe5910000,  # ldr r0, [r1]
        0xe2522001,  # subs r2, r2, #1
        0x1afffffc,  # bne loop
        0xe3000008, 0xe3480400, 0xe1400070, 0xeafffffe,  # PSCI off
    ]
    return struct.pack('<%dI' % len(insns), *insns)


def blocks(m):
    held['cost'] = m.add_register_block(rb.COST_NODE, name='cost',
                                        base=rb.COST_BASE)
    held['costp'] = m.add_register_block(rb.COST_BLOCK, name='costp',
                                         base=rb.COST_PLAIN_BASE)


def info(m):
    return {k: m._ext._regblock_hook_info(held[k].handle)
            for k in ('cost', 'costp')}


def calls(m):
    return held['cost'].register_hooks.hook_state('cost_obs').get('n', 0)


main_thread = threading.get_ident()
if mode != 'main':
    n = counts[0]

    def build(m):
        m.add_cpu(rb.CPU_TYPE, **{'psci-conduit': PSCI_CONDUIT_HVC})
        m.add_ram('sram', 0, 0x1_0000)
        m.memory.write(0, loop_program(ADDR[mode], n))
        blocks(m)

    m = Machine.local(target, build)
    t0 = time.perf_counter_ns()
    status = m.run()
    elapsed = time.perf_counter_ns() - t0
    state = held['cost'].register_hooks.hook_state('cost_obs')
    out.update(mode=mode, count=n, status=status, elapsed_ns=elapsed,
               hook_calls=calls(m), info=info(m),
               vcpu_thread=state.get('thread') not in (None, main_thread))
    expect = n if mode == 'hooked' else 0
    if status != 0 or out['hook_calls'] != expect or \
            out['info']['cost']['hook_calls'] != expect or \
            out['info']['costp']['hook_calls'] != 0 or \
            out['info']['costp']['hook_ops'] or \
            (mode == 'hooked' and not out['vcpu_thread']):
        raise SystemExit(f'{mode} check failed: {out}')
    m.close()
else:
    def build(m):
        m.add_cpu(rb.CPU_TYPE)
        blocks(m)

    m = Machine.local(target, build)
    read = m.memory.read
    warm = 100
    for addr in ADDR.values():
        for _ in range(warm):
            read(addr, 4)
    out['mode'] = 'main'
    out['counts'] = counts
    for name, addr in ADDR.items():
        result = []
        for n in counts:
            t0 = time.perf_counter_ns()
            for _ in range(n):
                read(addr, 4)
            result.append(time.perf_counter_ns() - t0)
        out[name + '_ns'] = result
    out['hook_calls'] = calls(m)
    out['info'] = info(m)
    expect = warm + sum(counts)
    if out['hook_calls'] != expect or \
            out['info']['cost']['hook_calls'] != expect or \
            out['info']['costp']['hook_calls'] != 0:
        raise SystemExit(f'main check failed: {out}')
    m.close()

print(json.dumps(out, sort_keys=True))
'''


def child_env(pkgdir):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([pkgdir, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run_child(pkgdir, target, mode, counts, timeout=300):
    cmd = [sys.executable, os.path.abspath(__file__),
           '--child', mode, '--counts', counts, '--target', target]
    proc = subprocess.run(cmd, env=child_env(pkgdir), cwd=pkgdir,
                          check=False, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise SystemExit(f'child {mode} exited with {proc.returncode}:\n'
                         f'{proc.stderr}')
    if any(r in proc.stderr for r in SANITIZER_REPORTS):
        raise SystemExit(f'a sanitizer reported an error in {mode}:\n'
                         f'{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def slope(t1, t2, n1, n2):
    return (t2 - t1) / (n2 - n1)


def median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def measure(pkgdir, target, counts, repeat, raw=None):
    """The per-repeat slopes and their median; raw lines to raw()."""
    summaries = []
    for rep in range(repeat):
        run = {}
        for mode in MODES:
            run[mode] = [run_child(pkgdir, target, mode, str(n))
                         for n in counts]
        run['main'] = run_child(pkgdir, target, 'main',
                                f'{counts[0]},{counts[1]}')
        if raw is not None:
            for mode in MODES + ('main',):
                raw(f'RAW repeat={rep} {mode} '
                    f'{json.dumps(run[mode], sort_keys=True)}')
        s = {'repeat': rep}
        for mode in MODES:
            s[f'vcpu_{mode}_ns'] = slope(run[mode][0]['elapsed_ns'],
                                         run[mode][1]['elapsed_ns'],
                                         counts[0], counts[1])
            s[f'main_{mode}_ns'] = slope(run['main'][mode + '_ns'][0],
                                         run['main'][mode + '_ns'][1],
                                         counts[0], counts[1])
        for where in ('vcpu', 'main'):
            s[f'{where}_hook_extra_ns'] = \
                s[f'{where}_hooked_ns'] - s[f'{where}_plain_ns']
            s[f'{where}_unhooked_extra_ns'] = \
                s[f'{where}_unhooked_ns'] - s[f'{where}_plain_ns']
        summaries.append(s)
    keys = [k for k in summaries[0] if k != 'repeat']
    return {'counts': counts, 'repeat': repeat, 'runs': summaries,
            'median': {k: median([s[k] for s in summaries]) for k in keys}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=os.environ.get('PYQEMU_PKGDIR'))
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--target', default=None)
    parser.add_argument('--counts', default='2000,12000')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--child', choices=MODES + ('main',))
    args = parser.parse_args()
    target = args.target or args.module.split('_qemu_', 1)[-1]
    counts = [int(x) for x in args.counts.split(',')]
    if args.child:
        sys.path[:0] = [TESTS, SRCROOT]
        scope = {'TARGET': target, 'MODE': args.child,
                 'COUNTS': args.counts}
        exec(CHILD, scope)  # pylint: disable=exec-used
        return 0
    if not args.pkgdir:
        parser.error('--pkgdir or PYQEMU_PKGDIR is required')
    if len(counts) != 2 or not 0 < counts[0] < counts[1] or \
            counts[1] > 0xffffffff:
        parser.error('--counts must be LO,HI with 0 < LO < HI < 2**32')
    command = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:]
    print('command: ' + shlex.join(command))
    result = measure(args.pkgdir, target, counts, args.repeat, raw=print)
    result['command'] = command
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
