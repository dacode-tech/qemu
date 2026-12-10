#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# pytest smoke suite for the low-level extension qemu._qemu_<target>
# (U15), with the U19 error classes and post-cleanup guard.
#
# The extension runs QEMU constructors when it is imported and selects
# its target in the process, so every scenario runs in a fresh child
# process and reports JSON; this process never imports the extension.
# The build tree is named by PYQEMU_PKGDIR (the <build>/pyqemu
# directory); PYQEMU_MODULE defaults to qemu._qemu_arm and
# PYQEMU_MACHINE to virt.  Use an interpreter that matches the
# extension's ABI, for example the build tree's pyvenv.
#
# Run from the source tree (a non-sanitizer build; on an ASan/UBSan
# build use the form below):
#   PYQEMU_PKGDIR=<build>/pyqemu \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_lowlevel.py
# Without PYQEMU_PKGDIR the suite skips: it cannot find the built
# extension.  Under --enable-asan/--enable-ubsan, preload the runtime and
# set the halt options as tests/pyqemu/meson.build does:
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_lowlevel.py

import json
import os
import subprocess
import sys

import pytest

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
MACHINE = os.environ.get('PYQEMU_MACHINE', 'virt')
TARGET = MODULE.split('_qemu_', 1)[-1]

pytestmark = pytest.mark.skipif(
    not PKGDIR, reason='PYQEMU_PKGDIR (the <build>/pyqemu directory) '
                       'is not set')

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

# The child's common preamble: import the one extension, then leave the
# body to fill `out` and print it as the last stdout line.
PREAMBLE = r'''
import importlib, json, re, sys
m = importlib.import_module(sys.argv[1])
prefix = sys.argv[2]
out = {}


def typename():
    pattern = re.compile(re.escape(prefix) + r'-(\d+)\.(\d+)-machine$')
    versions = [(tuple(map(int, mo.groups())), name)
                for name in m.machine_classes()
                for mo in [pattern.match(name)] if mo]
    return max(versions)[1]
'''


def run_child(body):
    env = dict(os.environ)
    env['PYTHONPATH'] = PKGDIR
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', PREAMBLE + body,
                           MODULE, MACHINE],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def test_import_and_qom_init():
    out = run_child('''
out['target'] = m.TARGET
out['before'] = len(m.machine_classes())
m.qom_init()
out['machines'] = len(m.machine_classes())
out['typename'] = typename()
print(json.dumps(out))
''')
    assert out['target'] == TARGET
    assert out['before'] == 0
    assert out['machines'] > 0
    assert out['typename'].startswith(MACHINE + '-')


def test_object_creation_and_teardown():
    out = run_child('''
m.qom_init()
name = typename()
out['typename'] = name
obj = m.object_new(name)
out['created'] = m.object_get_typename(obj)
out['class'] = m.object_class_get_name(m.object_get_class(obj))
out['ref_new'] = m._refcount(obj)
second = m.object_ref(obj)
out['ref_second'] = m._refcount(obj)
m.object_unref(second)
out['ref_after_second'] = m._refcount(obj)
out['second_released'] = second.released

# A failed property read must not disturb the handle or its reference.
out['missing_property'] = 'ok'
try:
    m.object_property_get_str(obj, 'nope')
except m.QEMUError:
    out['missing_property'] = 'QEMUError'
out['ref_after_error'] = m._refcount(obj)

m.object_unref(obj)
out['released'] = obj.released
for key, fn in (('double_unref', m.object_unref),
                ('use_after_unref', m.object_get_typename)):
    try:
        fn(obj)
    except ValueError:
        out[key] = 'ValueError'
    else:
        out[key] = 'ok'
print(json.dumps(out))
''')
    assert out['created'] == out['typename']
    assert out['class'] == out['typename']
    assert out['ref_new'] == 1
    assert out['ref_second'] == 2
    assert out['ref_after_second'] == 1
    assert out['second_released'] is True
    assert out['missing_property'] == 'QEMUError'
    assert out['ref_after_error'] == 1
    assert out['released'] is True
    assert out['double_unref'] == 'ValueError'
    assert out['use_after_unref'] == 'ValueError'


