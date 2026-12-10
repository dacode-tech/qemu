#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# pytest suite for the high-level Machine, CPU and Memory of
# pyqemu.board (U17) and its error classes and lifetime guards (U19).
#
# Machine.local() initializes QEMU in its process, once, so every
# in-process scenario runs in a fresh child process that builds one
# machine, reports JSON and exits; this process never imports the
# extension.  The Machine.spawn() scenarios run here: this process is
# the coordinator, and the spawned child imports pyqemu.board and the
# extension.  The build callables are in highlevel_build.py.
#
# The build tree is named by PYQEMU_PKGDIR (the <build>/pyqemu
# directory); PYQEMU_MODULE defaults to qemu._qemu_arm.  The Arm
# scenarios need an Arm target.  Use the build tree's pyvenv; on an
# ASan/UBSan build, preload the runtime and set the halt options as
# tests/pyqemu/meson.build does (the children inherit them):
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#   PYQEMU_PKGDIR=<build>/pyqemu \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_highlevel.py
# Without PYQEMU_PKGDIR the suite skips.

import glob
import json
import os
import subprocess
import sys

import pytest

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TARGET = MODULE.split('_qemu_', 1)[-1]
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

pytestmark = [
    pytest.mark.skipif(not PKGDIR, reason='PYQEMU_PKGDIR (the '
                       '<build>/pyqemu directory) is not set'),
    pytest.mark.skipif(TARGET not in ('arm', 'aarch64'),
                       reason='the scenarios use an Arm CPU'),
]

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

PREAMBLE = r'''
import json, sys
import highlevel_build as hb
from pyqemu.board import Machine
target = sys.argv[1]
out = {}


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return type(e).__name__
    return 'ok'
'''


def child_env():
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def run_child(body):
    proc = subprocess.run([sys.executable, '-c', PREAMBLE + body, TARGET],
                          env=child_env(), cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=120)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def test_create_read_pc_reset_close():
    # The stored verify of U17: create a machine, read the PC, reset,
    # close (qemu_cleanup()), then the process ends; all under the
    # sanitizers of the build.
    out = run_child(r'''
m = Machine.local(target, hb.cpu_and_ram)
out['phase'] = m.phase
out['machine'] = m.path
cpus = m.cpus
out['cpus'] = [[c.index, c.path, c.type] for c in cpus]
cpu = cpus[0]
out['pc_initial'] = cpu.pc
cpu.pc = 0x1000
out['pc_set'] = cpu.pc
m.reset()
out['pc_after_reset'] = cpu.pc
cpu.pc = 0x2000
cpu.reset()
out['pc_after_cpu_reset'] = cpu.pc
mem = m.memory
mem.write(0x100, b'\x01\x02\x03\x04')
out['mem'] = mem.read(0x100, 4).hex()
m.reset()
out['mem_after_reset'] = mem.read(0x100, 4).hex()
out['unmapped_read'] = outcome(mem.read, 0x4000_0000, 4)
out['memory'] = [mem.name, mem.path, mem.handle is None]
out['ram'] = m.ram
out['prop'] = m.props['dump-guest-core']
out['prop_unknown'] = outcome(lambda: m.props['nope'])
out['in_props'] = ['dump-guest-core' in m.props, 'nope' in m.props]
out['add_cpu_after'] = outcome(m.add_cpu, hb.CPU_TYPE)
out['add_ram_after'] = outcome(m.add_ram, 'more', 0x10_0000, 0x1000)
handle = cpu.handle
m.close()
out['phase_closed'] = m.phase
out['cpu_closed'] = [cpu.closed, handle.released, outcome(lambda: cpu.pc)]
out['memory_closed'] = outcome(lambda: mem.path)
out['machine_closed'] = outcome(lambda: m.cpus)
out['reset_closed'] = outcome(m.reset)
m.close()
out['second_machine'] = outcome(Machine.local, target, hb.cpu_and_ram)
print(json.dumps(out))
''')
    assert out == {
        'phase': 'ready',
        'machine': '/machine',
        'cpus': [[0, '/machine/cpu[0]', 'cortex-a15-arm-cpu']],
        'pc_initial': 0,
        'pc_set': 0x1000,
        'pc_after_reset': 0,
        'pc_after_cpu_reset': 0,
        'mem': '01020304',
        # QEMU does not clear RAM on reset
        'mem_after_reset': '01020304',
        'unmapped_read': 'MemoryAccessError',
        'memory': ['system', '/machine/unattached/system[0]', True],
        'ram': None,
        'prop': True,
        'prop_unknown': 'UnknownPropertyError',
        'in_props': [True, False],
        'add_cpu_after': 'RuntimeError',
        'add_ram_after': 'RuntimeError',
        'phase_closed': 'closed',
        'cpu_closed': [True, True, 'ValueError'],
        'memory_closed': 'ValueError',
        'machine_closed': 'ValueError',
        'reset_closed': 'RuntimeError',
        'second_machine': 'RuntimeError',
    }


