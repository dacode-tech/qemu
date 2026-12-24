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
import socket
import subprocess
import sys
import threading
import time

import pytest

import highlevel_build as hb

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


def test_hook_methods_refuse_foreign_thread():
    # U136: every hook-only construction method, called from a thread
    # other than the one that built the machine (and holds the BQL),
    # raises RuntimeError before it reaches QEMU instead of entering
    # the extension without the BQL.  The arguments are valid, and the
    # foreign calls come before the CPU and the names exist, so only
    # the thread rule can refuse them; the main thread then makes the
    # same components, so a refused call changed nothing.
    out = run_child(r'''
import threading
from pyqemu.board import Device
import peripheral_example as pe
import regblock_build as rb


def build(m):
    hook = {}
    backing = m.add_ram('backing', 0x1000_0000, 0x1000)
    src = m.clock('src', 1_000_000)
    dev = Device('or-irq', **{'num-lines': 2})
    calls = {
        'add_cpu': lambda: m.add_cpu(hb.CPU_TYPE),
        'add_ram': lambda: m.add_ram('sram', 0, 0x10_0000),
        'add_rom': lambda: m.add_rom('rom', 0x2000_0000, 0x1000),
        'add_container': lambda: m.add_container('box', 0x3000_0000,
                                                 0x1000),
        'add_alias': lambda: m.add_alias('alias', 0x5000_0000, backing),
        'clock': lambda: m.clock('sysclk', 25_000_000),
        '_derived_clock': lambda: m._derived_clock('half', src, 2, 1),
        'attach': lambda: m.attach(dev, name='intc'),
        'add_peripheral': lambda: m.add_peripheral(
            pe.Counter(), name='counter0', base=0x4000_0000),
        'add_register_block': lambda: m.add_register_block(
            rb.COST_NODE, name='cost', base=rb.COST_BASE),
    }
    foreign = {}

    def worker():
        for name, call in calls.items():
            try:
                call()
            except RuntimeError as e:
                foreign[name] = ['RuntimeError',
                                 'thread that built the machine' in str(e)]
            except BaseException as e:
                foreign[name] = [type(e).__name__, str(e)]
            else:
                foreign[name] = ['ok', '']

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    hook['foreign'] = foreign
    # the main thread, which holds the BQL, makes the same components
    for call in calls.values():
        call()
    hook['main'] = 'ok'
    out['hook'] = hook


m = Machine.local(target, build)
out['cpus'] = len(m.cpus)
m.close()
print(json.dumps(out))
''')
    methods = ('add_cpu', 'add_ram', 'add_rom', 'add_container',
               'add_alias', 'clock', '_derived_clock', 'attach',
               'add_peripheral', 'add_register_block')
    assert out == {
        'hook': {
            'foreign': {name: ['RuntimeError', True] for name in methods},
            'main': 'ok',
        },
        'cpus': 1,
    }


def test_add_cpu_cpus_option():
    # U133/D67: without cpus= the pyqemu-board has smp.maxcpus = 1, so a
    # second add_cpu() is a typed RuntimeError in the hook before object
    # creation (U133); with cpus=2 the hook realizes two CPUs and a third
    # is refused against smp.maxcpus.
    out = run_child(r'''
def build(m):
    out['first'] = m.add_cpu(hb.CPU_TYPE).index
    out['not_a_cpu'] = outcome(m.add_cpu, 'pl011')
    out['unknown_type'] = outcome(m.add_cpu, 'no-such-cpu')
    out['second'] = outcome(m.add_cpu, hb.CPU_TYPE)

m = Machine.local(target, build)
out['cpus'] = len(m.cpus)
m.close()
out['phase'] = m.phase
print(json.dumps(out))
''')
    assert out == {
        'first': 0,
        'not_a_cpu': 'TypeError',
        'unknown_type': 'KeyError',
        'second': 'RuntimeError',
        'cpus': 1,
        'phase': 'closed',
    }
    out = run_child(r'''
def build(m):
    out['cpus'] = [m.add_cpu(hb.CPU_TYPE).index,
                   m.add_cpu(hb.CPU_TYPE).index]
    out['third'] = outcome(m.add_cpu, hb.CPU_TYPE)

m = Machine.local(target, build, cpus=2)
out['count'] = len(m.cpus)
out['paths'] = [c.path for c in m.cpus]
out['argv'] = m._construction.argv
m.close()
print(json.dumps(out))
''')
    assert out['cpus'] == [0, 1]
    assert out['third'] == 'RuntimeError'
    assert out['count'] == 2
    assert out['paths'] == ['/machine/cpu[0]', '/machine/cpu[1]']
    i = out['argv'].index('-smp')
    assert out['argv'][i + 1] == 'cpus=2,maxcpus=2', out['argv']


def test_realized_cpu_count_mismatch():
    # D67: pyqemu_board_init checks the realized CPUs against smp.cpus
    # after the hook; a hook that realizes fewer CPUs fails the
    # construction through the stored hook error.
    out = run_child(r'''
try:
    Machine.local(target, hb.cpu_and_ram, cpus=2)
    out['result'] = 'ok'
except Exception as e:
    ext = sys.modules['qemu._qemu_' + target]
    out['result'] = [type(e).__name__, isinstance(e, ext.ConstructionError),
                     e.__cause__, str(e)]
print(json.dumps(out))
''')
    assert out['result'][:3] == ['ConstructionError', True, None], out
    assert 'realized 1 CPUs' in out['result'][3], out
    assert 'configured for 2' in out['result'][3], out


