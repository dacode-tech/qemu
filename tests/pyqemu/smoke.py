#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Smoke test of the Python extension qemu._qemu_<target>.
#
# The extension runs QEMU's constructors when it is loaded, so it is
# imported in a child process, never in this one.  The child runs with
# PYTHONPATH=<build>/pyqemu:<src>/python and checks the import contract:
#
# - qemu is a namespace package (no __init__.py in either directory),
#   so <build>/pyqemu/qemu and <src>/python/qemu are both portions of it
#   and neither shadows the other;
# - qemu._qemu_<target> is the built extension;
# - qemu.machine is the source tree's python/qemu/machine.
#
# It then runs smoke(), which also reports the target that the import
# selected in the process.
#
# Usage: smoke.py --pkgdir <build>/pyqemu --srcdir <src>/python
#                 --module qemu._qemu_<target> --target <TARGET_NAME>
#                 --expect <extension .so>

import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import importlib, json, os, sys
import qemu
import qemu.machine
m = importlib.import_module(sys.argv[1])
print(json.dumps({'namespace': getattr(qemu, '__file__', None) is None,
                  'path': [os.path.realpath(p) for p in qemu.__path__],
                  'file': os.path.realpath(m.__file__),
                  'machine': os.path.realpath(qemu.machine.__file__),
                  'smoke': m.smoke()}))
'''


def expected(target):
    return {
        'target': target,
        'error': 'pyqemu smoke',
        'sorted': [1, 2, 3],
        # No QOM module init runs in the extension yet: only the types
        # that qom/object.c registers from its constructor and the
        # target-info types that the import registers exist.
        'qom_types': ['interface', 'object', 'target-info',
                      'target-info-' + target],
        'machine_classes': 0,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', required=True)
    parser.add_argument('--srcdir', required=True)
    parser.add_argument('--module', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--expect', required=True)
    args = parser.parse_args()

    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([args.pkgdir, args.srcdir])
    # do not write __pycache__ into the source tree's python/qemu
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, args.module],
                          env=env, cwd=args.pkgdir, check=False,
                          stdout=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        print(f'FAIL: child exited with {proc.returncode}')
        return 1
    result = json.loads(proc.stdout.splitlines()[-1])
    print(json.dumps(result, indent=2, sort_keys=True))

    want = expected(args.target)
    pkgdir = os.path.realpath(os.path.join(args.pkgdir, 'qemu'))
    srcdir = os.path.realpath(os.path.join(args.srcdir, 'qemu'))
    machine = os.path.join(srcdir, 'machine', '__init__.py')
    checks = [
        (result['namespace'], 'qemu is not a namespace package'),
        (pkgdir in result['path'], f'{pkgdir} not in qemu.__path__'),
        (srcdir in result['path'], f'{srcdir} not in qemu.__path__'),
        (result['file'] == os.path.realpath(args.expect),
         f'{args.module} loaded from {result["file"]}'),
        (result['machine'] == machine,
         f'qemu.machine loaded from {result["machine"]}'),
        (result['smoke'] == want,
         f'smoke() returned {result["smoke"]}, expected {want}'),
    ]
    failed = [msg for ok, msg in checks if not ok]
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