def test_construction_rules():
    # The checks inside and around the hook, made before QEMU is called.
    out = run_child(r'''
out['bad_target'] = outcome(Machine.local, 'no/such', hb.cpu_and_ram)
out['bad_option'] = outcome(Machine.local, target, hb.cpu_and_ram, nope=1)
out['bad_ram_size'] = outcome(Machine.local, target, hb.cpu_and_ram,
                              ram_size=1000)
out['bad_build'] = outcome(Machine.local, target, None)
out['loaded_before'] = sorted(n for n in sys.modules
                              if n.startswith('qemu._qemu_'))


def build(m):
    hook = {}
    hook['phase'] = m.phase
    hook['unknown_type'] = outcome(m.add_cpu, 'no-such-cpu')
    hook['not_a_cpu'] = outcome(m.add_cpu, 'pl011')
    hook['unknown_prop'] = outcome(m.add_cpu, hb.CPU_TYPE, nope=1)
    cpu = m.add_cpu(hb.CPU_TYPE)
    hook['cpu'] = [cpu.index, cpu.path, cpu.pc]
    hook['reset_in_hook'] = outcome(m.reset)
    hook['run_in_hook'] = outcome(m.run)
    hook['close_in_hook'] = outcome(m.close)
    ram = m.add_ram('sram', 0x1000_0000, 0x2_0000)
    ext = sys.modules['qemu._qemu_' + target]
    hook['ram'] = [ram.name, ram.size, ram.addr, ram.ram, ram.path,
                   ext.object_get_typename(ram.handle)]
    hook['overlap'] = outcome(m.add_ram, 'other', 0x1001_0000, 0x2_0000)
    # a device's region (priority -1000) overlaps too
    ext.create_unimplemented_device('unimp', 0x3000_0000, 0x1000)
    hook['overlap_device'] = outcome(m.add_ram, 'other', 0x3000_0000,
                                     0x1000)
    hook['overlap_name'] = ext.memory_region_overlap(0x3000_0000, 0x10)
    hook['misaligned'] = outcome(m.add_ram, 'other', 0x2000_0100, 0x1000)
    hook['empty'] = outcome(m.add_ram, 'other', 0x2000_0000, 0)
    hook['wrap'] = outcome(m.add_ram, 'other', 0xffff_ffff_ffff_f000,
                           0x2000)
    hook['bad_name'] = outcome(m.add_ram, 'a/b', 0x2000_0000, 0x1000)
    hook['duplicate_name'] = outcome(m.add_ram, 'sram', 0x2000_0000, 0x1000)
    hook['prop_write'] = outcome(m.props.__setitem__, 'mem-merge', False)
    hook['prop_write_dumpdtb'] = outcome(m.props.__setitem__, 'dumpdtb', 'x')
    out['hook'] = hook


m = Machine.local(target, build)
out['cpus'] = len(m.cpus)
m.close()
print(json.dumps(out))
''')
    assert out == {
        'bad_target': 'ValueError',
        'bad_option': 'ValueError',
        'bad_ram_size': 'ValueError',
        'bad_build': 'TypeError',
        'loaded_before': [],
        'hook': {
            'phase': 'hook',
            'unknown_type': 'KeyError',
            'not_a_cpu': 'TypeError',
            'unknown_prop': 'UnknownPropertyError',
            'cpu': [0, '/machine/cpu[0]', 0],
            'reset_in_hook': 'RuntimeError',
            'run_in_hook': 'RuntimeError',
            'close_in_hook': 'RuntimeError',
            'ram': ['sram', 0x2_0000, 0x1000_0000, True,
                    '/machine/sram[0]', 'pyqemu-board-machine'],
            'overlap': 'ValueError',
            'overlap_device': 'ValueError',
            'overlap_name': 'unimp',
            'misaligned': 'ValueError',
            'empty': 'ValueError',
            'wrap': 'ValueError',
            'bad_name': 'ValueError',
            'duplicate_name': 'QEMUError',
            'prop_write': 'RuntimeError',
            'prop_write_dumpdtb': 'ValueError',
        },
        'cpus': 1,
    }


