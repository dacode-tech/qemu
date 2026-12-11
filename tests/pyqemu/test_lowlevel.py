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


def test_preconfig_rom_overlap():
    # U117 (decisions D28 and D29, option 1 each): a ROM overlap found
    # when machine creation finishes is returned by
    # qemu_exit_preconfig() as an Error, so construct() raises a plain
    # QEMUError (not ConstructionError, the hook's failure) instead of
    # the process exiting in qdev_machine_creation_done().  The machine
    # is then machine-ready but half-built: run(), the machine resets
    # and the bus and device cold resets refuse it (bus_cold_reset() is
    # checked here; device_cold_reset() shares the guard).  Two -device
    # loader blobs overlap at 0x200008; RAM is mapped there in the hook
    # so the ROM check runs against a populated flat view.
    out = run_child('''
import os, tempfile
datadir = os.path.join(os.path.dirname(os.path.abspath(os.getcwd())),
                       'pc-bios')


def build(c):
    mach = c.machine
    m._board_add_ram(mach, 'sram', 0x200000, 0x100000)
    m.object_unref(mach)


def refused(fn):
    try:
        fn()
    except RuntimeError as e:
        return 'construction failed' in str(e)
    return 'ok'


fd, blob = tempfile.mkstemp(suffix='.bin')
try:
    with os.fdopen(fd, 'wb') as f:
        f.write(bytes(range(32)))
    c = m._Construction(build, datadir, args=[
        '-m', '1048576B',
        '-device', f'loader,file={blob},force-raw=on,addr=0x200000',
        '-device', f'loader,file={blob},force-raw=on,addr=0x200008'])
    try:
        c.construct()
        out['construct'] = 'ok'
    except m.QEMUError as e:
        out['construct'] = [type(e).__name__, str(e)]
    out['failed'] = c.state
    out['phase'] = m._machine_phase()
    out['reset'] = refused(m.qemu_system_reset)
    out['reset_request'] = refused(m.qemu_system_reset_request)
    bus = m.sysbus_get_default()
    out['bus_cold_reset'] = refused(lambda: m.bus_cold_reset(bus))
    m.object_unref(bus)
    # Only with the guard in place: without it the main loop would run.
    if out['reset'] is True:
        out['run'] = refused(m._run_main_loop)
    c.close()
    out['state'] = c.state
finally:
    os.unlink(blob)
print(json.dumps(out))
''')
    assert out == {
        'construct': ['QEMUError',
                      'machine creation failed: overlapping ROM regions'],
        'failed': 'failed',
        'phase': 'machine-ready',
        'reset': True,
        'reset_request': True,
        'bus_cold_reset': True,
        'run': True,
        'state': 'closed',
    }


def test_l3_construction_wrappers():
    # U112, re-scoped after U18: the positive path of the L3 helpers
    # the high-level tests do not exercise.  test_highlevel.py's
    # test_devices and test_device_destroy cover qdev_new, realize and
    # unrealize, sysbus MMIO/IRQ, GPIO-in, clock connection and the
    # teardown; test_construction_rules covers
    # create_unimplemented_device.  Here the qdev_prop_set_* family
    # (only its no-BQL guard was tested), a named input GPIO, an output
    # clock and a device input clock run under a constructed machine,
    # with the wrapper-side errors.
    out = run_child(r'''
import os
datadir = os.path.join(os.path.dirname(os.path.abspath(os.getcwd())),
                       'pc-bios')


def error(fn, *args):
    try:
        fn(*args)
    except Exception as e:
        return type(e).__name__
    return 'ok'


def build(c):
    hook = {}
    # One property of the matching type per setter.
    dev = m.qdev_new('pl011')
    m.qdev_prop_set_bit(dev, 'migrate-clk', False)
    hook['bit'] = m.object_property_get_bool(dev, 'migrate-clk')
    m.object_unref(dev)

    dev = m.qdev_new('tmp105')
    m.qdev_prop_set_uint8(dev, 'address', 0x48)
    hook['uint8'] = m.object_property_get_int(dev, 'address')
    m.object_unref(dev)

    dev = m.qdev_new('virtio-blk-device')
    m.qdev_prop_set_uint16(dev, 'num-queues', 2)
    hook['uint16'] = m.object_property_get_int(dev, 'num-queues')
    m.object_unref(dev)

    dev = m.qdev_new('virtio-rng-device')
    m.qdev_prop_set_uint32(dev, 'period', 5000)
    hook['uint32'] = m.object_property_get_int(dev, 'period')
    hook['prop_missing'] = error(m.qdev_prop_set_uint32, dev, 'nope', 1)
    m.object_unref(dev)

    dev = m.qdev_new('virtio-net-device')
    m.qdev_prop_set_int32(dev, 'x-txburst', -1)
    hook['int32'] = m.object_property_get_int(dev, 'x-txburst')
    m.object_unref(dev)

    dev = m.qdev_new('unimplemented-device')
    m.qdev_prop_set_uint64(dev, 'size', 0x2000)
    m.qdev_prop_set_string(dev, 'name', 'u2')
    hook['uint64'] = m.object_property_get_int(dev, 'size')
    hook['string'] = m.object_property_get_str(dev, 'name')
    m.object_unref(dev)

    # A named input GPIO and an output clock.
    dev = m.qdev_new('gpio-pwr')
    line = m.qdev_get_gpio_in_named(dev, 'reset', 0)
    hook['gpio_in_named'] = m.object_get_typename(line)
    m.object_unref(line)
    hook['gpio_name'] = error(m.qdev_get_gpio_in_named, dev, 'nope', 0)
    hook['gpio_index'] = error(m.qdev_get_gpio_in_named, dev, 'reset', 1)
    m.object_unref(dev)

    dev = m.qdev_new('stm32l4x5-rcc')
    clk = m.qdev_get_clock_out(dev, 'cortex-refclk-out')
    hook['clock_out'] = m.object_get_typename(clk)
    m.object_unref(clk)
    hook['clock_input_as_out'] = error(m.qdev_get_clock_out, dev, 'hse')
    m.object_unref(dev)

    # An input clock connected to a machine-owned source.
    dev = m.qdev_new('cmsdk-apb-timer')
    mach = c.machine
    src = m.clock_new(mach, 'src')
    m.clock_set_hz(src, 1000)
    m.qdev_connect_clock_in(dev, 'pclk', src)
    inp = m.qdev_get_clock_in(dev, 'pclk')
    hook['clock_in'] = [m.clock_has_source(inp), m.clock_get_hz(inp)]
    m.object_unref(inp)
    m.object_unref(src)
    m.object_unref(dev)
    m.object_unref(mach)
    out['hook'] = hook


c = m._Construction(build, datadir)
c.construct()
out['state'] = c.state
c.close()
print(json.dumps(out))
''')
    assert out == {
        'hook': {
            'bit': False,
            'uint8': 0x48,
            'uint16': 2,
            'uint32': 5000,
            'prop_missing': 'QEMUError',
            'int32': -1,
            'uint64': 0x2000,
            'string': 'u2',
            'gpio_in_named': 'irq',
            'gpio_name': 'IndexError',
            'gpio_index': 'IndexError',
            'clock_out': 'clock',
            'clock_input_as_out': 'KeyError',
            'clock_in': [True, 1000],
        },
        'state': 'built',
    }