def test_smp_options():
    # D67: cpus= and tcg_thread= are validated before QEMU (typed
    # errors, no extension load); argv is -smp cpus=N,maxcpus=N and
    # -accel tcg,thread=; explicit MTTCG with icount is refused.
    out = run_child(r'''
for value in (0, -1, 513):
    out['cpus=' + repr(value)] = outcome(
        Machine.local, target, hb.cpu_and_ram, cpus=value)
for value in (True, '2', 2.0):
    out['cpus=' + repr(value)] = outcome(
        Machine.local, target, hb.cpu_and_ram, cpus=value)
out["tcg='rr'"] = outcome(Machine.local, target, hb.cpu_and_ram,
                          tcg_thread='rr')
out['tcg=1'] = outcome(Machine.local, target, hb.cpu_and_ram, tcg_thread=1)
out['multi_icount'] = outcome(Machine.local, target, hb.cpu_and_ram,
                              cpus=1, tcg_thread='multi',
                              icount='shift=3,sleep=off')
out['loaded'] = sorted(n for n in sys.modules
                       if n.startswith('qemu._qemu_'))
m = Machine.local(target, hb.cpu_and_ram, cpus=1, tcg_thread='single')
out['argv'] = m._construction.argv
m.close()
print(json.dumps(out))
''')
    argv = out.pop('argv')
    assert out == {
        'cpus=0': 'ValueError',
        'cpus=-1': 'ValueError',
        'cpus=513': 'ValueError',
        'cpus=True': 'TypeError',
        "cpus='2'": 'TypeError',
        'cpus=2.0': 'TypeError',
        "tcg='rr'": 'ValueError',
        'tcg=1': 'TypeError',
        'multi_icount': 'ValueError',
        'loaded': [],
    }
    assert argv[argv.index('-smp') + 1] == 'cpus=1,maxcpus=1'
    assert argv[argv.index('-accel') + 1] == 'tcg,thread=single'


def test_cpu_connect_gpio_out():
    # D67: CPU._connect_gpio_out mirrors Device._connect_gpio_out so a
    # CPU's output lines (e.g. the generic timer outputs) can be wired.
    out = run_child(r'''
from pyqemu.board import Device
keep = {}


def build(m):
    cpu = m.add_cpu(hb.CPU_TYPE)
    intc = Device('or-irq', **{'num-lines': 1})
    m.attach(intc, name='intc')
    line = intc.gpio_in(0)
    keep.update(cpu=cpu, intc=intc, line=line)
    out['connect'] = outcome(cpu._connect_gpio_out, 0, None, line)
    out['type'] = outcome(cpu._connect_gpio_out, 0, None, 'x')
    out['index'] = outcome(cpu._connect_gpio_out, 99, None, None)
    out['disconnect'] = outcome(cpu._connect_gpio_out, 0, None, None)


m = Machine.local(target, build)
m.close()
print(json.dumps(out))
''')
    assert out == {'connect': 'ok', 'type': 'TypeError',
                   'index': 'IndexError', 'disconnect': 'ok'}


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