def test_construction_error():
    out = run_child(r'''
try:
    Machine.local(target, hb.failing)
    out['result'] = 'ok'
except Exception as e:
    ext = sys.modules['qemu._qemu_' + target]
    out['result'] = [type(e).__name__, isinstance(e, ext.QEMUError),
                     type(e.__cause__).__name__, str(e.__cause__)]
out['second_machine'] = outcome(Machine.local, target, hb.cpu_and_ram)
print(json.dumps(out))
''')
    assert out == {
        'result': ['ConstructionError', True, 'ValueError', 'build failed'],
        'second_machine': 'RuntimeError',
    }


def test_options_and_run():
    # ram_size and props, then run() to the guest's PSCI SYSTEM_OFF.
    out = run_child(r'''
m = Machine.local(target, hb.system_off, ram_size=2 * 1024 * 1024,
                  props={'phandle-start': 0x2000, 'dump-guest-core': False})
out['props'] = [m.props['phandle-start'], m.props['dump-guest-core']]
out['prop_write'] = outcome(m.props.__setitem__, 'phandle-start', 1)
ram = m.ram
out['ram'] = [ram.name, ram.size, ram.mapped, ram.ram, ram.path]
out['status'] = m.run()
cpu = m.cpus[0]
# the PC after the "hvc #0" at 8; the CPU is powered off
out['pc_after_run'] = cpu.pc
out['run_again'] = outcome(m.run)
m.reset()
out['pc_after_reset'] = cpu.pc
m.close()
print(json.dumps(out))
''')
    assert out == {
        'props': [0x2000, False],
        'prop_write': 'RuntimeError',
        'ram': ['ram', 2 * 1024 * 1024, False, True, '/objects/ram/ram[0]'],
        'status': 0,
        'pc_after_run': 12,
        'run_again': 'RuntimeError',
        'pc_after_reset': 0,
    }


def test_machine_property_allowlist():
    # D27: props= writes only the allowlisted machine properties, with
    # their types; anything else is refused before QEMU is called, so the
    # process can still build its machine.  dumpdtb would exit the
    # process at machine-done.
    out = run_child(r'''
from pyqemu.board import WRITABLE_PROPS
out['allowlist'] = sorted(WRITABLE_PROPS)
for name, value in (('nope', 1), ('dumpdtb', '/tmp/x.dtb'),
                    ('kernel', '/nonexistent'), ('dt-compatible', 'x'),
                    ('mem-merge', 1), ('phandle-start', True)):
    out[name + '=' + repr(value)] = outcome(
        Machine.local, target, hb.cpu_and_ram, props={name: value})
m = Machine.local(target, hb.cpu_and_ram,
                  props={'mem-merge': False, 'suppress-vmdesc': True})
out['read'] = [m.props['mem-merge'], m.props['suppress-vmdesc'],
               m.props['dumpdtb']]
out['write_after'] = outcome(m.props.__setitem__, 'mem-merge', True)
out['write_dumpdtb'] = outcome(m.props.__setitem__, 'dumpdtb', 'x')
m.close()
print(json.dumps(out))
''')
    assert out == {
        'allowlist': ['dump-guest-core', 'mem-merge', 'phandle-start',
                      'suppress-vmdesc'],
        "nope=1": 'ValueError',
        "dumpdtb='/tmp/x.dtb'": 'ValueError',
        "kernel='/nonexistent'": 'ValueError',
        "dt-compatible='x'": 'ValueError',
        'mem-merge=1': 'TypeError',
        'phandle-start=True': 'TypeError',
        'read': [False, True, ''],
        'write_after': 'RuntimeError',
        'write_dumpdtb': 'ValueError',
    }


