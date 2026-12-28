#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The high-level Machine, CPU and Memory of pyqemu.board (U17), without
# pytest: the meson "pyqemu" suite runs this script; the fuller pytest
# suite is tests/pyqemu/test_highlevel.py.
#
# Every scenario runs in a fresh child process that imports
# pyqemu.board, builds one machine with Machine.local() and reports
# JSON, pinned here:
#
# - verify: U17's stored verify.  Create a machine (one CPU, RAM),
#   read the PC, set it, reset the machine and read it again, then
#   close() (qemu_cleanup()) and end the process.
# - cpu-failure: build catches the RealizeError (a QEMUError, U19) of
#   a CPU whose realize fails and carries on; the construction still fails with
#   ConstructionError (D26), and the process exits normally.
# - props: a machine property outside the allowlist (dumpdtb, which
#   would exit the process at machine-done) is refused before QEMU is
#   called (D27), and an allowlisted one is written and read back.
# - reset-registers (D69): CPU.set_reset_registers() and CPU.register()
#   on two CPUs: the Python type/range checks, the C refusals (a value
#   wider than the register, a register the CPU does not have, one the
#   gdb stub reads but does not write), replace-on-second-call, pc=None,
#   and the values written again by every system reset after the CPU's
#   own reset (a reset clears r0-r12, so a non-zero value after it was
#   re-applied).  Arm gdb numbers: r0-r15 are 0-15, the CPSR 25.
#
# The extension is never imported in this process.  Under --enable-asan
# or --enable-ubsan, meson passes the sanitizer environment; a
# sanitizer report on stderr fails the test.
#
# Usage: highlevel.py --pkgdir <build>/pyqemu --srcdir <source root>
#                     --target <TARGET_NAME> --cpu <CPU type>
#                     --bad-cpu-prop <name>=<bool>

import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import json, sys
from pyqemu.board import Machine
target, scenario, cpu_type, bad_name, bad_value = sys.argv[1:6]
bad_value = bad_value == 'true'
out = {'scenario': scenario}


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return type(e).__name__
    return 'ok'


def build(m):
    m.add_cpu(cpu_type)
    m.add_ram('sram', 0, 0x10_0000)


def caught_failure(m):
    try:
        m.add_cpu(cpu_type, **{bad_name: bad_value})
    except Exception as e:
        out['caught'] = type(e).__name__
    build(m)


if scenario == 'verify':
    m = Machine.local(target, build)
    cpu = m.cpus[0]
    out['pc'] = cpu.pc
    cpu.pc = 0x1000
    out['pc_set'] = cpu.pc
    m.reset()
    out['pc_reset'] = cpu.pc
    m.close()
    out['phase'] = m.phase
elif scenario == 'cpu-failure':
    try:
        Machine.local(target, caught_failure)
        out['result'] = 'ok'
    except Exception as e:
        out['result'] = [type(e).__name__, type(e.__cause__).__name__]