def read_reset_probe(p):
    """The PL011 IBRD over HMP (QMP xp): 5 after the guest set it, 0
    after a system reset cleared it."""
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1xw {hb.UART_BASE + 0x24:#x}'})
    return int(out.rsplit(':', 1)[1], 16)


def test_spawn():
    ConstructionError = board().ConstructionError
    with spawn('highlevel_build:spin') as p:
        assert p.pid is not None
        assert p.qmp('query-status')['status'] == 'running'
        assert [c['cpu-index'] for c in p.qmp('query-cpus-fast')] == [0]
        names = {x['name'] for x in p.qmp('qom-list', path='/machine')}
        assert {'cpu[0]', 'sram[0]'} <= names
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
    with spawn('highlevel_build:reset_probe',
               props={'phandle-start': 0x3000}) as p:
        assert p.qmp('qom-get', path='/machine',
                     property='phandle-start') == 0x3000
        # U121: the running-VM reset request path, through QMP
        # system_reset.  The guest sets the PL011 IBRD once (a RAM flag
        # stops it doing so again); the reset clears the device but not
        # RAM, so the register stays at its reset value afterwards.
        deadline = time.monotonic() + 5
        while read_reset_probe(p) != 0x5:
            assert time.monotonic() < deadline, \
                'the guest did not set the PL011 IBRD'
            time.sleep(0.02)
        p.qmp('system_reset')
        assert p.qmp('query-status')['status'] == 'running'
        deadline = time.monotonic() + 5
        while read_reset_probe(p) != 0:
            assert time.monotonic() < deadline, \
                'QMP system_reset did not reset the PL011'
            time.sleep(0.02)
        # Let the rebooted guest run: the RAM flag must stop it from
        # writing IBRD again, so a settled read still sees the reset
        # value (a test that merely saw 0 before the reboot fails here).
        time.sleep(0.05)
        assert read_reset_probe(p) == 0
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


def test_spawn_report_eof():
    # U121: a child that exits without a report closes its pipe; the
    # read sees EOF and returns None.  (test_spawn_report_errors' None
    # case keeps the writer open, so it is a timeout, not EOF.)
    b = board()
    sm = object.__new__(b.SpawnedMachine)
    sm._launch_timeout = 5.0  # pylint: disable=protected-access
    r, w = os.pipe()
    os.close(w)
    try:
        assert sm._read_report(r) is None  # pylint: disable=protected-access
    finally:
        os.close(r)


def fake_spawned(b, proc, qmp=None):
    """
    A SpawnedMachine around a fake child process, without a launch.
    With qmp (a stand-in for the async QMP client: ``name``, coroutine
    ``execute`` and ``disconnect``) it runs on a real private QMP loop
    thread, the path SpawnedMachine.qmp() and close() take (U312).
    """
    # pylint: disable=protected-access
    sm = object.__new__(b.SpawnedMachine)
    sm._proc = proc
    sm._qmp = qmp
    sm._qmp_loop = None if qmp is None else b._LoopThread('u312-fake')
    sm._events = b.QMPEvents(b._SPAWN_MAX_EVENTS)
    sm._stderr = None
    sm._output = None
    sm._exitcode = None
    sm._launch_timeout = 5.0
    sm._shutdown_timeout = 5.0
    sm._session = None
    return sm


class FakeQMP:
    """The async QMP client's surface that SpawnedMachine uses."""

    name = 'u312-fake'

    def __init__(self, execute):
        self._execute = execute
        self.commands = []
        self.closed = False

    async def execute(self, cmd, arguments=None):
        self.commands.append((cmd, arguments))
        return self._execute(cmd, arguments)

    async def disconnect(self):
        self.closed = True


def qmp_threads():
    return [t.name for t in threading.enumerate()
            if t.name.startswith('pyqemu-qmp-')]


def test_spawn_exited_before_qmp():
    # U121: a child that shuts down between its ready report and the
    # coordinator's QMP connect is MachineExited, not LaunchError.  A
    # socket whose peer is gone and a fake process that has exited
    # stand in for the race; the exited child is reaped, not killed.
    b = board()

    class Exited:
        pid = 4242
        returncode = 0
        killed = False

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.killed = True

    proc = Exited()
    sm = fake_spawned(b, proc)
    sock, peer = socket.socketpair()
    peer.close()
    try:
        with pytest.raises(b.MachineExited) as info:
            sm._connect(sock)  # pylint: disable=protected-access
    finally:
        sock.close()
    assert info.value.exitcode == 0
    assert sm.exitcode == 0
    assert not proc.killed
    assert qmp_threads() == []


def test_spawn_qmp_connect_alive(monkeypatch):
    # U121: a QMP connect failure while the child is alive stays a
    # LaunchError, and the child is killed and reaped.
    b = board()

    class Alive:
        pid = 4243
        returncode = -9
        killed = False

        def poll(self):
            return None

        def wait(self, timeout=None):
            if not self.killed:
                raise subprocess.TimeoutExpired('child', timeout)
            return self.returncode

        def kill(self):
            self.killed = True

    proc = Alive()
    sm = fake_spawned(b, proc)
    monkeypatch.setattr(b, '_EXIT_GRACE', 0.05)
    sock, peer = socket.socketpair()
    peer.close()
    try:
        with pytest.raises(b.LaunchError) as info:
            sm._connect(sock)  # pylint: disable=protected-access
    finally:
        sock.close()
    assert info.value.exitcode == -9
    assert proc.killed
    assert qmp_threads() == []


def test_spawn_qmp_connect_timeout():
    # U312: a child that never sends the QMP greeting is killed after
    # launch_timeout and the spawn is a LaunchError, not MachineExited.
    b = board()

    class Silent:
        pid = 4246
        returncode = -9
        killed = False

        def poll(self):
            return self.returncode if self.killed else None

        def wait(self, timeout=None):
            if not self.killed:
                raise subprocess.TimeoutExpired('child', timeout)
            return self.returncode

        def kill(self):
            self.killed = True

    proc = Silent()
    sm = fake_spawned(b, proc)
    sm._launch_timeout = 0.2       # pylint: disable=protected-access
    sock, peer = socket.socketpair()
    try:
        start = time.monotonic()
        with pytest.raises(b.LaunchError) as info:
            sm._connect(sock)  # pylint: disable=protected-access
        elapsed = time.monotonic() - start
    finally:
        sock.close()
        peer.close()
    assert type(info.value) is b.LaunchError
    assert 'no QMP greeting within 0.2 s' in str(info.value)
    assert info.value.exitcode == -9
    assert proc.killed
    assert elapsed < 3
    assert qmp_threads() == []


def test_spawn_qmp_close_and_events():
    # U312: qmp() returns the command's return value through the async
    # client, an error response is CommandError, close() sends quit,
    # reaps the child and closes the link; QMP events are drained into
    # the bounded buffer of SpawnedMachine.events (U317), which ends its
    # waits once the child is reaped.
    b = board()

    class Quits:
        pid = 4247
        returncode = 0
        exited = False
        killed = False

        def poll(self):
            return self.returncode if self.exited else None

        def wait(self, timeout=None):
            assert self.exited
            return self.returncode

        def kill(self):
            self.killed = True

    proc = Quits()

    def answer(cmd, arguments):
        if cmd == 'quit':
            proc.exited = True
            return {}
        if cmd == 'no-such-command':
            reply = {'error': {'class': 'CommandNotFound', 'desc': 'nope'}}
            raise b.ExecuteError(None, {'execute': cmd}, reply)
        return {'cmd': cmd, 'arguments': arguments}

    qmp = FakeQMP(answer)
    sm = fake_spawned(b, proc, qmp)
    assert sm.qmp('query-status') == {'cmd': 'query-status',
                                      'arguments': None}
    assert sm.qmp('qom-get', path='/machine', property='x') == {
        'cmd': 'qom-get', 'arguments': {'path': '/machine', 'property': 'x'}}
    with pytest.raises(b.CommandError) as info:
        sm.qmp('no-such-command')
    assert (info.value.error_class, info.value.desc) == (
        'CommandNotFound', 'nope')

    # the sink keeps a bounded backlog and counts what it drops
    assert sm.events is sm.events
    sm.events._start()             # pylint: disable=protected-access
    seen = []
    sm.events.add_listener(seen.append, 'E')
    for i in range(b._SPAWN_MAX_EVENTS + 3):  # pylint: disable=W0212
        # pylint: disable-next=protected-access
        sm.events._deliver({'event': 'E', 'data': {'i': i}})
    assert sm.events.max_events == b._SPAWN_MAX_EVENTS  # pylint: disable=W0212
    assert sm.events.dropped == 3
    assert len(seen) == b._SPAWN_MAX_EVENTS + 3  # pylint: disable=W0212
    assert sm.events.wait('E', timeout=0)['data']['i'] == 3
    events = sm.events.drain()
    assert len(events) == b._SPAWN_MAX_EVENTS - 1  # pylint: disable=W0212
    assert events[0]['data']['i'] == 4

    # a waiter blocked on the running machine is released by close()
    released = {}

    def waiter():
        released['event'] = sm.events.wait('NEVER')

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.1)
    assert thread.is_alive()
    assert sm.close() == 0
    thread.join(5)
    assert not thread.is_alive()
    assert released == {'event': None}
    assert sm.events.wait() is None
    assert qmp.commands[-1] == ('quit', None)
    assert qmp.closed
    assert not proc.killed
    assert qmp_threads() == []
    with pytest.raises(b.MachineError):
        sm.qmp('query-status')
    assert sm.close() == 0


