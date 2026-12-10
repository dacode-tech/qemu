#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# QOM object lifecycle of one extension qemu._qemu_<target> (U13).
#
# A fresh child process imports exactly one extension, runs qom_init()
# and then, without qemu_init(), the BQL or a machine:
#
# - creates a machine QOM object with object_new() on the newest
#   versioned machine class "<prefix>-X.Y-machine" (not a running
#   machine: machine_run_board_init() never runs), reads its properties,
#   takes and drops a second reference, and releases it with
#   object_unref();
# - checks that the ownership and error rules hold: a released or empty
#   handle (ClassHandle/ObjectHandle made by __new__ or a subclass)
#   raises, an abstract, unknown or user-creatable type raises, a missing
#   property is a QEMUError, a link target outside the QOM tree is
#   refused, and the calls that need the BQL or a machine (devices,
#   realize, MMIO, IRQ and clock wiring) raise instead of asserting.
#
# The child reports what it saw as JSON; the checks are made here.  The
# extension is never imported in this process.  Under --enable-asan or
# --enable-ubsan, meson passes the sanitizer environment (the runtime
# preload, halt on error); a sanitizer report on stderr fails the test.
#
# Usage: qom_object.py --pkgdir <build>/pyqemu --module qemu._qemu_<target>
#                      --target <TARGET_NAME> --machine <prefix>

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


def outcome(fn, *args):
    try:
        fn(*args)
    except Exception as e:
        return type(e).__name__
    return 'ok'


m.qom_init()
pattern = re.compile(re.escape(prefix) + r'-(\d+)\.(\d+)-machine$')
versions = [(tuple(map(int, mo.groups())), name)
            for name in m.machine_classes()
            for mo in [pattern.match(name)] if mo]
typename = max(versions)[1]
out['typename'] = typename

abstract = m.object_class_by_name(prefix + '-machine')
out['abstract'] = m.object_class_is_abstract(abstract)
out['abstract_is_machine'] = (
    m.object_class_dynamic_cast(abstract, 'machine') is not None)
out['unknown_class'] = m.object_class_by_name('no-such-type') is None

mach = m.object_new(typename)
out['created'] = m.object_get_typename(mach)
out['class'] = m.object_class_get_name(m.object_get_class(mach))
out['is_machine'] = (
    m.object_class_dynamic_cast(m.object_get_class(mach), 'machine')
    is not None)
out['ref_new'] = m._refcount(mach)
out['kernel'] = m.object_property_get_str(mach, 'kernel')
out['highmem'] = m.object_property_get_bool(mach, 'highmem')
out['secure'] = m.object_property_get_bool(mach, 'secure')

second = m.object_ref(mach)
out['ref_second'] = m._refcount(mach)
m.object_unref(second)
out['ref_after_second'] = m._refcount(mach)
out['second_released'] = second.released

out['errors'] = {
    'missing_property': outcome(m.object_property_get_str, mach, 'nope'),
    'missing_link': outcome(m.object_property_set_link, mach, 'nope', None),
    'abstract_new': outcome(m.object_new, prefix + '-machine'),
    'unknown_new': outcome(m.object_new, 'no-such-type'),
    'handle_ctor': outcome(m.ObjectHandle),
    'device_object_new': outcome(m.object_new, 'pl011'),
    'qdev_new': outcome(m.qdev_new, 'pl011'),
    'qdev_prop_set_uint32': outcome(m.qdev_prop_set_uint32, mach, 'x', 1),
    'qdev_realize': outcome(m.qdev_realize, mach),
    'qdev_unrealize': outcome(m.qdev_unrealize, mach),
    'qdev_get_gpio_in': outcome(m.qdev_get_gpio_in, mach, 0),
    'qdev_get_clock_out': outcome(m.qdev_get_clock_out, mach, 'clk'),
    'qdev_connect_clock_in': outcome(m.qdev_connect_clock_in, mach, 'clk',
                                     mach),
    'sysbus_get_default': outcome(m.sysbus_get_default),
    'sysbus_mmio_map': outcome(m.sysbus_mmio_map, mach, 0, 0x1000),
    'sysbus_connect_irq': outcome(m.sysbus_connect_irq, mach, 0, None),
    'create_unimplemented_device': outcome(m.create_unimplemented_device,
                                           'unimp', 0x1000, 0x1000),
}