def test_cpu_realize_failure():
    # D26: a CPU whose realize fails is a construction failure even if
    # build catches the QEMUError and carries on; the machine is closed
    # and never runs (before D26 the CPU stayed on the CPU list, run()
    # hung and close() could free it).  The partial CPU is leaked.
    out = run_child(r'''
ext = None
try:
    Machine.local(target, hb.caught_cpu_failure)
    out['result'] = 'ok'
except Exception as e:
    ext = sys.modules['qemu._qemu_' + target]
    out['result'] = [type(e).__name__, isinstance(e, ext.ConstructionError),
                     type(e.__cause__).__name__, str(e.__cause__)]
out['second_machine'] = outcome(Machine.local, target, hb.cpu_and_ram)
print(json.dumps(out))
''')
    assert out == {
        'result': ['ConstructionError', True, 'RealizeError',
                   'ARM CPUs must have both VFP-D32 and Neon or neither'],
        'second_machine': 'RuntimeError',
    }


def test_error_classes():
    # U19: an unknown property is UnknownPropertyError (a KeyError and a
    # QEMUError), a failed realize RealizeError with the CPU's type and
    # path; the RealizeError is still fatal (D26) and is the cause of
    # the ConstructionError of Machine.local.
    out = run_child(r'''
caught = {}


def build(m):
    ext = sys.modules['qemu._qemu_' + target]
    hook = {}
    try:
        m.add_cpu(hb.CPU_TYPE, nope=1)
    except KeyError as e:
        hook['unknown_prop'] = [type(e).__name__,
                                isinstance(e, ext.QEMUError),
                                e.typename, e.name, str(e)]
    try:
        m.add_cpu(hb.CPU_TYPE, neon=False)
    except ext.QEMUError as e:
        caught['realize'] = e
        hook['realize'] = [type(e).__name__, e.typename, e.path, str(e)]
    hook['poisoned'] = m._construction.poisoned
    hb.cpu_and_ram(m)
    out['hook'] = hook


try:
    Machine.local(target, build)
    out['result'] = 'ok'
except Exception as e:
    ext = sys.modules['qemu._qemu_' + target]
    out['result'] = [type(e).__name__, isinstance(e, ext.ConstructionError),
                     e.__cause__ is caught.get('realize')]
print(json.dumps(out))
''')
    assert out == {
        'hook': {
            'unknown_prop': ['UnknownPropertyError', True,
                             'cortex-a15-arm-cpu', 'nope',
                             "cortex-a15-arm-cpu has no property 'nope'"],
            'realize': ['RealizeError', 'cortex-a15-arm-cpu',
                        '/machine/cpu[0]',
                        'ARM CPUs must have both VFP-D32 and Neon or '
                        'neither'],
            'poisoned': True,
        },
        'result': ['ConstructionError', True, True],
    }