def test_spawn_qmp_disconnect_while_exiting(monkeypatch):
    # U247: a QMP command whose link breaks while the child is still in
    # qemu_cleanup() is MachineExited after the exit grace, not a
    # MachineError.  The fake process polls alive until wait() is given
    # the grace to notice the exit, reproducing the race window.
    b = board()

    class Exiting:
        pid = 4244
        returncode = 0
        killed = False
        exited = False

        def poll(self):
            return self.returncode if self.exited else None

        def wait(self, timeout=None):
            if not self.exited:
                assert timeout == pytest.approx(0.05)
                self.exited = True
            return self.returncode

        def kill(self):
            self.killed = True

    def broken(cmd, _arguments):
        assert cmd == 'query-status'
        raise OSError('socket closed')

    proc = Exiting()
    qmp = FakeQMP(broken)
    sm = fake_spawned(b, proc, qmp)
    monkeypatch.setattr(b, '_EXIT_GRACE', 0.05)
    with pytest.raises(b.MachineExited) as info:
        sm.qmp('query-status')
    assert type(info.value) is b.MachineExited
    assert isinstance(info.value.__cause__, OSError)
    assert info.value.exitcode == 0
    assert sm.exitcode == 0
    assert not proc.killed
    assert qmp.closed
    assert sm._qmp_loop is None    # pylint: disable=protected-access
    assert qmp_threads() == []
    assert sm.close() == 0


def test_spawn_qmp_failure_alive(monkeypatch):
    # U247: a QMP failure while the child stays alive through the grace
    # stays a MachineError (not MachineExited), and the child is left
    # running for the caller rather than killed.
    b = board()

    class Alive:
        pid = 4245
        returncode = -9
        killed = False

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired('child', timeout)

        def kill(self):
            self.killed = True

    def broken(_cmd, _arguments):
        raise OSError('socket closed')

    proc = Alive()
    qmp = FakeQMP(broken)
    sm = fake_spawned(b, proc, qmp)
    monkeypatch.setattr(b, '_EXIT_GRACE', 0.05)
    with pytest.raises(b.MachineError) as info:
        sm.qmp('query-status')
    assert type(info.value) is b.MachineError
    assert isinstance(info.value.__cause__, OSError)
    assert not proc.killed
    assert not qmp.closed
    sm._close_qmp()                # pylint: disable=protected-access
    assert qmp.closed
    assert qmp_threads() == []


def test_spawn_exit_before_report():
    # U121: a child that exits without writing any report closes the
    # pipe; _start reaps it and raises LaunchError ("before it was
    # ready"), not MachineExited (which needs the ready report).
    b = board()
    with pytest.raises(b.LaunchError) as info:
        spawn('highlevel_build:exit_before_report')
    assert info.value.exitcode == 0
    assert 'before it was ready' in str(info.value)


def test_spawn_system_off():
    # U121, end to end: a guest that shuts down immediately may exit
    # before (spawn raises MachineExited) or just after the QMP connect
    # (the first command raises it); both are typed exits, exit 0.
    b = board()
    try:
        p = spawn('highlevel_build:system_off')
    except b.MachineExited as exc:
        assert exc.exitcode == 0
        return
    with p:
        deadline = time.monotonic() + 5
        try:
            while p.qmp('query-status')['status'] != 'shutdown':
                assert time.monotonic() < deadline, \
                    'the guest did not shut down'
                time.sleep(0.02)
        except b.MachineExited:
            # The link broke while the child was still in qemu_cleanup();
            # close() reaps it and the exit status is what matters.
            pass
    assert p.exitcode == 0