elif scenario == 'reset-registers':
    def regs_build(m):
        c0 = m.add_cpu(cpu_type)
        c1 = m.add_cpu(cpu_type)
        m.add_ram('sram', 0, 0x10000)
        s = c0.set_reset_registers
        out['checks'] = [
            outcome(s, {'0': 1}), outcome(s, {0: 1.0}), outcome(s, {0: True}),
            outcome(s, {True: 0}), outcome(s, {-1: 0}),
            outcome(s, {1 << 31: 0}), outcome(s, {0: -1}),
            outcome(s, {0: 1 << 64}), outcome(s, {}, pc='x'),
            outcome(s, {}, pc=True), outcome(s, {}, pc=-1),
            outcome(s, {}, pc=1 << 64), outcome(s, 5),
            # C: 4-byte r0, a register number the CPU does not have
            outcome(s, {0: 1 << 32}), outcome(s, {1 << 20: 0})]
        # a register the gdb stub reads but does not write (the Arm
        # system register feature) is refused by the write probe
        out['unwritable'] = None
        for n in range(26, 4096):
            try:
                c1.register(n)
            except Exception:
                continue
            try:
                c1.set_reset_registers({n: c1.register(n)})
            except Exception as e:
                if 'not writable' in str(e):
                    out['unwritable'] = type(e).__name__
                    break
        s({3: 0x33, 4: 0x44}, pc=0x8000)
        # replaces the first call: r3/r4 and the PC are no longer set
        s({5: 0x55, 6: 0x66})
        c1.set_reset_registers({7: 0x77, 15: 0x100}, pc=0x9000)

    m = Machine.local(target, regs_build, cpus=2)
    c0, c1 = m.cpus

    def state():
        return [[c0.register(n) for n in (3, 4, 5, 6)] + [c0.pc],
                [c1.register(7), c1.pc, c1.register(15)]]

    out['ready'] = state()
    c0.pc = 0x1234
    c1.pc = 0x1234
    m.reset()
    out['reset'] = state()
    out['register'] = [outcome(c0.register, -1),
                       outcome(c0.register, 1 << 40),
                       outcome(c0.register, 1 << 20),
                       outcome(c0.register, True),
                       outcome(c0.register, '0')]
    out['outside'] = outcome(c0.set_reset_registers, {0: 0})
    m.close()
elif scenario == 'props':
    out['dumpdtb'] = outcome(Machine.local, target, build,
                             props={'dumpdtb': 'x.dtb'})
    m = Machine.local(target, build, props={'mem-merge': False})
    out['mem-merge'] = m.props['mem-merge']
    m.close()
out['second_machine'] = outcome(Machine.local, target, build)
print(json.dumps(out))
'''

EXPECTED = {
    'verify': {'pc': 0, 'pc_set': 0x1000, 'pc_reset': 0, 'phase': 'closed'},
    'cpu-failure': {'caught': 'RealizeError',
                    'result': ['ConstructionError', 'RealizeError']},
    'props': {'dumpdtb': 'ValueError', 'mem-merge': False},
    'reset-registers': {
        'checks': (['TypeError'] * 4 + ['ValueError'] * 4 +
                   ['TypeError'] * 2 + ['ValueError'] * 2 +
                   ['TypeError', 'QEMUError', 'QEMUError']),
        'unwritable': 'QEMUError',
        # c0: pc=None leaves the reset PC (0); c1: the PC set last wins
        'ready': [[0, 0, 0x55, 0x66, 0], [0x77, 0x9000, 0x9000]],
        'reset': [[0, 0, 0x55, 0x66, 0], [0x77, 0x9000, 0x9000]],
        'register': ['ValueError', 'ValueError', 'QEMUError', 'TypeError',
                     'TypeError'],
        'outside': 'RuntimeError',
    },
}

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def run(args, scenario):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([args.pkgdir, args.srcdir])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    name, value = args.bad_cpu_prop.split('=', 1)
    proc = subprocess.run([sys.executable, '-c', CHILD, args.target,
                           scenario, args.cpu, name, value],
                          env=env, cwd=args.pkgdir, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=120)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return [f'{scenario}: child exited with {proc.returncode}']
    result = json.loads(proc.stdout.splitlines()[-1])
    print(json.dumps(result, indent=2, sort_keys=True))
    failed = []
    if any(r in proc.stderr for r in SANITIZER_REPORTS):
        failed.append(f'{scenario}: a sanitizer reported an error')
    want = dict(EXPECTED[scenario], scenario=scenario,
                second_machine='RuntimeError')
    for key in sorted(set(want) | set(result)):
        if result.get(key) != want.get(key):
            failed.append(f'{scenario}: {key} is {result.get(key)!r}, '
                          f'expected {want.get(key)!r}')
    return failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', required=True)
    parser.add_argument('--srcdir', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--cpu', required=True)
    parser.add_argument('--bad-cpu-prop', required=True)
    args = parser.parse_args()

    failed = []
    for scenario in EXPECTED:
        failed += run(args, scenario)
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
