#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The qemu-old prototype scenario (python/pyqemu/test.py), ported to
# the low-level extension qemu._qemu_<target> (U14).
#
# The prototype created objects of a type that does not exist and did
# not check the result.  This port keeps its intended shape -- QOM
# module init, type lookup, object creation, a second reference,
# property reads and release -- and makes every step assert what it
# saw.  The prototype's SIGABRT handler is not ported: the scenario
# runs in a fresh child process, so a QEMU abort is the child's exit
# status, as in the other extension tests.
#
# The child reports what it saw as JSON; the expected output is checked
# here.  The extension is never imported in this process.  Under
# --enable-asan or --enable-ubsan, meson passes the sanitizer
# environment (the runtime preload, halt on error); a sanitizer report
# on stderr fails the test.
#
# Usage: prototype.py --pkgdir <build>/pyqemu --module qemu._qemu_<target>
#                     --target <TARGET_NAME> --machine <prefix>

import argparse
import json
import os
import subprocess
import sys

CHILD = r'''
import importlib, json, re, sys
m = importlib.import_module(sys.argv[1])
prefix = sys.argv[2]
out = {}

m.qom_init()
out['target'] = m.TARGET
machines = m.machine_classes()
out['machine_classes'] = len(machines)

pattern = re.compile(re.escape(prefix) + r'-(\d+)\.(\d+)-machine$')
versions = [(tuple(map(int, mo.groups())), name)
            for name in machines
            for mo in [pattern.match(name)] if mo]
typename = max(versions)[1]
out['typename'] = typename
out['has_class'] = m.object_class_by_name(typename) is not None

obj = m.object_new(typename)
out['created'] = m.object_get_typename(obj)
out['class'] = m.object_class_get_name(m.object_get_class(obj))
out['is_machine'] = (
    m.object_class_dynamic_cast(m.object_get_class(obj), 'machine')
    is not None)
out['ref_new'] = m._refcount(obj)

# The prototype's second object becomes a second reference: the
# low-level module has no parent/name arguments on object_new().
second = m.object_ref(obj)
out['ref_second'] = m._refcount(obj)

# The MachineState defaults of the arm virt family.  kernel_filename is
# NULL; the string visitor reads it as the empty string.
out['kernel'] = m.object_property_get_str(obj, 'kernel')
out['highmem'] = m.object_property_get_bool(obj, 'highmem')
out['secure'] = m.object_property_get_bool(obj, 'secure')

m.object_unref(second)
out['ref_after_second'] = m._refcount(obj)
out['second_released'] = second.released
m.object_unref(obj)
out['released'] = obj.released
print(json.dumps(out))
'''

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', required=True)
    parser.add_argument('--module', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--machine', required=True)
    args = parser.parse_args()

    env = dict(os.environ)
    env['PYTHONPATH'] = args.pkgdir
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, args.module,
                           args.machine],
                          env=env, cwd=args.pkgdir, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        print(f'FAIL: child exited with {proc.returncode}')
        return 1
    result = json.loads(proc.stdout.splitlines()[-1])
    print(json.dumps(result, indent=2, sort_keys=True))

    typename = result['typename']
    checks = [
        (not any(r in proc.stderr for r in SANITIZER_REPORTS),
         'a sanitizer reported an error'),
        (result['target'] == args.target,
         f'{args.module} selected target {result["target"]}'),
        (result['machine_classes'] > 0, 'no machine class'),
        (typename.startswith(args.machine + '-'),
         f'machine class {typename}'),
        (result['has_class'], f'{typename} has no class'),
        (result['created'] == typename and result['class'] == typename,
         f'object_new({typename}) made {result["created"]}'),
        (result['is_machine'], f'{typename} is not a machine'),
        (result['ref_new'] == 1,
         f'{result["ref_new"]} references after object_new()'),
        (result['ref_second'] == 2 and result['ref_after_second'] == 1,
         f'object_ref/unref counts {result["ref_second"]}, '
         f'{result["ref_after_second"]}'),
        (result['kernel'] == '', f'kernel is {result["kernel"]!r}'),
        (result['highmem'] is True, f'highmem is {result["highmem"]}'),
        (result['secure'] is False, f'secure is {result["secure"]}'),
        (result['second_released'] and result['released'],
         'a handle is not released after object_unref()'),
    ]
    failed = [msg for ok, msg in checks if not ok]
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