def test_devices():
    # U18: Device, Bus, Clock and the device properties.  The stored
    # verify: device properties, an unknown property typed.  A CMSDK
    # APB timer clocked by a machine clock (Q2=A) drives an or-irq, a
    # PL011 sits next to it, both mapped; then the wiring is read back
    # through the bus, QOM, the memory and the clocks.
    out = run_child(r'''
from pyqemu.board import Device, Bus, Clock
ext = None
keep = {}


def build(m):
    global ext
    ext = sys.modules['qemu._qemu_' + target]
    hook = {}
    hook['no_machine_type'] = outcome(Device, 'no-such-device')
    hook['not_a_device'] = outcome(Device, 'container')
    hook['abstract'] = outcome(Device, 'sys-bus-device')
    hook['unknown_prop'] = outcome(Device, 'pl011', nope=1)
    clk, timer, intc, uart = hb.devices(m)
    keep.update(clk=clk, timer=timer, intc=intc, uart=uart)
    hook['timer'] = [timer.type, timer.path, timer.realized,
                     len(timer.mmio), len(timer.irq_out)]
    hook['uart'] = [uart.path, uart.props['migrate-clk'],
                    len(uart.mmio), len(uart.irq_out)]
    hook['intc'] = [intc.path, intc.props['num-lines']]
    # properties: typed errors, before C; set before realize only
    probe = Device('or-irq')
    props = probe.props
    try:
        props['nope'] = 1
    except KeyError as e:
        hook['prop_unknown'] = [type(e).__name__,
                                isinstance(e, ext.QEMUError), e.typename,
                                e.name]
    hook['prop_get_unknown'] = outcome(lambda: props['nope'])
    hook['prop_type'] = outcome(props.__setitem__, 'num-lines', '2')
    hook['prop_bool_for_int'] = outcome(props.__setitem__, 'num-lines', True)
    hook['prop_range'] = outcome(props.__setitem__, 'num-lines', 1 << 16)
    hook['prop_negative'] = outcome(props.__setitem__, 'num-lines', -1)
    props['num-lines'] = 3
    hook['prop_set'] = [props['num-lines'], 'num-lines' in props,
                        'nope' in props]
    hook['prop_after_realize'] = outcome(uart.props.__setitem__,
                                         'migrate-clk', True)
    hook['prop_str_for_bool'] = outcome(Device, 'pl011',
                                        **{'migrate-clk': 'no'})
    probe.close()
    # attach errors
    hook['attach_again'] = outcome(m.attach, uart)
    other = Device('pl011')
    hook['attach_taken_name'] = outcome(m.attach, other, name='uart0')
    hook['attach_bad_name'] = outcome(m.attach, other, name='a/b')
    hook['attach_not_device'] = outcome(m.attach, 'pl011')
    i2c = Device('versatile_i2c')
    m.attach(i2c)
    hook['i2c'] = [i2c.path.startswith('/machine/unattached/device['),
                   i2c.realized]
    bus = i2c.bus('i2c')
    hook['child_bus'] = [type(bus).__name__, bus.name, bus.type, bus.path]
    hook['no_child_bus'] = outcome(i2c.bus, 'nope')
    sensor = Device('tmp105', address=0x48)
    hook['sensor_on_sysbus'] = outcome(m.attach, sensor, m.sysbus)
    hook['sensor_no_bus'] = outcome(m.attach, sensor)
    hook['sensor_address_range'] = outcome(sensor.props.__setitem__,
                                           'address', 0x100)
    m.attach(sensor, bus, name='sensor')
    hook['bus_devices'] = [d.path for d in bus.devices]
    hook['sysbus_on_i2c'] = outcome(m.attach, other, bus)
    other.close()
    # ports
    hook['mmio_index'] = outcome(lambda: timer.mmio[1])
    hook['irq_index'] = outcome(lambda: timer.irq_out[1])
    hook['mmio_not_sysbus'] = outcome(lambda: intc.mmio)
    hook['map_again'] = outcome(timer.mmio[0].map, 0x5000_0000)
    hook['map_overlap'] = outcome(i2c.mmio[0].map, hb.TIMER_BASE + 0x800)
    # below the timer and the PL011 where they overlap
    i2c.mmio[0].map(hb.TIMER_BASE + 0x800, priority=-1)
    hook['mmio'] = [timer.mmio[0].addr, timer.mmio[0].size,
                    i2c.mmio[0].mapped, i2c.mmio[0].addr]
    unmapped = Device('pl011')
    hook['map_unrealized'] = outcome(unmapped.mmio[0].map, 0x5000_0000)
    unmapped.close()
    hook['gpio_index'] = outcome(intc.gpio_in, 2)
    hook['gpio_named'] = outcome(intc.gpio_in, 0, 'nope')
    hook['irq_bad_line'] = outcome(timer.irq_out[0].connect, intc)
    # clocks
    hook['clock_unknown'] = outcome(timer.clock_in, 'nope')
    hook['clock_out_unknown'] = outcome(timer.clock_out, 'pclk')
    hook['clock_taken'] = outcome(m.clock, 'sysclk', 1)
    hook['clock_hz_range'] = outcome(m.clock, 'big', 1 << 32)
    pclk = timer.clock_in('pclk')
    hook['clock_connected'] = outcome(pclk.connect, m.clock('c2', 1))
    hook['clock_driven_write'] = outcome(setattr, pclk, 'hz', 1)
    hook['clock_not_input'] = outcome(m.clock('c3', 1).connect,
                                      m.clock('c4', 1))
    fresh = Device('pl011')
    fresh.clock_in('clk').connect(m.clock('c5', 1000))
    hook['clock_connected_twice'] = outcome(fresh.clock_in('clk').connect,
                                            m.clock('c6', 1))
    m.attach(fresh)
    hook['clock_after_realize'] = outcome(fresh.clock_in('clk').connect,
                                          m.clock('c7', 1))
    out['hook'] = hook


m = Machine.local(target, build)
timer, intc, uart = keep['timer'], keep['intc'], keep['uart']
sb = m.sysbus
out['sysbus'] = [type(sb).__name__, sb.name, sb.path]
out['sysbus_devices'] = [d.path for d in sb.devices
                         if not d.path.startswith('/machine/unattached')]
out['irq'] = ext.object_property_get_str(timer.handle, 'sysbus-irq[0]')
# CMSDK timer PID0 at 0xfe0 reads 0x22
out['timer_pid0'] = m.memory.read(hb.TIMER_BASE + 0xfe0, 4).hex()
# the PL011's IBRD (0x24) is cleared by its reset
m.memory.write(hb.UART_BASE + 0x24, b'\x05\x00\x00\x00')
out['ibrd'] = m.memory.read(hb.UART_BASE + 0x24, 4).hex()
uart.reset()
out['ibrd_after_reset'] = m.memory.read(hb.UART_BASE + 0x24, 4).hex()
m.memory.write(hb.UART_BASE + 0x24, b'\x07\x00\x00\x00')
sb.reset()
out['ibrd_after_bus_reset'] = m.memory.read(hb.UART_BASE + 0x24, 4).hex()
pclk = timer.clock_in('pclk')
uclk = uart.clock_in('clk')
out['clocks'] = [pclk.hz, pclk.has_source, uclk.hz]
src = keep['clk']
out['src'] = [src.path, src.has_source, src.hz]
src.hz = 50_000_000
out['propagated'] = [pclk.hz, uclk.hz]
out['attach_after'] = outcome(m.attach, uart)
out['device_after'] = outcome(Device, 'pl011')
out['clock_after'] = outcome(m.clock, 'late', 1)
out['destroy_after'] = outcome(uart.destroy)
out['uart_alive'] = uart.realized
handles = [timer.handle, sb.handle, pclk.handle]
m.close()
out['closed'] = [timer.closed, sb.closed, pclk.closed,
                 [h.released for h in handles]]
print(json.dumps(out))
''')
    assert out == {
        'hook': {
            'no_machine_type': 'KeyError',
            'not_a_device': 'TypeError',
            'abstract': 'TypeError',
            'unknown_prop': 'UnknownPropertyError',
            'timer': ['cmsdk-apb-timer', '/machine/timer0', True, 1, 1],
            'uart': ['/machine/uart0', False, 1, 6],
            'intc': ['/machine/intc', 2],
            'prop_unknown': ['UnknownPropertyError', True, 'or-irq', 'nope'],
            'prop_get_unknown': 'UnknownPropertyError',
            'prop_type': 'TypeError',
            'prop_bool_for_int': 'TypeError',
            'prop_range': 'ValueError',
            'prop_negative': 'ValueError',
            'prop_set': [3, True, False],
            'prop_after_realize': 'ValueError',
            'prop_str_for_bool': 'TypeError',
            'attach_again': 'ValueError',
            'attach_taken_name': 'ValueError',
            'attach_bad_name': 'ValueError',
            'attach_not_device': 'TypeError',
            'i2c': [True, True],
            'child_bus': ['Bus', 'i2c', 'i2c-bus',
                          '/machine/unattached/device[0]/i2c'],
            'no_child_bus': 'KeyError',
            'sensor_on_sysbus': 'TypeError',
            'sensor_no_bus': 'ValueError',
            'sensor_address_range': 'ValueError',
            'bus_devices': ['/machine/sensor'],
            'sysbus_on_i2c': 'TypeError',
            'mmio_index': 'IndexError',
            'irq_index': 'IndexError',
            'mmio_not_sysbus': 'TypeError',
            'map_again': 'ValueError',
            'map_overlap': 'ValueError',
            'mmio': [hb.TIMER_BASE, 0x1000, True, hb.TIMER_BASE + 0x800],
            'map_unrealized': 'ValueError',
            'gpio_index': 'IndexError',
            'gpio_named': 'IndexError',
            'irq_bad_line': 'TypeError',
            'clock_unknown': 'KeyError',
            'clock_out_unknown': 'KeyError',
            'clock_taken': 'ValueError',
            'clock_hz_range': 'ValueError',
            'clock_connected': 'ValueError',
            'clock_driven_write': 'ValueError',
            'clock_not_input': 'TypeError',
            'clock_connected_twice': 'ValueError',
            'clock_after_realize': 'ValueError',
        },
        'sysbus': ['Bus', 'main-system-bus', '/machine/unattached/sysbus'],
        'sysbus_devices': ['/machine/timer0', '/machine/uart0'],
        'irq': '/machine/intc/unnamed-gpio-in[0]',
        'timer_pid0': '22000000',
        'ibrd': '05000000',
        'ibrd_after_reset': '00000000',
        'ibrd_after_bus_reset': '00000000',
        'clocks': [hb.SYSCLK_HZ, True, hb.SYSCLK_HZ],
        'src': ['/machine/sysclk', False, hb.SYSCLK_HZ],
        'propagated': [50_000_000, 50_000_000],
        'attach_after': 'RuntimeError',
        'device_after': 'RuntimeError',
        'clock_after': 'RuntimeError',
        'destroy_after': 'RuntimeError',
        'uart_alive': True,
        'closed': [True, True, True, [True, True, True]],
    }