def test_memory_error_and_post_cleanup_guard():
    # U19: a failed memory transaction is MemoryAccessError with its
    # address, size and MemTxResult.  After close() (qemu_cleanup()),
    # close() is idempotent, the wrappers are closed, and a low-level
    # handle the machine does not track raises RuntimeError on any use
    # instead of touching freed QEMU state; collecting it leaks its
    # reference (no unref after cleanup) without a sanitizer report.
    out = run_child(r'''
import gc
m = Machine.local(target, hb.cpu_and_ram)
ext = sys.modules['qemu._qemu_' + target]
mem = m.memory
for op, fn in (('read', lambda: mem.read(0x4000_0000, 4)),
               ('write', lambda: mem.write(0x4000_0000, b'\x01\x02'))):
    try:
        fn()
        out[op] = 'ok'
    except ext.QEMUError as e:
        out[op] = [type(e).__name__, e.addr, e.size, e.result, str(e)]
raw = ext.object_ref(m.handle)
raw_cpu = ext.qemu_get_cpu(0)
cpu = m.cpus[0]
m.close()
out['phase'] = m.phase
out['close_again'] = outcome(m.close)
out['wrappers'] = [cpu.closed, outcome(lambda: cpu.pc),
                   outcome(lambda: m.handle), outcome(lambda: mem.read(0, 4))]
out['raw'] = [raw.released, repr(raw)]
calls = {
    'typename': (ext.object_get_typename, raw),
    'refcount': (ext._refcount, raw),
    'get_type': (ext.object_property_get_type, raw, 'dumpdtb'),
    'get_str': (ext.object_property_get_str, raw, 'dumpdtb'),
    'unref': (ext.object_unref, raw),
    'cpu_get_pc': (ext.cpu_get_pc, raw_cpu),
    'qemu_get_cpu': (ext.qemu_get_cpu, 0),
    'object_new': (ext.object_new, 'container'),
    'address_space_read': (ext.address_space_read, 0, 4),
}
out['calls'] = {name: outcome(*call) for name, call in calls.items()}
try:
    ext.object_get_typename(raw)
except RuntimeError as e:
    out['message'] = str(e)
out['raw_after'] = raw.released
del raw, raw_cpu, calls
gc.collect()
out['second_machine'] = outcome(Machine.local, target, hb.cpu_and_ram)
print(json.dumps(out))
''')
    assert out == {
        # MEMTX_DECODE_ERROR: nothing is mapped there
        'read': ['MemoryAccessError', 0x4000_0000, 4, 2,
                 'memory read of 4 bytes at 0x40000000 failed: '
                 'MemTxResult 0x2'],
        'write': ['MemoryAccessError', 0x4000_0000, 2, 2,
                  'memory write of 2 bytes at 0x40000000 failed: '
                  'MemTxResult 0x2'],
        'phase': 'closed',
        'close_again': 'ok',
        'wrappers': [True, 'ValueError', 'ValueError', 'ValueError'],
        'raw': [False, '<ObjectHandle after qemu_cleanup()>'],
        'calls': {name: 'RuntimeError' for name in (
            'typename', 'refcount', 'get_type', 'get_str', 'unref',
            'cpu_get_pc', 'qemu_get_cpu', 'object_new',
            'address_space_read')},
        'message': 'QEMU was cleaned up (qemu_cleanup() ran when the '
                   'machine closed); no QEMU object may be used in this '
                   'process any more',
        'raw_after': False,
        'second_machine': 'RuntimeError',
    }


def test_construction_error_classes():
    # U19 keeps two ConstructionError classes on purpose, one per side
    # of the process boundary: the extension's (a QEMUError) and the
    # coordinator's (a pyqemu.MachineError); neither derives from the
    # other, because a shared base would make the coordinator import
    # the extension or the extension import pyqemu (D23).
    out = run_child(r'''
import importlib
import pyqemu
import pyqemu.board as pb
ext = importlib.import_module('qemu._qemu_' + target)


def names(cls):
    return [k.__name__ for k in cls.__mro__]


out['ext'] = names(ext.ConstructionError)
out['coordinator'] = names(pb.ConstructionError)
out['related'] = [issubclass(ext.ConstructionError, pb.ConstructionError),
                  issubclass(pb.ConstructionError, ext.ConstructionError)]
out['machine_error'] = pb.ConstructionError.__mro__[1] is pyqemu.MachineError
out['subclasses'] = {n: names(getattr(ext, n)) for n in (
    'UnknownPropertyError', 'RealizeError', 'MemoryAccessError')}
print(json.dumps(out))
''')
    base = ['QEMUError', 'RuntimeError', 'Exception', 'BaseException',
            'object']
    assert out == {
        'ext': ['ConstructionError'] + base,
        'coordinator': ['ConstructionError', 'MachineError', 'Exception',
                        'BaseException', 'object'],
        'related': [False, False],
        'machine_error': True,
        'subclasses': {
            'UnknownPropertyError': ['UnknownPropertyError', 'QEMUError',
                                     'RuntimeError', 'KeyError',
                                     'LookupError', 'Exception',
                                     'BaseException', 'object'],
            'RealizeError': ['RealizeError'] + base,
            'MemoryAccessError': ['MemoryAccessError'] + base,
        },
    }


