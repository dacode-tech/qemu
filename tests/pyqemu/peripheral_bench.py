#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The D4 callback-cost baseline of Python peripherals (U30, U233).
#
# Drives MMIO callbacks on the real built extension and reports raw
# timings and per-callback slopes.  The measurements are:
#
# - vcpu-python: a guest loop performs N reads of a Python peripheral on
#   the vCPU thread; each callback enters the noexcept-with-gil
#   trampoline on a thread that has no Python thread state, creates and
#   destroys one (PyThreadState, U233), takes the BQL check and the
#   thread-local callback-depth pair (U29), builds Attrs and calls the
#   Python read().
# - vcpu-c: the same guest loop reads a stock PL011 register instead, so
#   the guest instructions, TCG and the MMIO core cancel against
#   vcpu-python.
# - main: the same Python and PL011 reads from the Python thread that
#   built the machine, which already holds the GIL; the trampoline
#   re-enters the existing thread state instead of creating one.
#
# Two access counts give a slope that cancels the machine's fixed
# start/stop cost.  The difference of the vCPU slopes over the C slopes
# is the added Python boundary cost on the vCPU thread; the difference
# of the main-thread slopes over the C slopes is the same cost with the
# GIL already held; their difference estimates the per-callback
# PyThreadState creation/destruction cost.  This is a standalone
# measurement, not a timing-sensitive pytest gate.
#
# Run with the build's pyvenv and PYQEMU_PKGDIR (as for
# test_peripheral.py), e.g.:
#
#   PYQEMU_PKGDIR=<build>/pyqemu \
#       <build>/pyvenv/bin/python3 tests/pyqemu/peripheral_bench.py
#
# On an ASan/UBSan build, pass the same LD_PRELOAD/ASAN_OPTIONS/
# UBSAN_OPTIONS environment as tests/pyqemu/meson.build.
#
# Options: --pkgdir, --module, --target, --counts LO,HI (default
# 2000,12000), --repeat N (default 1).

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

CHILD = r'''
import json, struct, sys, threading, time
from pyqemu.board import (AccessSize, Device, Machine, MMIORegion,
                          Peripheral)

target = TARGET
mode = MODE
counts = [int(x) for x in COUNTS.split(',')]
CPU_TYPE = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_HVC = 2
BASE = 0x4000_0000
UART_BASE = 0x4000_1000
out = {}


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


class Bench(Peripheral):
    REGIONS = (MMIORegion('regs', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.reads = 0
        self.thread = None

    def reset(self, kind):
        self.reads = 0
        self.thread = None

    def read(self, region, offset, size, attrs):
        self.reads += 1
        if self.reads == 1:
            self.thread = threading.get_ident()
        return self.reads


held = {}


def add_uart(m):
    clk = m.clock('sysclk', 25_000_000)
    uart = Device('pl011', **{'migrate-clk': False})
    uart.clock_in('clk').connect(clk)
    m.attach(uart, name='uart0')
    uart.mmio[0].map(UART_BASE)


if mode in ('vcpu-python', 'vcpu-c'):
    n = counts[0]
    addr = BASE if mode == 'vcpu-python' else UART_BASE + 0xfe0

    def build(m):
        m.add_cpu(CPU_TYPE, **{'psci-conduit': PSCI_CONDUIT_HVC})
        m.add_ram('sram', 0, 0x1_0000)
        m.memory.write(0, loop_program(addr, n))
        if mode == 'vcpu-python':
            held['bench'] = Bench()
            m.add_peripheral(held['bench'], name='bench0', base=BASE)
        else:
            add_uart(m)

    main_thread = threading.get_ident()
    m = Machine.local(target, build)
    t0 = time.perf_counter_ns()
    status = m.run()
    elapsed = time.perf_counter_ns() - t0
    out.update(mode=mode, count=n, status=status, elapsed_ns=elapsed,
               main_thread=main_thread)
    if mode == 'vcpu-python':
        bench = held['bench']
        out['callbacks'] = bench.reads
        out['callback_thread'] = bench.thread
        out['vcpu_thread'] = (bench.thread is not None and
                              bench.thread != main_thread)
        if status != 0 or bench.reads != n or not out['vcpu_thread']:
            raise SystemExit(f'vcpu-python check failed: {out}')
    elif status != 0:
        raise SystemExit(f'vcpu-c guest failed: status {status}')
    m.close()
else:
    def build(m):
        m.add_cpu(CPU_TYPE)
        held['bench'] = Bench()
        m.add_peripheral(held['bench'], name='bench0', base=BASE)
        add_uart(m)

    m = Machine.local(target, build)
    read = m.memory.read
    warm = 100
    for _ in range(warm):
        read(BASE, 4)
        read(UART_BASE + 0xfe0, 4)

    def run_loop(addr):
        result = []
        for n in counts:
            t0 = time.perf_counter_ns()
            for _ in range(n):
                read(addr, 4)
            result.append(time.perf_counter_ns() - t0)
        return result

    out['mode'] = 'main'
    out['main_thread'] = threading.get_ident()
    out['counts'] = counts
    out['py_ns'] = run_loop(BASE)
    out['c_ns'] = run_loop(UART_BASE + 0xfe0)
    out['callbacks'] = held['bench'].reads
    out['expected_callbacks'] = warm + sum(counts)
    if out['callbacks'] != out['expected_callbacks']:
        raise SystemExit(f'main callback count wrong: {out}')
    m.close()

print(json.dumps(out, sort_keys=True))
'''