def test_device_realize_failure():
    # U18 with U127: a device whose realize fails (a CMSDK timer without
    # its pclk).  qdev_realize() plugs it into the bus first, and the
    # bus's reference (bus_add_child()) is dropped only through
    # call_rcu() when the device leaves the bus: while the hook keeps
    # the BQL, the RCU thread cannot run, so the count stays one higher
    # (1 -> 2 for the low-level call, the U127 observation), and is back
    # to the handle's own reference once the RCU callbacks ran.  Not a
    # leak: attach neither drops that reference itself nor leaks it.
    # Machine.attach unparents (and so unplugs) the device before it
    # raises RealizeError, and D26 makes the failure fatal even though
    # build catches it.
    out = run_child(r'''
from pyqemu.board import Device
ext = None


def state(dev):
    return [dev.path, dev.realized,
            ext.qdev_get_parent_bus(dev.handle) is None,
            ext._refcount(dev.handle)]


def build(m):
    global ext
    ext = sys.modules['qemu._qemu_' + target]
    hook = {}
    hb.devices(m)
    # the low-level call of U127: QEMU parents it under /unattached
    # and unparents it again
    raw = Device('cmsdk-apb-timer')
    hook['raw_before'] = ext._refcount(raw.handle)
    sysbus = ext.sysbus_get_default()
    hook['raw'] = outcome(ext.qdev_realize, raw.handle, sysbus)
    ext.object_unref(sysbus)
    hook['raw_after'] = state(raw)
    ext._drain_call_rcu()
    hook['raw_drained'] = ext._refcount(raw.handle)
    hook['raw_poisoned'] = m._construction.poisoned
    raw.close()
    # Machine.attach, named: parented by the construction first
    for name in ('timer1', None):
        dev = Device('cmsdk-apb-timer')
        try:
            m.attach(dev, name=name)
            hook[str(name)] = 'ok'
        except ext.QEMUError as e:
            hook[str(name)] = [type(e).__name__, e.typename, e.path, str(e)]
        hook[f'{name}_after'] = state(dev)
        ext._drain_call_rcu()
        hook[f'{name}_drained'] = ext._refcount(dev.handle)
        # no retry into a device whose realize failed, even once fixed
        dev.clock_in('pclk').connect(m.clock(f'retry{name}', 1000))
        hook[f'{name}_retry'] = [outcome(m.attach, dev, name='timer2'),
                                 dev.path, dev.realized]
        dev.close()
    hook['name_free'] = 'timer1' in m.props
    hook['sysbus'] = [d.path for d in m.sysbus.devices]
    hook['poisoned'] = m._construction.poisoned
    out['hook'] = hook


try:
    Machine.local(target, build)
    out['result'] = 'ok'
except Exception as e:
    out['result'] = [type(e).__name__, isinstance(e, ext.ConstructionError),
                     type(e.__cause__).__name__, e.__cause__.path]
out['second_machine'] = outcome(Machine.local, target, hb.cpu_and_ram)
print(json.dumps(out))
''')
    pclk = 'CMSDK APB timer: pclk clock must be connected'
    assert out == {
        'hook': {
            'raw_before': 1,
            'raw': 'RealizeError',
            'raw_after': [None, False, True, 2],
            'raw_drained': 1,
            'raw_poisoned': False,
            'timer1': ['RealizeError', 'cmsdk-apb-timer', '/machine/timer1',
                       pclk],
            'timer1_after': [None, False, True, 2],
            'timer1_drained': 1,
            'timer1_retry': ['ValueError', None, False],
            'None': ['RealizeError', 'cmsdk-apb-timer', None, pclk],
            'None_after': [None, False, True, 2],
            'None_drained': 1,
            'None_retry': ['ValueError', None, False],
            'name_free': False,
            'sysbus': ['/machine/timer0', '/machine/uart0'],
            'poisoned': True,
        },
        'result': ['ConstructionError', True, 'RealizeError',
                   '/machine/timer1'],
        'second_machine': 'RuntimeError',
    }


