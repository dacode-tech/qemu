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