def test_import_is_extension_free():
    proc = subprocess.run(
        [sys.executable, '-c',
         'import sys, pyqemu, pyqemu.board; '
         'print([n for n in sys.modules if n.startswith("qemu._qemu_")])'],
        env=child_env(), check=True, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.strip() == '[]'


def board():
    """pyqemu.board from this source tree, in this process."""
    sys.path.insert(0, SRCROOT)
    try:
        # pylint: disable=import-outside-toplevel
        import pyqemu.board
    finally:
        sys.path.remove(SRCROOT)
    return pyqemu.board


def spawn(build, **opts):
    return board().Machine.spawn(TARGET, build, pythonpath=[PKGDIR, TESTS],
                                 **opts)


def test_spawn():
    ConstructionError = board().ConstructionError
    with spawn('highlevel_build:spin') as p:
        assert p.pid is not None
        assert p.qmp('query-status')['status'] == 'running'
        assert [c['cpu-index'] for c in p.qmp('query-cpus-fast')] == [0]
        names = {x['name'] for x in p.qmp('qom-list', path='/machine')}
        assert {'cpu[0]', 'sram[0]'} <= names
        assert p.endpoint is not None
    assert p.exitcode == 0
    assert not any(r in p.output for r in SANITIZER_REPORTS), p.output
    assert p.close() == 0

    with pytest.raises(ConstructionError) as info:
        spawn('highlevel_build:failing', build_args={'message': 'nope'})
    err = info.value
    assert (err.error_type, err.cause, err.exitcode) == (
        'ConstructionError', 'ValueError', 1)
    assert 'ValueError: nope' in str(err)
    assert not any(r in (err.output or '') for r in SANITIZER_REPORTS)

    # D26 in a child: it reports the failure and exits; this process
    # stays usable (the next spawn below)
    with pytest.raises(ConstructionError) as info:
        spawn('highlevel_build:caught_cpu_failure')
    err = info.value
    assert (err.error_type, err.cause, err.exitcode) == (
        'ConstructionError', 'RealizeError', 1)
    assert not any(r in (err.output or '') for r in SANITIZER_REPORTS)

    with pytest.raises(ValueError):
        spawn('highlevel_build:spin', props={'dumpdtb': 'x'})
    with spawn('highlevel_build:spin',
               props={'phandle-start': 0x3000}) as p:
        assert p.qmp('qom-get', path='/machine',
                     property='phandle-start') == 0x3000
        # the running-VM reset request path, through QMP system_reset
        p.qmp('system_reset')
        assert p.qmp('query-status')['status'] == 'running'
    assert p.exitcode == 0

    with pytest.raises(ValueError):
        spawn('not a reference')
    assert not [n for n in sys.modules if n.startswith('qemu._qemu_')]


def test_spawn_setup_errors():
    # U19: a child that fails before build is called is a LaunchError,
    # not a ConstructionError: an unimportable build function, and a
    # target whose extension this build does not have (without datadir=
    # the child cannot find the default firmware directory; with it, the
    # extension import fails).  A build failure stays ConstructionError
    # (test_spawn).
    b = board()
    cases = [('highlevel_build:no_such_build', TARGET, {}, 'AttributeError')]
    missing = 'aarch64' if TARGET != 'aarch64' else 'arm'
    if not glob.glob(os.path.join(PKGDIR, 'qemu', f'_qemu_{missing}.*')):
        datadir = os.path.join(os.path.dirname(os.path.abspath(PKGDIR)),
                               'pc-bios')
        cases += [('highlevel_build:spin', missing, {}, 'ValueError'),
                  ('highlevel_build:spin', missing, {'datadir': datadir},
                   'ModuleNotFoundError')]
    for build, target, opts, error_type in cases:
        with pytest.raises(b.LaunchError) as info:
            b.Machine.spawn(target, build, pythonpath=[PKGDIR, TESTS],
                            **opts)
        err = info.value
        assert not isinstance(err, b.ConstructionError)
        assert err.exitcode == 1, (build, target, str(err))
        assert f'before its construction: {error_type}:' in str(err), str(err)
        assert not any(r in (err.output or '') for r in SANITIZER_REPORTS)
    assert not [n for n in sys.modules if n.startswith('qemu._qemu_')]


def test_spawn_report_errors():
    # A malformed or missing construction report is a LaunchError (the
    # caller then closes the QMP socket and kills and reaps the child).
    b = board()
    sm = object.__new__(b.SpawnedMachine)
    sm._launch_timeout = 0.2  # pylint: disable=protected-access
    for data in (b'not json\n', b'{"status": "error"}\n', b'[]\n',
                 # U19: an error report names its phase, setup or build
                 b'{"status": "error", "type": "X", "message": "m"}\n',
                 b'{"status": "error", "type": "X", "message": "m", '
                 b'"phase": "run"}\n', None):
        r, w = os.pipe()
        try:
            if data is not None:
                os.write(w, data)
            with pytest.raises(b.LaunchError):
                sm._read_report(r)  # pylint: disable=protected-access
        finally:
            os.close(r)
            os.close(w)