def test_spawn_device_realize_failure():
    # D26 for a device in a spawned child: reported, exit 1
    ConstructionError = board().ConstructionError
    with pytest.raises(ConstructionError) as info:
        spawn('highlevel_build:failed_attach')
    err = info.value
    assert (err.error_type, err.cause, err.exitcode) == (
        'ConstructionError', 'RealizeError', 1)
    assert 'pclk clock must be connected' in str(err)
    assert not any(r in (err.output or '') for r in SANITIZER_REPORTS)
    with spawn('highlevel_build:devices') as p:
        names = {x['name'] for x in p.qmp('qom-list', path='/machine')}
        assert {'timer0', 'intc', 'uart0', 'sysclk'} <= names
    assert p.exitcode == 0
    assert not any(r in p.output for r in SANITIZER_REPORTS), p.output


def test_device_destroy():
    # U18: Device.destroy() inside the hook unmaps what its wrapper
    # mapped, unrealizes, unparents and releases; it refuses, before it
    # changes anything, while a connected IRQ or another wrapper's MMIO
    # mapping points at the device.  The machine then reaches
    # machine-ready (no unrealized device in the tree) and runs a reset.
    out = run_child(r'''
from pyqemu.board import Device
ext = None


def build(m):
    global ext
    ext = sys.modules['qemu._qemu_' + target]
    hook = {}
    clk, timer, intc, uart = hb.devices(m)
    uart.destroy()
    hook['uart'] = [uart.closed, outcome(lambda: uart.path),
                    ext.memory_region_overlap(hb.UART_BASE, 0x1000),
                    'uart0' in m.props]
    uart = Device('pl011')
    m.attach(uart, name='uart0')
    uart.mmio[0].map(hb.UART_BASE)
    # the timer's IRQ holds an input line of the or-irq
    hook['intc_connected'] = outcome(intc.destroy)
    hook['intc_still'] = [intc.path, intc.realized]
    timer.irq_out[0].connect(None)
    intc.destroy()
    hook['intc'] = [intc.closed, 'intc' in m.props]
    # a line the wrapper handed out is closed with it; a refused destroy
    # changes nothing, not even the wrapper's own lines
    intc2 = Device('or-irq', **{'num-lines': 2})
    m.attach(intc2)
    line = intc2.gpio_in(0)
    held = intc2.gpio_in(1)
    raw = ext.object_ref(held.handle)
    hook['line_refused'] = [outcome(intc2.destroy), line.closed,
                            held.closed, intc2.realized]
    ext.object_unref(raw)
    intc2.destroy()
    hook['line'] = [line.closed, held.closed]
    # a Bus.devices wrapper is a view: never destroyed or attached
    other = [d for d in m.sysbus.devices if d.path == '/machine/timer0'][0]
    hook['view_destroy'] = outcome(other.destroy)
    hook['view_attach'] = outcome(m.attach, other)
    # a mapping made through another wrapper is not undone (the second
    # guard, reached by lifting the view mark)
    other._view = False
    hook['other_mapping'] = outcome(other.destroy)
    other._view = True
    hook['timer_still'] = [timer.path, timer.mmio[0].mapped]
    timer.destroy()
    # the view stays a view once the device is gone (a stale wrapper)
    hook['stale_attach'] = outcome(m.attach, other)
    hook['stale_destroy'] = outcome(other.destroy)
    # the bus's and the old flat views' references go through call_rcu()
    hook['timer'] = [timer.closed, other.path, other.realized,
                     ext._refcount(other.handle) > 1]
    # the destroyed timer's input clock is quiet: a frequency change of
    # its source does not call into it
    clk.hz = 1_000_000
    ext._drain_call_rcu()
    hook['timer_drained'] = ext._refcount(other.handle)
    other.close()
    # a device that was never attached
    Device('pl011').destroy()
    out['hook'] = hook


m = Machine.local(target, build)
out['phase'] = m.phase
out['sysbus'] = [d.path for d in m.sysbus.devices]
# PL011 PID0 at 0xfe0 reads 0x11; nothing at the timer's address now
out['uart_pid0'] = m.memory.read(hb.UART_BASE + 0xfe0, 4).hex()
out['timer_gone'] = outcome(m.memory.read, hb.TIMER_BASE + 0xfe0, 4)
m.reset()
m.close()
print(json.dumps(out))
''')
    assert out == {
        'hook': {
            'uart': [True, 'ValueError', None, False],
            'intc_connected': 'RuntimeError',
            'intc_still': ['/machine/intc', True],
            'intc': [True, False],
            'line_refused': ['RuntimeError', False, False, True],
            'line': [True, True],
            'view_destroy': 'ValueError',
            'view_attach': 'ValueError',
            'other_mapping': 'RuntimeError',
            'timer_still': ['/machine/timer0', True],
            'stale_attach': 'ValueError',
            'stale_destroy': 'ValueError',
            'timer': [True, None, False, True],
            'timer_drained': 1,
        },
        'phase': 'ready',
        'sysbus': ['/machine/uart0'],
        'uart_pid0': '11000000',
        'timer_gone': 'MemoryAccessError',
    }


