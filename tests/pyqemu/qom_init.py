#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# QOM module init of one extension qemu._qemu_<target> (D23).
#
# The extension links the shared core libpyqemu-core.so and its own
# per-target objects.  A fresh child process imports exactly one
# extension and runs its qom_init(), which registers every QOM type of
# the core and the extension.  A type registered twice, for example an
# object linked into both the core and the extension, aborts the child
# in qom/object.c type_new ("Registering `...' which already exists").
# The check passes if the child exits normally, nothing reports a
# duplicate, and the number of machine classes is the expected one for
# the target.
#
# Usage: qom_init.py --pkgdir <build>/pyqemu --module qemu._qemu_<target>
#                    --target <TARGET_NAME> --machines N

import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import importlib, json, sys
m = importlib.import_module(sys.argv[1])
before = len(m.machine_classes())
m.qom_init()
machines = m.machine_classes()
print(json.dumps({'target': m.TARGET, 'before': before,
                  'machines': machines}))
'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', required=True)
    parser.add_argument('--module', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--machines', type=int, required=True)
    args = parser.parse_args()

    env = dict(os.environ)
    env['PYTHONPATH'] = args.pkgdir
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, args.module],
                          env=env, cwd=args.pkgdir, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        print(f'FAIL: child exited with {proc.returncode}')
        return 1
    result = json.loads(proc.stdout.splitlines()[-1])
    machines = result['machines']
    print(json.dumps({'target': result['target'],
                      'before': result['before'],
                      'machine_classes': len(machines)}, sort_keys=True))

    checks = [
        ('which already exists' not in proc.stderr,
         'a QOM type was registered twice'),
        (result['target'] == args.target,
         f'{args.module} selected target {result["target"]}'),
        (result['before'] == 0,
         f'{result["before"]} machine classes before qom_init()'),
        (len(machines) == len(set(machines)),
         'a machine class name is listed twice'),
        (len(machines) == args.machines,
         f'{len(machines)} machine classes, expected {args.machines}'),
    ]
    failed = [msg for ok, msg in checks if not ok]
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
