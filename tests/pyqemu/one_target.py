#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# One target per process (D23): the extensions qemu._qemu_<target> share
# libpyqemu-core.so, and the first one imported selects its target in
# the process.  A child process imports --first, then --second; the
# second import must raise ImportError naming the selected target.  The
# first extension's target is read before the second import: after the
# failed import the process is poisoned (the second extension's
# constructors have run), so the child only reports the error and exits
# without touching QEMU again.
#
# Usage: one_target.py --pkgdir <build>/pyqemu --first qemu._qemu_<a>
#                      --first-target <a> --second qemu._qemu_<b>

import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import importlib, json, os, sys
first = importlib.import_module(sys.argv[1])
target = first.smoke()['target']
try:
    importlib.import_module(sys.argv[2])
    error = None
except ImportError as e:
    error = str(e)
# poisoned: no QEMU call after this point
print(json.dumps({'error': error, 'target': target}), flush=True)
os._exit(0)
'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', required=True)
    parser.add_argument('--first', required=True)
    parser.add_argument('--first-target', required=True)
    parser.add_argument('--second', required=True)
    args = parser.parse_args()

    env = dict(os.environ)
    env['PYTHONPATH'] = args.pkgdir
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, args.first,
                           args.second],
                          env=env, cwd=args.pkgdir, check=False,
                          stdout=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        print(f'FAIL: child exited with {proc.returncode}')
        return 1
    result = json.loads(proc.stdout.splitlines()[-1])
    print(json.dumps(result, indent=2, sort_keys=True))

    want = f'target {args.first_target} is already selected'
    checks = [
        (result['error'] is not None and want in result['error'],
         f'importing {args.second} did not fail with "{want}"'),
        (result['target'] == args.first_target,
         f'{args.first} reported target {result["target"]} before the '
         'second import'),
    ]
    failed = [msg for ok, msg in checks if not ok]
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