def test_machine_init_failure_path():
    out = run_child('''
m.qom_init()


def outcome(fn, *args):
    try:
        fn(*args)
    except Exception as e:
        return type(e).__name__
    return 'ok'


name = typename()
out['abstract_new'] = outcome(m.object_new, prefix + '-machine')
out['device_new'] = outcome(m.object_new, 'pl011')
out['qdev_new'] = outcome(m.qdev_new, 'pl011')
out['sysbus_get_default'] = outcome(m.sysbus_get_default)
out['create_unimplemented_device'] = outcome(
    m.create_unimplemented_device, 'unimp', 0x1000, 0x1000)
obj = m.object_new(name)
out['qdev_realize'] = outcome(m.qdev_realize, obj)
out['sysbus_mmio_map'] = outcome(m.sysbus_mmio_map, obj, 0, 0x1000)
m.object_unref(obj)
print(json.dumps(out))
''')
    assert out == {
        'abstract_new': 'TypeError',
        'device_new': 'RuntimeError',
        'qdev_new': 'RuntimeError',
        'sysbus_get_default': 'RuntimeError',
        'create_unimplemented_device': 'RuntimeError',
        'qdev_realize': 'RuntimeError',
        'sysbus_mmio_map': 'RuntimeError',
    }


def test_handle_dealloc_teardown():
    # Deleting an unreleased handle must drop its reference exactly once
    # while the GIL is held; the second reference observes the count.
    # Under ASan/UBSan a double drop or use-after-free would report.
    out = run_child('''
import gc
m.qom_init()
name = typename()
obj = m.object_new(name)
watch = m.object_ref(obj)
out['ref_before_del'] = m._refcount(watch)
del obj
gc.collect()
out['ref_after_del'] = m._refcount(watch)
m.object_unref(watch)
out['watch_released'] = watch.released
print(json.dumps(out))
''')
    assert out['ref_before_del'] == 2
    assert out['ref_after_del'] == 1
    assert out['watch_released'] is True


def test_unknown_property_error():
    # U19: the property pre-check raises UnknownPropertyError, which is
    # a KeyError (the U13 contract) and a QEMUError, with the object's
    # type and the property name; its message is not quoted.
    out = run_child('''
m.qom_init()
obj = m.object_new(typename())
try:
    m.object_property_get_type(obj, 'nope')
except KeyError as e:
    out['error'] = [type(e).__name__, isinstance(e, m.QEMUError),
                    e.typename == m.object_get_typename(obj), e.name,
                    str(e).endswith(" has no property 'nope'"),
                    str(e).startswith("'")]
out['type'] = m.object_property_get_type(obj, 'dumpdtb')
m.object_unref(obj)
print(json.dumps(out))
''')
    assert out == {
        'error': ['UnknownPropertyError', True, True, 'nope', True, False],
        'type': 'string',
    }


def test_realize_error_and_post_cleanup_guard():
    # U19, through the private construction driver: a failed realize is
    # RealizeError with the device type and no path (qdev_realize()
    # unparents a device it parented itself; create_unimplemented_device
    # drops its device on failure); after close() (qemu_cleanup()) a
    # handle still held raises RuntimeError, is not unreferenced when it
    # is collected, and no construction can start.
    out = run_child('''
import gc, os
datadir = os.path.join(os.path.dirname(os.path.abspath(os.getcwd())),
                       'pc-bios')


def realize(fn, *args):
    try:
        fn(*args)
    except m.QEMUError as e:
        return [type(e).__name__, e.typename, e.path, str(e)]
    return 'ok'


def build(c):
    bus = m.sysbus_get_default()
    dev = m.qdev_new('unimplemented-device')
    out['qdev_realize'] = realize(m.qdev_realize, dev, bus)
    m.object_unref(dev)
    m.object_unref(bus)
    out['create_unimplemented_device'] = realize(
        m.create_unimplemented_device, 'u', 0x1000, 0)


c = m._Construction(build, datadir)
c.construct()
held = c.machine
c.close()
out['state'] = c.state
out['held'] = [held.released, repr(held)]
for name, fn in (('typename', m.object_get_typename),
                 ('unref', m.object_unref), ('ref', m.object_ref)):
    try:
        fn(held)
        out[name] = 'ok'
    except RuntimeError as e:
        out[name] = type(e).__name__
c.close()
del held
gc.collect()
try:
    m._Construction(build, datadir).construct()
except RuntimeError as e:
    out['construct_after'] = str(e).startswith('QEMU was cleaned up')
print(json.dumps(out))
''')
    assert out == {
        'qdev_realize': ['RealizeError', 'unimplemented-device', None,
                         "property 'size' not specified or zero"],
        'create_unimplemented_device': [
            'RealizeError', 'unimplemented-device', None,
            "property 'size' not specified or zero"],
        'state': 'closed',
        'held': [False, '<ObjectHandle after qemu_cleanup()>'],
        'typename': 'RuntimeError',
        'unref': 'RuntimeError',
        'ref': 'RuntimeError',
        'construct_after': True,
    }
