#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The pyqemu-board machine and its construction hook (D20, M1; U16).
#
# Every scenario runs in a fresh child process that imports exactly one
# extension qemu._qemu_<target> and drives the private construction
# driver _Construction: qemu_init() with -M pyqemu-board -preconfig,
# the hook registered on the machine instance, qmp_x_exit_preconfig(),
# the hook's error taken, close() with qemu_cleanup().  The scenarios:
#
# - noop: the build callable only looks around (phase, BQL-guarded
#   calls) and returns; the machine reaches machine-ready.
# - raise: the build callable raises ValueError; construct() raises
#   ConstructionError whose __cause__ is the ValueError, and the
#   partial machine still reaches machine-ready.
# - raise-parented: the build callable parents an unrealized device
#   under the machine, then raises SystemExit (a BaseException, not an
#   Exception); the trampoline unparents the device, without which
#   machine-ready aborts on the unrealized device.
# - unrealized: the build callable parents an unrealized device and
#   returns; the hook fails like a raising one (cause RuntimeError) and
#   unparents the device, instead of the abort at machine-ready.
#
# In each, a second __init__() of the construction, a second construct()
# and a second construction in the process raise RuntimeError.
# The child reports what it saw as JSON, pinned here.  The extension is
# never imported in this process.  Under --enable-asan or
# --enable-ubsan, meson passes the sanitizer environment (the runtime
# preload, halt on error, no leak check: the machine is never freed); a
# sanitizer report on stderr fails the test.
#
# Usage: m1_hook.py --pkgdir <build>/pyqemu --module qemu._qemu_<target>
#                   --target <TARGET_NAME> --datadir <build>/pc-bios
#                   --device <unrealized sysbus device type>

import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import importlib, json, sys
m = importlib.import_module(sys.argv[1])
scenario, datadir, devtype = sys.argv[2:5]
out = {'scenario': scenario, 'target': m.TARGET}


def outcome(fn, *args):
    try:
        fn(*args)
    except BaseException as e:
        return type(e).__name__
    return 'ok'


def build(c):
    machine = c.machine
    out['hook'] = {
        'phase': m._machine_phase(),
        'state': c.state,
        'machine': m.object_get_typename(machine),
        'is_construction': type(c).__name__,
    }
    # needs the BQL and a created machine (U13 guards)
    bus = m.sysbus_get_default()
    out['hook']['sysbus'] = m.object_get_typename(bus)
    m.object_unref(bus)
    # .machine is a handle of its own: releasing it leaves the
    # construction's reference
    m.object_unref(machine)
    out['hook']['machine_released'] = machine.released
    out['hook']['reinit'] = outcome(c.__init__, build, datadir)
    if scenario == 'raise':
        raise ValueError('build failed')
    if scenario == 'raise-parented':
        dev = m.qdev_new(devtype)
        c._add_child('pyqemu-test-dev', dev)
        out['hook']['parented'] = m._refcount(dev)
        raise SystemExit(3)
    if scenario == 'unrealized':
        dev = m.qdev_new(devtype)
        c._add_child('pyqemu-test-dev', dev)
        out['hook']['parented'] = m._refcount(dev)


out['phase_before'] = m._machine_phase()
c = m._Construction(build, datadir)
out['argv'] = c.argv[1:]
out['state_new'] = c.state
try:
    c.construct()
    out['result'] = 'ok'
except m.ConstructionError as e:
    out['result'] = {
        'type': type(e).__name__,
        'is_qemu_error': isinstance(e, m.QEMUError),
        'message': str(e),
        'cause': type(e.__cause__).__name__,
        'cause_is_saved': e.__cause__ is c.exception,
    }
out['phase_after'] = m._machine_phase()
out['state_after'] = c.state
machine = c.machine
out['machine_after'] = m.object_get_typename(machine)
out['add_child_after'] = outcome(c._add_child, 'x', machine)
m.object_unref(machine)
out['reinit_after'] = outcome(c.__init__, build, datadir)
out['construct_again'] = outcome(c.construct)
c.close()
out['state_closed'] = c.state
out['machine_closed'] = c.machine
c.close()
out['second_machine'] = outcome(m._Construction(build, datadir).construct)
print(json.dumps(out))
'''

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def expected(scenario, target, datadir, device):
    hook = {
        'phase': 'late-backends-created',
        'state': 'hook',
        'machine': 'pyqemu-board-machine',
        'is_construction': '_Construction',
        'sysbus': 'System',
        'machine_released': True,
        'reinit': 'RuntimeError',
    }
    result = 'ok'
    state = 'built'
    if scenario == 'raise':
        result = {
            'type': 'ConstructionError',
            'is_qemu_error': True,
            'message': 'the pyqemu-board construction hook raised '
                       'ValueError: build failed',
            'cause': 'ValueError',
            'cause_is_saved': True,
        }
        state = 'failed'
    elif scenario == 'raise-parented':
        # the creation reference, the QOM child property, the
        # construction's own reference
        hook['parented'] = 3
        result = {
            'type': 'ConstructionError',
            'is_qemu_error': True,
            'message': 'the pyqemu-board construction hook raised '
                       'SystemExit: 3',
            'cause': 'SystemExit',
            'cause_is_saved': True,
        }
        state = 'failed'
    elif scenario == 'unrealized':
        hook['parented'] = 3
        result = {
            'type': 'ConstructionError',
            'is_qemu_error': True,
            'message': 'the pyqemu-board construction hook failed: '
                       'RuntimeError: build returned with unrealized '
                       'devices in the QOM tree: pyqemu-test-dev '
                       f'({device})',
            'cause': 'RuntimeError',
            'cause_is_saved': True,
        }
        state = 'failed'
    return {
        'scenario': scenario,
        'target': target,
        'phase_before': 'no-machine',
        'argv': ['-M', 'pyqemu-board', '-preconfig', '-S', '-nodefaults',
                 '-display', 'none', '-L', os.path.abspath(datadir)],
        'state_new': 'new',
        'hook': hook,
        'result': result,
        'phase_after': 'machine-ready',
        'state_after': state,
        'machine_after': 'pyqemu-board-machine',
        'reinit_after': 'RuntimeError',
        'machine_closed': None,
        'add_child_after': 'RuntimeError',
        'construct_again': 'RuntimeError',
        'state_closed': 'closed',
        'second_machine': 'RuntimeError',
    }


def run(args, scenario):
    env = dict(os.environ)
    env['PYTHONPATH'] = args.pkgdir
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, args.module,
                           scenario, args.datadir, args.device],
                          env=env, cwd=args.pkgdir, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return [f'{scenario}: child exited with {proc.returncode}']
    result = json.loads(proc.stdout.splitlines()[-1])
    print(json.dumps(result, indent=2, sort_keys=True))
    failed = []
    if any(r in proc.stderr for r in SANITIZER_REPORTS):
        failed.append(f'{scenario}: a sanitizer reported an error')
    want = expected(scenario, args.target, args.datadir, args.device)
    for key in sorted(set(want) | set(result)):
        if result.get(key) != want.get(key):
            failed.append(f'{scenario}: {key} is {result.get(key)!r}, '
                          f'expected {want.get(key)!r}')
    return failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', required=True)
    parser.add_argument('--module', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--datadir', required=True)
    parser.add_argument('--device', required=True)
    args = parser.parse_args()

    failed = []
    for scenario in ('noop', 'raise', 'raise-parented', 'unrealized'):
        failed += run(args, scenario)
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