# ClassHandle() raises; __new__ and a Python subclass bypass that and
# hold no class: every accessor must raise, not dereference NULL.
class SubClassHandle(m.ClassHandle):
    def __init__(self):
        pass


empty = {'new': m.ClassHandle.__new__(m.ClassHandle),
         'subclass': SubClassHandle()}
out['empty_class'] = {
    kind: {
        'repr': repr(h),
        'get_name': outcome(m.object_class_get_name, h),
        'is_abstract': outcome(m.object_class_is_abstract, h),
        'dynamic_cast': outcome(m.object_class_dynamic_cast, h, 'machine'),
    }
    for kind, h in empty.items()
}
out['errors']['class_ctor'] = outcome(m.ClassHandle)
out['errors']['empty_object'] = outcome(
    m.object_get_typename, m.ObjectHandle.__new__(m.ObjectHandle))
out['errors']['user_creatable_new'] = outcome(m.object_new,
                                              'memory-backend-ram')
out['errors']['link_outside_tree'] = outcome(m.object_property_set_link,
                                             mach, 'nope', mach)

m.object_unref(mach)
out['released'] = mach.released
out['errors']['double_unref'] = outcome(m.object_unref, mach)
out['errors']['use_after_unref'] = outcome(m.object_get_typename, mach)
print(json.dumps(out))
'''

EXPECTED_ERRORS = {
    'missing_property': 'QEMUError',
    'missing_link': 'QEMUError',
    'abstract_new': 'TypeError',
    'unknown_new': 'KeyError',
    'handle_ctor': 'TypeError',
    'class_ctor': 'TypeError',
    'empty_object': 'ValueError',
    'user_creatable_new': 'RuntimeError',
    'link_outside_tree': 'ValueError',
    'device_object_new': 'RuntimeError',
    'qdev_new': 'RuntimeError',
    'qdev_prop_set_uint32': 'RuntimeError',
    'qdev_realize': 'RuntimeError',
    'qdev_unrealize': 'RuntimeError',
    'qdev_get_gpio_in': 'RuntimeError',
    'qdev_get_clock_out': 'RuntimeError',
    'qdev_connect_clock_in': 'RuntimeError',
    'sysbus_get_default': 'RuntimeError',
    'sysbus_mmio_map': 'RuntimeError',
    'sysbus_connect_irq': 'RuntimeError',
    'create_unimplemented_device': 'RuntimeError',
    'double_unref': 'ValueError',
    'use_after_unref': 'ValueError',
}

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
        (typename.startswith(args.machine + '-'),
         f'machine class {typename}'),
        (result['abstract'] and result['abstract_is_machine'],
         f'{args.machine}-machine is not an abstract machine class'),
        (result['unknown_class'], 'an unknown type has a class'),
        (result['created'] == typename and result['class'] == typename,
         f'object_new({typename}) made {result["created"]}'),
        (result['is_machine'], f'{typename} is not a machine'),
        (result['ref_new'] == 1,
         f'{result["ref_new"]} references after object_new()'),
        # MachineState.kernel_filename is NULL: the string visitor
        # reads it as the empty string
        (result['kernel'] == '', f'kernel is {result["kernel"]!r}'),
        (result['highmem'] is True, f'highmem is {result["highmem"]}'),
        (result['secure'] is False, f'secure is {result["secure"]}'),
        (result['ref_second'] == 2 and result['ref_after_second'] == 1,
         f'object_ref/unref counts {result["ref_second"]}, '
         f'{result["ref_after_second"]}'),
        (result['second_released'] and result['released'],
         'a handle is not released after object_unref()'),
    ]
    empty = {'repr': '<ClassHandle empty>', 'get_name': 'ValueError',
             'is_abstract': 'ValueError', 'dynamic_cast': 'ValueError'}
    for kind in ('new', 'subclass'):
        got = result['empty_class'].get(kind)
        checks.append((got == empty,
                       f'empty ClassHandle ({kind}): {got}, expected {empty}'))
    for name, want in EXPECTED_ERRORS.items():
        got = result['errors'].get(name)
        checks.append((got == want, f'{name}: {got}, expected {want}'))
    failed = [msg for ok, msg in checks if not ok]
    for msg in failed:
        print(f'FAIL: {msg}')
    print('FAIL' if failed else 'PASS')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