def test_device_guards():
    # U18 review: Device() refuses a CPU type (attach/destroy of one
    # would abort in QOM, and add_cpu owns the D26 rule); destroy()
    # refuses an embedded child and a device that provides a bus; only
    # a source clock of Machine.clock() takes hz=; a refused nested
    # Machine.local() inside build leaves Device() working.
    out = run_child(r"""
from pyqemu.board import Device
ext = None


def build(m):
    global ext
    ext = sys.modules['qemu._qemu_' + target]
    hook = {}
    hb.cpu_and_ram(m)
    hook['nested'] = outcome(Machine.local, target, hb.cpu_and_ram)
    intc = Device('or-irq')
    m.attach(intc, name='intc')
    hook['after_nested'] = [intc.path, intc.realized]
    try:
        Device(hb.CPU_TYPE)
        hook['cpu'] = 'ok'
    except TypeError as e:
        hook['cpu'] = ['TypeError', str(e)]
    hook['cpus'] = len(m.cpus)
    # nor is a CPU wrapped as a Device (attach/destroy never reach it)
    hook['wrap_cpu'] = outcome(Device._wrap, m, ext.qemu_get_cpu(0))
    # an SoC part: the GIC is an embedded child of the a15mpcore_priv
    mpcore = Device('a15mpcore_priv', **{'num-irq': 64})
    m.attach(mpcore, name='mpcore')
    gic = [d for d in m.sysbus.devices if d.path == '/machine/mpcore/gic'][0]
    hook['gic_view'] = [outcome(gic.destroy), outcome(m.attach, gic)]
    gic._view = False
    hook['gic_embedded'] = outcome(gic.destroy)
    gic._view = True
    hook['gic_alive'] = [gic.path, gic.realized]
    # a device that provides a bus
    i2c = Device('versatile_i2c')
    m.attach(i2c, name='i2c0')
    hook['bus_provider'] = [outcome(i2c.destroy), i2c.path, i2c.realized]
    # hz= only on a Machine.clock() source
    uart = Device('pl011')
    clk_in = uart.clock_in('clk')
    hook['input_hz'] = [outcome(setattr, clk_in, 'hz', 1000), clk_in.hz]
    sysctl = Device('stellaris-sys')
    clk_out = sysctl.clock_out('SYSCLK')
    hook['output_hz'] = [outcome(setattr, clk_out, 'hz', 1000), clk_out.hz]
    src = m.clock('src', 10)
    src.hz = 20
    hook['source_hz'] = src.hz
    clk_in.close()
    clk_out.close()
    uart.destroy()
    sysctl.destroy()
    out['hook'] = hook


m = Machine.local(target, build)
out['phase'] = m.phase
out['cpus'] = [c.path for c in m.cpus]
m.reset()
m.close()
print(json.dumps(out))
""")
    assert out == {
        'hook': {
            'nested': 'RuntimeError',
            'after_nested': ['/machine/intc', True],
            'cpu': ['TypeError', "'cortex-a15-arm-cpu' is a CPU type; use "
                                 "Machine.add_cpu()"],
            'cpus': 1,
            'wrap_cpu': 'TypeError',
            'gic_view': ['ValueError', 'ValueError'],
            'gic_embedded': 'RuntimeError',
            'gic_alive': ['/machine/mpcore/gic', True],
            'bus_provider': ['RuntimeError', '/machine/i2c0', True],
            'input_hz': ['ValueError', 0],
            'output_hz': ['ValueError', 0],
            'source_hz': 20,
        },
        'phase': 'ready',
        'cpus': ['/machine/cpu[0]'],
    }