def child_env(pkgdir):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([pkgdir, SRCROOT])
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
    data = json.loads(proc.stdout.splitlines()[-1])
    data['command'] = cmd
    return data


def slope(t1, t2, n1, n2):
    return (t2 - t1) / (n2 - n1)


def median(values):
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=os.environ.get('PYQEMU_PKGDIR'))
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('--target', default=None)
    parser.add_argument('--counts', default='2000,12000')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--child', choices=('vcpu-python', 'vcpu-c',
                                            'main'))
    args = parser.parse_args()
    target = args.target or args.module.split('_qemu_', 1)[-1]
    counts = [int(x) for x in args.counts.split(',')]
    if args.child:
        scope = {'TARGET': target, 'MODE': args.child,
                 'COUNTS': args.counts}
        exec(CHILD, scope)  # pylint: disable=exec-used
        return 0
    if not args.pkgdir:
        parser.error('--pkgdir or PYQEMU_PKGDIR is required')
    if len(counts) != 2 or not 0 < counts[0] < counts[1]:
        parser.error('--counts must be LO,HI with 0 < LO < HI')
    command = [sys.executable, os.path.abspath(__file__)] + sys.argv[1:]
    print('command: ' + shlex.join(command))
    runs = []
    summaries = []
    for rep in range(args.repeat):
        run = {'repeat': rep}
        for mode in ('vcpu-python', 'vcpu-c'):
            run[mode] = [
                run_child(args.pkgdir, target, mode, str(n))
                for n in counts]
        run['main'] = run_child(args.pkgdir, target, 'main',
                                f'{counts[0]},{counts[1]}')
        runs.append(run)
        vp = slope(run['vcpu-python'][0]['elapsed_ns'],
                   run['vcpu-python'][1]['elapsed_ns'],
                   counts[0], counts[1])
        vc = slope(run['vcpu-c'][0]['elapsed_ns'],
                   run['vcpu-c'][1]['elapsed_ns'],
                   counts[0], counts[1])
        main = run['main']
        mp = slope(main['py_ns'][0], main['py_ns'][1],
                   counts[0], counts[1])
        mc = slope(main['c_ns'][0], main['c_ns'][1],
                   counts[0], counts[1])
        summaries.append({
            'repeat': rep,
            'vcpu_python_ns_per_callback': vp,
            'vcpu_c_ns_per_callback': vc,
            'vcpu_python_extra_ns': vp - vc,
            'main_python_ns_per_callback': mp,
            'main_c_ns_per_callback': mc,
            'main_python_extra_ns': mp - mc,
            'pythreadstate_estimate_ns': (vp - vc) - (mp - mc),
        })
    for rep, run in enumerate(runs):
        print(f'RAW repeat={rep} vcpu-python '
              f'{json.dumps(run["vcpu-python"], sort_keys=True)}')
        print(f'RAW repeat={rep} vcpu-c '
              f'{json.dumps(run["vcpu-c"], sort_keys=True)}')
        print(f'RAW repeat={rep} main '
              f'{json.dumps(run["main"], sort_keys=True)}')
    keys = [k for k in summaries[0] if k != 'repeat']
    result = {
        'command': command,
        'counts': counts,
        'repeat': args.repeat,
        'runs': summaries,
        'median': {k: median([s[k] for s in summaries]) for k in keys},
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
