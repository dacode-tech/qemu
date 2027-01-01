#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# A machine built from a Python machine IR (U24, folding U283 and U285):
# pyqemu.construct's pure-Python half (alias resolution, overrides in
# tuple order with the merge report, the validation pass of every
# deferred rule, the construction plan, the signed qemu:D42 rules)
# and the lowering through pyqemu.board inside the pyqemu-board
# construction hook.  The machine scenario (construct_build.py) runs in
# a fresh child process: a Cortex-A15 boots an ELF program that QEMU's
# loader device puts in ROM (the reset PC is its entry), touches an
# SVD-backed register block with unmodelled registers (REG-UNMODELLED
# surfaced, not fatal), an all-unmodelled block (nregs == 0), a Python
# peripheral whose start value a construction hook merged, a raw
# firmware word, and powers off; the child checks the clocks (source,
# derived period multiplier, a device output clock through clock_out),
# the IRQ/GPIO wiring, the memory map (container, aliases of memory and
# of a device region, a prioritized overlay, unimp) and the hooks.
#
# Machine.local() initializes QEMU in its process, once, so the machine
# scenario runs in a child process that reports JSON and exits.  Run,
# with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_construct.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped.

import argparse
import atexit
import dataclasses
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
import construct_build as cb  # noqa: E402
from pyqemu import construct, dts  # noqa: E402
from pyqemu.construct import (  # noqa: E402
    ConstructionPlan, IRBuilder, prepare, resolve_aliases,
    validate_machine,
)
from pyqemu.ir import (  # noqa: E402
    AddressOverlapError, AliasEntry, AliasLookupError, BootSpec, ClockNode,
    ClockRef, DeviceNode, DirectBoot, DuplicateNameError, Field,
    FirmwareImage, Hook, InterruptController, IRQInput, IRQLink, IRQOutput,
    IRQRef, LinkRef, MachineIR, MemoryNode,
    MMIOMapping, NormalizeError, Override, OverrideError, PropExpr,
    Provenance, PythonImpl, Register, RegisterBlock, RegisterConflictError,
    RegisterSchemaError, SchemaError, SharedRAM, SourceRef,
    DtsCompileError, UnknownReferenceError,
    UnsupportedHookError, Access, BusNode, MMIOMapper, ViewNode,
)

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
TMP = tempfile.mkdtemp(prefix='pyqemu-construct-')
atexit.register(shutil.rmtree, TMP, True)
CPU = DeviceNode('cpu0', role='cpu', impl='qom', qom_type=cb.CPU_TYPE)


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenario uses an Arm CPU'
    return None


def ir():
    """The integration machine, without overrides (already applied)."""
    return prepare(cb.machine_ir(TMP)).machine


def mod(m, section, i, **kw):
    items = list(getattr(m, section))
    items[i] = dataclasses.replace(items[i], **kw)
    return dataclasses.replace(m, **{section: tuple(items)})


def dev_index(m, dev_id):
    return next(i for i, d in enumerate(m.devices) if d.id == dev_id)


def mem_index(m, mem_id):
    return next(i for i, n in enumerate(m.memory) if n.id == mem_id)


def with_dev(m, dev_id, **kw):
    return mod(m, 'devices', dev_index(m, dev_id), **kw)


def with_mem(m, mem_id, **kw):
    return mod(m, 'memory', mem_index(m, mem_id), **kw)


def add(m, section, *items):
    return dataclasses.replace(m, **{section: getattr(m, section) + items})


def raises(exc, fn, *args, contains=None, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc as e:
        if type(e) is not exc:
            raise AssertionError(f'{type(e).__name__}, not '
                                 f'{exc.__name__}: {e}') from e
        if contains is not None and contains not in str(e):
            raise AssertionError(f'{e!r} lacks {contains!r}') from e
        return e
    raise AssertionError(f'{exc.__name__} not raised')


# --- Pure Python: the plan ---------------------------------------------------

def test_plan():
    plan = prepare(cb.machine_ir(TMP))
    assert isinstance(plan, ConstructionPlan)
    assert plan.machine.overrides == ()
    # overrides applied in tuple order, reported (D38 machine target too)
    assert [(e.path, e.kind) for e in plan.report.entries] == [
        ('wdt.registers.CH[0].CFG', 'register'),
        ('clocks.sysclk', 'clock')]
    assert plan.machine.clocks[0].hz == cb.SYSCLK_HZ
    assert plan.devices[0] == 'cpu0'
    assert plan.devices.index('ssys') < plan.devices.index('uart0')
    assert plan.clocks == ('sysclk', 'refclk')
    assert plan.memory.index('ext') < plan.memory.index('scratch')
    assert plan.aliases == ('sram_win', 'wdt_win')
    assert plan.overlapping == {'memory.sram', 'memory.sram_hi'}
    assert plan.cpus == 1
    assert plan.machine_props == {'phandle-start': 0x100}
    # U283, qemu:D42 (D3: warn, not fail): REG-UNMODELLED are warnings
    codes = [(d.severity, d.code, d.at) for d in plan.diagnostics]
    assert ('warning', 'REG-UNMODELLED', 'wdt.registers.CNT') in codes
    assert ('warning', 'REG-UNMODELLED', 'ghost.registers.KEY') in codes
    assert all(d.severity == 'warning' for d in plan.diagnostics)
    assert plan.descriptors['ghost'].registers == ()      # nregs == 0
    assert plan.descriptors['wdt'].size == 0x100
    cfg = next(r for r in plan.descriptors['wdt'].registers
               if r.name == 'CH[0].CFG')
    assert cfg.reset == cb.CFG_RESET
    # the plan is frozen
    raises(dataclasses.FrozenInstanceError, setattr, plan, 'devices', ())
    # D67: ConstructionPlan.cpus counts the enabled role=cpu nodes
    two = add(ir(), 'devices', dataclasses.replace(CPU, id='cpu1'))
    plan2 = prepare(two)
    assert plan2.cpus == 2
    # IRBuilder prepares at once and gives the cpus= and props= options
    b = IRBuilder(cb.machine_ir(TMP), warn=None)
    assert b.local_options() == {'cpus': 1,
                                 'props': {'phandle-start': 0x100}}
    assert b.result is None


def test_valid_machine_warnings():
    m = ir()
    diags = validate_machine(m)
    assert diags == ()
    # a declared irq_out with no link: a warning, not an error
    m2 = dataclasses.replace(m, irq_links=m.irq_links[1:])
    (d,) = validate_machine(m2)
    assert (d.code, d.at) == ('IRQ-UNCONNECTED', 'devices.timer0')


def test_ids_and_hash():
    """qemu:D42: no '#' in any element id (addressable); QOM-safe names."""
    m = ir()
    blk = m.devices[dev_index(m, 'wdt')].registers
    cases = [
        with_dev(m, 'misc', id='mi#sc'),
        with_mem(m, 'boot', id='bo#ot'),
        mod(m, 'clocks', 0, id='sys#clk'),
        mod(m, 'buses', 0, id='sys#bus'),
        mod(m, 'controllers', 0, id='n#vic'),
        mod(m, 'irq_links', 0, id='t#irq'),
        with_dev(m, 'wdt', registers=dataclasses.replace(
            blk, registers=blk.registers[:1] + (dataclasses.replace(
                blk.registers[1], name='ST#ATUS'),) + blk.registers[2:])),
        with_dev(m, 'wdt', registers=dataclasses.replace(
            blk, registers=(dataclasses.replace(
                blk.registers[0], fields=(Field('E#N', 0, 1, Access.RW),)),)
            + blk.registers[1:])),
        with_dev(m, 'wdt', registers=dataclasses.replace(blk, id='B#LK')),
        with_dev(m, 'uart0', hooks=(Hook('h#1', 'construct', 'uart0',
                                         'construct_build:uart_props',
                                         'construct'),)),
        dataclasses.replace(m, hooks=(Hook('m#1', 'construct', 'timer0',
                                           'construct_build:x',
                                           'construct'),)),
    ]
    for case in cases:
        raises(SchemaError, validate_machine, case, contains='"#"')
    raises(SchemaError, validate_machine, with_dev(m, 'misc', id='a/b'))
    raises(SchemaError, validate_machine, dataclasses.replace(m, name='x y'))
    raises(SchemaError, validate_machine,
           dataclasses.replace(m, target='Arm'))
    # qemu:D42: an anonymous IRQ link is refused in the normalized IR
    raises(SchemaError, validate_machine, mod(m, 'irq_links', 0, id=None),
           contains='qemu:D42')
    # the overrides must be applied first
    raises(SchemaError, validate_machine, cb.machine_ir(TMP))


def test_duplicates():
    m = ir()
    raises(DuplicateNameError, validate_machine,
           add(m, 'memory', MemoryNode('boot', 'ram', 0x7000_0000, 0x1000)))
    raises(DuplicateNameError, validate_machine,
           add(m, 'devices', DeviceNode('misc', impl='unimp', mmio=(
               MMIOMapping(0, 0x7000_0000, 0x10),))))
    raises(DuplicateNameError, validate_machine,
           add(m, 'clocks', ClockNode('timer0', 'source', hz=1)))
    raises(DuplicateNameError, validate_machine,
           add(m, 'devices', DeviceNode('sram', impl='unimp', mmio=(
               MMIOMapping(0, 0x7000_0000, 0x10),))))
    raises(DuplicateNameError, validate_machine,
           add(m, 'devices', DeviceNode('memory.boot', impl='unimp', mmio=(
               MMIOMapping(0, 0x7000_0000, 0x10),))))
    raises(DuplicateNameError, validate_machine,
           add(m, 'devices', DeviceNode('firmware.0', impl='unimp', mmio=(
               MMIOMapping(0, 0x7000_0000, 0x10),))))
    raises(DuplicateNameError, validate_machine,
           with_dev(m, 'timer0', mmio=(MMIOMapping(0, cb.TIMER),
                                       MMIOMapping(0, 0x7000_0000))))
    raises(DuplicateNameError, validate_machine,
           with_dev(m, 'timer0', irq_out=(IRQOutput('irq', 0),
                                          IRQOutput('irq', 1))))
    blk = m.devices[dev_index(m, 'wdt')].registers
    raises(DuplicateNameError, validate_machine, with_dev(
        m, 'wdt', registers=dataclasses.replace(
            blk, registers=blk.registers + (dataclasses.replace(
                blk.registers[0], offset=0xf0),))))


def test_memory_rules():
    m = ir()
    # RAM/ROM base is a multiple of pyqemu's 4 KiB _REGION_ALIGN (the
    # offset in the container); the size is any positive int (U411)
    raises(SchemaError, validate_machine,
           with_mem(m, 'sram', base=0x2000_0800),
           contains='base must be a multiple of 0x1000')
    validate_machine(with_mem(m, 'scratch', size=0x800))
    validate_machine(with_mem(m, 'boot', size=0x800))
    # owner/kind rules
    raises(SchemaError, validate_machine, with_mem(m, 'sram', owner='wdt'))
    raises(SchemaError, validate_machine, with_mem(m, 'sram', kind='flash'))
    raises(SchemaError, validate_machine, with_mem(m, 'sram', read_only=True))
    raises(SchemaError, validate_machine,
           with_mem(m, 'sram_win', read_only=True))
    raises(SchemaError, validate_machine,
           with_mem(m, 'sram', base=_U64, size=0x1000), contains='wraps')
    # container: reference, kind, fit, cycle
    raises(UnknownReferenceError, validate_machine,
           with_mem(m, 'scratch', container='nope'))
    raises(SchemaError, validate_machine,
           with_mem(m, 'scratch', container='sram'), contains="'ram' node")
    raises(SchemaError, validate_machine,
           with_mem(m, 'scratch', base=0xf000, size=0x2000),
           contains='does not fit')
    raises(SchemaError, validate_machine,
           with_mem(m, 'ext', container='ext'), contains='cycle')
    # aliases: self, cycle, window, own container, unresolved
    raises(SchemaError, validate_machine,
           with_mem(m, 'sram_win', alias_of='sram_win'),
           contains='an alias of itself')
    m2 = add(m, 'memory', MemoryNode('a1', 'alias', 0x7000_0000, 0x1000,
                                     alias_of='a2'),
             MemoryNode('a2', 'alias', 0x7100_0000, 0x1000, alias_of='a1'))
    raises(SchemaError, validate_machine, m2, contains='cycle')
    raises(SchemaError, validate_machine,
           with_mem(m, 'sram_win', alias_offset=0xf800),
           contains='outside')
    m3 = add(m, 'memory', MemoryNode('loop', 'alias', 0x2000, 0x1000,
                                     alias_of='ext', container='ext'))
    raises(SchemaError, validate_machine, m3, contains='recurse')
    raises(UnknownReferenceError, validate_machine,
           with_mem(m, 'sram_win', alias_of='nope'))
    # a dangling reference a delete left in an untouched element (U285)
    res = prepare(cb.machine_ir(TMP), check_classes=False)
    gone = dataclasses.replace(res.machine, devices=tuple(
        d for d in res.machine.devices if d.id != 'wdt'))
    raises(UnknownReferenceError, validate_machine, gone,
           contains='wdt')
    # the window on a device region
    raises(SchemaError, validate_machine,
           with_dev(with_mem(m, 'wdt_win', size=0x200), 'wdt',
                    mmio=(MMIOMapping(0, cb.WDT, 0x100),)),
           contains='outside the device region')


_U64 = (1 << 64) - 1


def test_overlaps():
    m = ir()
    # equal priority: an error; distinct: allowed and recorded
    raises(AddressOverlapError, validate_machine,
           with_mem(m, 'sram_hi', priority=0))
    raises(AddressOverlapError, validate_machine,
           with_dev(m, 'misc', mmio=(MMIOMapping(0, cb.UART, 0x1000),)))
    raises(AddressOverlapError, validate_machine,
           add(m, 'memory', MemoryNode('s2', 'container', 0x1800, 0x1000,
                                       container='ext')))
    ok = with_dev(m, 'misc', mmio=(MMIOMapping(0, cb.UART, 0x1000,
                                               priority=-1000),))
    assert validate_machine(ok) == ()
    # a register block's size, known from its descriptor only, counts
    blocked = add(m, 'memory', MemoryNode('under', 'ram', cb.WDT, 0x1000))
    validate_machine(blocked)       # the wdt mapping has no size in the IR
    raises(AddressOverlapError, prepare, blocked)


def test_clock_rules():
    m = ir()
    raises(SchemaError, validate_machine, mod(m, 'clocks', 0, hz=1 << 32))
    raises(SchemaError, validate_machine, mod(m, 'clocks', 0, hz=None))
    raises(SchemaError, validate_machine, mod(m, 'clocks', 1, period_div=0))
    raises(SchemaError, validate_machine, mod(m, 'clocks', 1, period_mul=-1))
    raises(SchemaError, validate_machine, mod(m, 'clocks', 1, hz=5))
    raises(UnknownReferenceError, validate_machine,
           mod(m, 'clocks', 1, source='nope'))
    m2 = add(mod(m, 'clocks', 1, source='c2'), 'clocks',
             ClockNode('c2', 'derived', source='refclk'))
    raises(SchemaError, validate_machine, m2, contains='cycle')
    # clock_in references (U285): a clock, or a device and its output
    raises(UnknownReferenceError, validate_machine,
           with_dev(m, 'timer0', clock_in={'pclk': ClockRef(clock='nope')}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'timer0', clock_in={'pclk': ClockRef(
               clock='refclk', device='ssys')}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'timer0', clock_in={'pclk': ClockRef(device='ssys')}))
    raises(UnknownReferenceError, validate_machine,
           with_dev(m, 'timer0', clock_in={'pclk': ClockRef(
               device='nope', output='x')}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'timer0', clock_in={'pclk': ClockRef(
               device='wdt', output='x')}), contains='no output clock')
    raises(SchemaError, validate_machine,
           with_dev(m, 'ssys', clock_out={'sys': ''}))
    # a disabled device is not built: a reference to it is dangling
    raises(UnknownReferenceError, validate_machine,
           with_dev(m, 'ssys', enabled=False))


def test_device_rules():
    m = ir()
    raises(SchemaError, validate_machine, with_dev(m, 'timer0', impl=None),
           contains='alias table')
    raises(SchemaError, validate_machine,
           with_dev(m, 'timer0', qom_type=None))
    raises(SchemaError, validate_machine,
           with_dev(m, 'misc', qom_type='x'))
    # D67: a second CPU node is valid; the count is the enabled role=cpu
    # nodes: at least one (a 0-CPU IR is refused, not lowered with
    # cpus=0 and not left as the low-level empty machine) and at most 512
    validate_machine(add(m, 'devices', dataclasses.replace(CPU, id='cpu1')))
    raises(SchemaError, validate_machine,
           add(m, 'devices', *(dataclasses.replace(CPU, id=f'cpu{i}')
                               for i in range(1, 513))),
           contains='supports at most 512')
    no_cpu = dataclasses.replace(m, devices=tuple(
        d for d in m.devices if d.role != 'cpu'))
    raises(SchemaError, validate_machine, no_cpu, contains='CPU')
    raises(SchemaError, validate_machine,
           with_dev(m, 'cpu0', enabled=False), contains='CPU')
    raises(SchemaError, IRBuilder, no_cpu, warn=None)
    raises(SchemaError, validate_machine,
           with_dev(m, 'timer0', props={'x': 1.5}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'misc', props={'size': 1}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'misc', mmio=(MMIOMapping(0, cb.MISC),)))
    raises(SchemaError, validate_machine,
           with_dev(m, 'wdt', mmio=(MMIOMapping(1, cb.WDT),)))
    raises(SchemaError, validate_machine,
           with_dev(m, 'wdt', registers=dataclasses.replace(
               m.devices[dev_index(m, 'wdt')].registers, peripheral='x')))
    raises(UnknownReferenceError, validate_machine,
           with_dev(m, 'uart0', bus='nope'))
    raises(SchemaError, validate_machine,
           add(with_dev(m, 'misc', bus='i2c'), 'buses',
               BusNode('i2c', 'i2c-bus', provider='uart0',
                       local_name='i2c')), contains='sysbus device')
    raises(UnknownReferenceError, validate_machine,
           add(m, 'buses', BusNode('i2c', 'i2c-bus', provider='nope')))
    raises(SchemaError, validate_machine,
           with_dev(m, 'cpu0', mmio=(MMIOMapping(0, 0x7000_0000),)))
    # a provided bus names its local_name: no invented default
    raises(SchemaError, validate_machine,
           add(m, 'buses', BusNode('i2c', 'i2c-bus', provider='uart0')),
           contains='local_name')
    validate_machine(add(m, 'buses', BusNode('i2c', 'i2c-bus',
                                             provider='uart0',
                                             local_name='i2c')))
    # a Python peripheral (qemu:D45): irq_out by its sysbus IRQ index,
    # an int line; a declared output no link uses is a warning; no
    # clocks, no irq_in
    (d,) = validate_machine(with_dev(m, 'counter0', irq_out=(
        IRQOutput('irq', 0),)))
    assert (d.code, d.at) == ('IRQ-UNCONNECTED', 'devices.counter0')
    for line in ('irq[0]', 'irq', construct.MAX_IRQ_OUTPUTS, -1, True):
        raises(SchemaError, validate_machine,
               with_dev(m, 'counter0', irq_out=(IRQOutput('irq', line),)))
    raises(SchemaError, validate_machine,
           with_dev(m, 'counter0', irq_out=(IRQOutput('irq', 'irq[0]'),)),
           contains='sysbus IRQ output index')
    raises(SchemaError, validate_machine,
           with_dev(m, 'counter0', irq_in=(IRQInput('irq', 0),)))
    # U393: a Python node has clock ports, checked against its class
    # (CLOCK_INPUTS/CLOCK_OUTPUTS) when prepare imports it
    validate_machine(with_dev(m, 'counter0',
                              clock_in={'c': ClockRef(clock='sysclk')}))
    validate_machine(with_dev(m, 'counter0', clock_out={'c': 'C'}))
    raises(SchemaError, prepare,
           with_dev(m, 'counter0', clock_in={'c': ClockRef(clock='sysclk')}),
           contains='CLOCK_INPUTS')
    raises(SchemaError, prepare,
           with_dev(m, 'counter0', clock_out={'c': 'C'}),
           contains='CLOCK_OUTPUTS')
    # svd_stub and unimp still have no IRQ output
    for dev_id in ('wdt', 'misc'):
        raises(SchemaError, validate_machine,
               with_dev(m, dev_id, irq_out=(IRQOutput('irq', 0),)),
               contains='has no IRQ output')
    # mmio.container references (U285)
    raises(UnknownReferenceError, validate_machine,
           with_dev(m, 'misc', mmio=(MMIOMapping(0, 0, 0x10,
                                                 container='nope'),)))
    raises(SchemaError, validate_machine,
           with_dev(m, 'misc', mmio=(MMIOMapping(0, 0, 0x10,
                                                 container='sram'),)))
    raises(SchemaError, validate_machine,
           with_dev(m, 'misc', mmio=(MMIOMapping(0, 0xfff8, 0x10,
                                                 container='ext'),)))


def _armv7m_ir(**kw):
    """A minimal M-profile machine: an armv7m node, no role=cpu node."""
    node = DeviceNode(
        'armv7m', role='soc', impl='qom', qom_type='armv7m',
        props={'cpu-type': 'cortex-m0-arm-cpu', 'num-irq': 32},
        links={'memory': LinkRef(view='m0')},
        clock_in={'cpuclk': ClockRef(clock='sysclk')})
    node = dataclasses.replace(node, **kw)
    return MachineIR(
        name='m0', target='arm',
        memory=(MemoryNode('flash', 'rom', 0, 0x1000),),
        views=(ViewNode('m0', 'system'),),
        clocks=(ClockNode('sysclk', 'source', hz=16_000_000),),
        devices=(node,))


def test_armv7m_node():
    """U506: an armv7m node counts as one CPU and needs its inputs."""
    plan = prepare(_armv7m_ir())
    assert plan.cpus == 1 and plan.devices == ('armv7m',), plan
    assert IRBuilder(plan, warn=None).local_options() == {'cpus': 1}
    # beside a role=cpu node: two CPUs
    two = dataclasses.replace(_armv7m_ir(), devices=_armv7m_ir().devices +
                              (dataclasses.replace(CPU, id='cpu0'),))
    assert prepare(two).cpus == 2
    # a disabled one is no CPU
    raises(SchemaError, validate_machine, _armv7m_ir(enabled=False),
           contains='armv7m')
    raises(SchemaError, validate_machine, _armv7m_ir(role='cpu'),
           contains='creates its CPU itself')
    raises(SchemaError, validate_machine, _armv7m_ir(props={'num-irq': 32}),
           contains="'cpu-type'")
    raises(SchemaError, validate_machine, _armv7m_ir(links={}),
           contains="'memory' link")
    raises(SchemaError, validate_machine, _armv7m_ir(clock_in={}),
           contains="'cpuclk' input clock")
    # an entry CPU is a role=cpu node: the armv7m node is not one
    raises(SchemaError, validate_machine, dataclasses.replace(
        _armv7m_ir(), firmware=(FirmwareImage(
            cb.__file__, 'raw', cpu='armv7m', load_address=0x100,
            provenance=Provenance('ir', 't', 't')),)),
           contains='not a CPU')


def test_bus_address():
    """qemu:D43: bus_address validated against the bus kind's property."""
    m = prepare(cb.bus_address_ir()).machine
    validate_machine(m)
    i2c = 'rtc'

    def bad(contains, **kw):
        raises(SchemaError, validate_machine, with_dev(m, i2c, **kw),
               contains=contains)
    # an int in [0, 0xffffffff], not a bool
    bad('[0, 0xffffffff]', bus_address=-1)
    bad('[0, 0xffffffff]', bus_address=1 << 32)
    bad('[0, 0xffffffff]', bus_address=True)
    bad('[0, 0xffffffff]', bus_address='0x68')
    # within the property's range (uint8)
    bad('out of range', bus_address=0x100)
    validate_machine(with_dev(m, i2c, bus_address=0xff))
    validate_machine(with_dev(m, i2c, bus_address=0))
    # needs a bus, and not a sysbus
    bad('needs a bus', bus=None)
    sysbus = add(m, 'buses', BusNode('sb', 'sysbus'))
    raises(SchemaError, validate_machine, with_dev(sysbus, i2c, bus='sb'),
           contains='sysbus')
    # a bus kind without a convention
    usb = add(m, 'buses', BusNode('u', 'usb-bus', provider='i2c_ctl',
                                  local_name='usb'))
    raises(SchemaError, validate_machine, with_dev(usb, i2c, bus='u'),
           contains='no bus_address convention')
    # the property set twice
    bad('both set', props={'address': 0x50})
    validate_machine(with_dev(m, i2c, props={'other': 1}))
    # every spelling of the table
    for kind in ('i2c', 'i2c-bus', 'ssi', 'SSI', 'spi'):
        validate_machine(mod(m, 'buses', 0, kind=kind))
    assert construct._BUS_ADDRESS['i2c-bus'] == ('address', 0xff)
    assert construct._BUS_ADDRESS['SSI'] == ('cs', 0xff)
    # a CPU has no bus; python/svd_stub/unimp nodes only sit on a sysbus
    base = ir()
    raises(SchemaError, validate_machine,
           with_dev(base, 'cpu0', bus_address=1), contains='bus')
    raises(SchemaError, validate_machine,
           with_dev(base, 'counter0', bus_address=1), contains='needs a bus')
    raises(SchemaError, validate_machine,
           with_dev(base, 'uart0', bus_address=0x50), contains='sysbus')


class _FakeDevice:
    """Stands for pyqemu.board.Device in the pure-Python hook tests."""

    def __init__(self, realized=False, path=None):
        self.realized = realized
        self.path = path


def test_construct_result():
    """qemu:D43: what a construct(ctx) return does, without QEMU."""
    plan = prepare(cb.machine_ir(TMP))
    nodes = {d.id: d for d in plan.machine.devices}
    binding = {b.hook.id: b for b in plan.hooks}
    res = construct._construct_result
    b = binding['uart_props']
    uart, counter = nodes['uart0'], nodes['counter0']
    # None: unchanged
    assert res(uart, None, None, b, None, _FakeDevice) == (uart, None)
    # a mapping updates props (qom) or python.init (python)
    n, d = res(uart, None, {'migrate-clk': True, 'x': 'y'}, b, None,
               _FakeDevice)
    assert d is None and dict(n.props) == {'migrate-clk': True, 'x': 'y'}
    n, _ = res(counter, None, {'start': 9, 'more': None}, b, None,
               _FakeDevice)
    assert dict(n.python.init) == {'start': 9, 'more': None}
    assert dict(n.props) == {}
    raises(SchemaError, res, uart, None, {'x': None}, b, None, _FakeDevice)
    raises(SchemaError, res, uart, None, {'x': 1.5}, b, None, _FakeDevice)
    raises(SchemaError, res, uart, None, {'': 1}, b, None, _FakeDevice)
    # a mapping may not set the bus_address property as well
    ba = prepare(cb.bus_address_ir())
    rtc = next(d for d in ba.machine.devices if d.id == 'rtc')
    raises(SchemaError, res, rtc, None, {'address': 1}, b,
           ba.machine.buses[0], _FakeDevice, contains='both set')
    # a constructed device: qom only, unattached, once
    dev = _FakeDevice()
    assert res(uart, None, dev, b, None, _FakeDevice) == (uart, dev)
    raises(SchemaError, res, counter, None, dev, b, None, _FakeDevice,
           contains='only a qom node')
    raises(SchemaError, res, uart, None, _FakeDevice(realized=True), b,
           None, _FakeDevice, contains='unrealized')
    raises(SchemaError, res, uart, None, _FakeDevice(path='/machine/x'), b,
           None, _FakeDevice, contains='unparented')
    # after a constructed device: None is fine, a mapping or another
    # device is not
    assert res(uart, dev, None, b, None, _FakeDevice) == (uart, dev)
    raises(SchemaError, res, uart, dev, {'x': 1}, b, None, _FakeDevice,
           contains='after a hook constructed')
    raises(SchemaError, res, uart, dev, _FakeDevice(), b, None, _FakeDevice,
           contains='already')
    # anything else
    for bad in (1, 'dev', ['x'], True):
        raises(SchemaError, res, uart, None, bad, b, None, _FakeDevice,
               contains='None, a mapping or')


def test_register_rules():
    m = ir()
    blk = m.devices[dev_index(m, 'wdt')].registers
    r0 = blk.registers[0]

    def regs(*rs):
        return with_dev(m, 'wdt', registers=dataclasses.replace(
            blk, registers=rs + blk.registers[1:]))
    raises(RegisterSchemaError, validate_machine,
           regs(dataclasses.replace(r0, width=12)))
    raises(RegisterSchemaError, validate_machine,
           regs(dataclasses.replace(r0, reset=1 << 32)))
    raises(RegisterSchemaError, validate_machine,
           regs(dataclasses.replace(r0, fields=(Field('X', 30, 4,
                                                      Access.RW),))))
    raises(RegisterConflictError, validate_machine,
           regs(dataclasses.replace(r0, fields=(
               Field('X', 0, 4, Access.RW), Field('Y', 2, 4, Access.RW)))))
    raises(RegisterConflictError, validate_machine,
           regs(r0, dataclasses.replace(r0, name='OVER', offset=0x2)))
    raises(NormalizeError, validate_machine,
           regs(dataclasses.replace(r0, dim=2, dim_increment=4)))
    raises(NormalizeError, validate_machine,
           regs(dataclasses.replace(r0, derived_from='X')))
    # an unmapped block with absolute address blocks: the origin is
    # never guessed
    unmapped = with_dev(with_mem(m, 'wdt_win', alias_of='sram'), 'wdt',
                        mmio=())
    raises(RegisterSchemaError, prepare, unmapped, contains='origin')


def test_irq_rules():
    m = ir()

    def link(i, **kw):
        return mod(m, 'irq_links', i, **kw)
    # U455: invert (an active-low line) is a bool
    validate_machine(link(0, invert=True))
    raises(SchemaError, validate_machine, link(0, invert=1),
           contains='invert must be a bool')
    raises(UnknownReferenceError, validate_machine,
           link(0, source=IRQRef('nope', 0)))
    raises(UnknownReferenceError, validate_machine,
           link(0, source=IRQRef('timer0', 'nope')))
    raises(UnknownReferenceError, validate_machine,
           link(0, target=IRQRef('intc', 'nope')))
    # line ranges against the controller and the declared outputs
    raises(SchemaError, validate_machine, link(1, target=IRQRef('intc', 2)),
           contains="controller's 2 lines")
    raises(SchemaError, validate_machine, link(1, source=IRQRef('uart0', 3)),
           contains='declared source lines')
    raises(SchemaError, validate_machine,
           link(0, source=IRQRef('timer0', -1)))
    raises(SchemaError, validate_machine,
           link(0, source=IRQRef('timer0', 0, kind='wire')))
    # kinds of device; a Python source (qemu:D45) is a declared sysbus
    # IRQ output, by number or by its local name, kind "irq" only
    raises(SchemaError, validate_machine,
           link(0, source=IRQRef('counter0', 0)), contains='out of range')
    mp = with_dev(m, 'counter0', irq_out=(IRQOutput('done', 1),))
    for src in (IRQRef('counter0', 'done'), IRQRef('counter0', 1)):
        (d,) = validate_machine(mod(mp, 'irq_links', 1, source=src))
        assert (d.code, d.at) == ('IRQ-UNCONNECTED', 'devices.uart0'), d
    raises(SchemaError, validate_machine, mod(mp, 'irq_links', 1, source=(
        IRQRef('counter0', 'done', kind='gpio'))), contains='qemu:D45')
    raises(SchemaError, validate_machine, mod(mp, 'irq_links', 1, source=(
        IRQRef('counter0', 1, kind='gpio'))), contains='qemu:D45')
    raises(UnknownReferenceError, validate_machine,
           mod(mp, 'irq_links', 1, source=IRQRef('counter0', 'nope')))
    raises(SchemaError, validate_machine,
           mod(mp, 'irq_links', 1, source=IRQRef('counter0', 2)),
           contains='out of range')
    # one input per output line, by name or number
    raises(SchemaError, validate_machine, add(
        mod(mp, 'irq_links', 1, source=IRQRef('counter0', 'done')),
        'irq_links', IRQLink('again', IRQRef('counter0', 1),
                             IRQRef('intc', 0))), contains='splitter')
    # a Python peripheral has no input line yet (U300)
    raises(SchemaError, validate_machine,
           mod(mp, 'irq_links', 2, target=IRQRef('counter0', 0)))
    raises(SchemaError, validate_machine, link(0, source=IRQRef('wdt', 0)))
    raises(SchemaError, validate_machine, link(0, target=IRQRef('misc', 0)))
    raises(SchemaError, validate_machine, link(0, source=IRQRef('cpu0', 0)))
    # one input per output line
    raises(SchemaError, validate_machine,
           add(m, 'irq_links', IRQLink('again', IRQRef('uart0', 0),
                                       IRQRef('intc', 0))),
           contains='splitter')
    # a GPIO line by NAME[N] is accepted
    md = with_dev(with_dev(m, 'ssys', irq_out=(IRQOutput('x', 'x[0]'),)),
                  'cpu0', irq_in=(IRQInput('irq', 0), IRQInput('y', 'y[1]')))
    ok = add(md, 'irq_links', IRQLink('g', IRQRef('ssys', 'x[0]', 'gpio'),
                                     IRQRef('cpu0', 'y[1]', 'gpio')))
    validate_machine(ok)
    raises(UnknownReferenceError, validate_machine,
           add(md, 'irq_links', IRQLink('g', IRQRef('ssys', 'z[0]', 'gpio'),
                                        IRQRef('cpu0', 'y'))))
    # U285 line ranges: an undeclared numbered line is out of range
    for bad in (link(0, source=IRQRef('timer0', 1)),
                link(2, target=IRQRef('cpu0', 1)),
                link(2, source=IRQRef('intc', 1, kind='gpio')),
                link(1, target=IRQRef('ssys', 0)),
                link(1, source=IRQRef('ssys', 0))):
        raises(SchemaError, validate_machine, bad, contains='out of range')
    # controller rules
    raises(UnknownReferenceError, validate_machine,
           mod(m, 'controllers', 0, device='nope'))
    raises(SchemaError, validate_machine,
           mod(m, 'controllers', 0, num_lines=0))
    raises(SchemaError, validate_machine,
           mod(m, 'controllers', 0, line_names=('a', 'a')))


def test_firmware_rules():
    m = ir()
    elf, raw = m.firmware

    def fw(*f):
        return dataclasses.replace(m, firmware=f)
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(elf, path='/nonexistent/x.elf')))
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(elf, load_address=0x100)))
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(raw, load_address=None)))
    raises(SchemaError, validate_machine, fw(FirmwareImage(
        raw.path, 'elf', cb.PROV)), contains='not an ELF')
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(raw, load_address=0x7000_0000)),
           contains='RAM or ROM')
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(raw, load_address=0x1000_0000 - 2)))
    raises(UnknownReferenceError, validate_machine,
           fw(dataclasses.replace(elf, cpu='nope')))
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(elf, cpu='timer0')))
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(raw, load_address=0, cpu='cpu0')))
    raises(SchemaError, validate_machine, fw(dataclasses.replace(
        raw, format='bin')))
    # raw through an alias of RAM is accepted
    validate_machine(fw(dataclasses.replace(raw, load_address=0x3000_0000)))
    # an ELF of another class/machine than the target runs
    x86 = os.path.join(TMP, 'x86.elf')
    with open(x86, 'wb') as fh:
        fh.write(b'\x7fELF\x02\x01\x01' + bytes(11) +
                 (62).to_bytes(2, 'little') + bytes(44))
    raises(SchemaError, validate_machine, fw(dataclasses.replace(
        elf, path=x86)), contains='does not run on')
    a64 = os.path.join(TMP, 'a64-class1.elf')   # EM_AARCH64, ELFCLASS32
    with open(a64, 'wb') as fh:
        fh.write(b'\x7fELF\x01\x01\x01' + bytes(11) +
                 (183).to_bytes(2, 'little') + bytes(32))
    raises(SchemaError, validate_machine, fw(dataclasses.replace(
        elf, path=a64)), contains='does not run on')
    # a target with no known ELF class/machine
    raises(SchemaError, validate_machine, dataclasses.replace(
        m, target='sparc', firmware=(elf,)), contains='no ELF class')
    # machine props: D27 names and types only
    raises(SchemaError, validate_machine,
           dataclasses.replace(m, props={'kernel': 'x'}))
    raises(SchemaError, validate_machine,
           dataclasses.replace(m, props={'mem-merge': 1}))


def test_overrides_split():
    """qemu:D42: OverrideError for target/op/allowlist and OC8 values."""
    base = cb.machine_ir(TMP)
    prov = cb.OVR

    def ov(*o):
        return dataclasses.replace(base, overrides=base.overrides + o)
    raises(OverrideError, prepare, ov(Override('nope', 'merge', {'x': 1},
                                               'r', prov)))
    raises(OverrideError, prepare, ov(Override('timer0', 'merge',
                                               {'impl': 'unimp'}, 'r', prov)))
    raises(OverrideError, prepare, ov(Override('timer0', 'frob', None, 'r',
                                               prov)))
    # an OC8 key's bad value stays OverrideError (qemu:D42)
    raises(OverrideError, prepare, ov(Override('timer0', 'merge',
                                               {'props': {'x': 1.5}}, 'r',
                                               prov)))
    raises(OverrideError, prepare, ov(Override('wdt.CTRL', 'merge',
                                               {'reset': -1}, 'r', prov)))
    # a D38 target's bad value is SchemaError, a device clock_out too
    raises(SchemaError, prepare, ov(Override('ssys', 'merge',
                                             {'clock_out': {'a': 1}}, 'r',
                                             prov)))
    raises(SchemaError, prepare, ov(Override('clocks.refclk', 'merge',
                                             {'period_div': 0}, 'r', prov)))
    # an anonymous link is not addable (OverrideError, qemu:D42)
    raises(OverrideError, prepare, ov(Override(
        'irq_links.x', 'add', IRQLink(None, IRQRef('uart0', 1),
                                      IRQRef('intc', 1)), 'r', prov)))
    # an override that leaves a valid IR is applied before validation,
    # one that breaks a rule of the validation pass fails there
    raises(AddressOverlapError, prepare, ov(Override(
        'memory.sram_hi', 'merge', {'priority': 0}, 'r', prov)))
    raises(SchemaError, prepare, ov(Override(
        'memory.sram', 'merge', {'base': 0x2000_0800}, 'r', prov)),
        contains='base must be a multiple of 0x1000')
    # delete leaves a dangling untouched reference: the validation pass
    raises(UnknownReferenceError, prepare, ov(Override(
        'ssys', 'delete', None, 'r', prov)), contains='ssys')
    # a device id with '#' through an override add (qemu:D42)
    raises(SchemaError, prepare, ov(Override(
        'x#y', 'add', DeviceNode('x#y', impl='unimp'), 'r', prov)))
    # the clock_out map (qemu:D42) changed by a D38 device merge
    plan = prepare(ov(Override('ssys', 'merge',
                               {'clock_out': {'core': 'SYSCLK'}}, 'r', prov),
                      Override('uart0', 'merge', {'clock_in': {
                          'clk': ClockRef(device='ssys', output='core')}},
                          'r', prov)))
    assert dict(plan.machine.devices[dev_index(plan.machine,
                                               'ssys')].clock_out) == {
        'sys': 'SYSCLK', 'core': 'SYSCLK'}
    # qemu:D45: irq_out of a Python node through the device merge key;
    # a second merge replaces the entry of the same name
    c0 = base.devices[dev_index(base, 'counter0')]
    pbase = with_dev(base, 'counter0', python=PythonImpl(
        'construct_build:IrqCounter', {'start': 0}), hooks=c0.hooks[:1])

    def pov(*o):
        return dataclasses.replace(pbase, overrides=pbase.overrides + o)

    def irq(*outs):
        return Override('counter0', 'merge', {'irq_out': outs}, 'r', prov)
    plan = prepare(pov(irq(IRQOutput('done', 0)), irq(IRQOutput('done', 1)),
                       Override('irq_links.pirq', 'add', IRQLink(
                           'pirq', IRQRef('counter0', 'done'),
                           IRQRef('spare', 0)), 'r', prov),
                       Override('spare', 'merge', {'irq_in': (
                           IRQInput('in', 0),)}, 'r', prov)))
    node = plan.machine.devices[dev_index(plan.machine, 'counter0')]
    assert node.irq_out == (IRQOutput('done', 1),), node.irq_out
    assert not any(d.code == 'IRQ-UNCONNECTED' and d.at == 'devices.counter0'
                   for d in plan.diagnostics)
    # a bad OC8 value is OverrideError; a well-typed value the python
    # node cannot have, or a line the class lacks, leaves an invalid IR
    raises(OverrideError, prepare, pov(Override(
        'counter0', 'merge', {'irq_out': (1,)}, 'r', prov)))
    raises(SchemaError, prepare, pov(irq(IRQOutput('done', 'x[0]'))),
           contains='sysbus IRQ output index')
    raises(SchemaError, prepare, pov(irq(IRQOutput('done', 2))),
           contains='IRQ_OUTPUTS')


def test_hook_rules():
    m = ir()
    # a runtime register hook on a QOM device has no C surface
    bad = with_dev(m, 'timer0', registers=RegisterBlock(
        'T', 'timer0', 'little', 32, registers=(
            Register('R', 0, 32, Access.RW, 0, 0xffffffff),)), hooks=(
        Hook('rt', 'runtime', 'timer0.R', 'construct_build:x', 'observe'),))
    raises(UnsupportedHookError, prepare, bad)
    # qemu:D43: a construction hook has mode "construct"; the old
    # construct-phase modes are refused, as is "construct" at runtime
    for mode in ('before', 'merge', 'replace', 'after', 'observe'):
        raises(UnsupportedHookError, prepare, with_dev(m, 'uart0', hooks=(
            Hook('old', 'construct', 'uart0', 'construct_build:uart_props',
                 mode),)))
    raises(UnsupportedHookError, prepare, with_dev(m, 'counter0', hooks=(
        Hook('rc', 'runtime', 'counter0', 'construct_build:Counter.read',
             'construct'),)))
    # a construction hook targets a qom or python device, not the CPU
    raises(UnsupportedHookError, prepare, with_dev(m, 'misc', hooks=(
        Hook('mg', 'construct', 'misc', 'construct_build:pick_start',
             'construct'),)), contains='only a qom or python')
    raises(UnsupportedHookError, prepare, with_dev(m, 'wdt', hooks=(
        Hook('sv', 'construct', 'wdt', 'construct_build:x',
             'construct'),)), contains='only a qom or python')
    raises(UnsupportedHookError, prepare, with_dev(m, 'cpu0', hooks=(
        Hook('rp', 'construct', 'cpu0', 'construct_build:x', 'construct'),)))
    raises(UnsupportedHookError, prepare, with_dev(m, 'wdt', hooks=(
        Hook('rg', 'construct', 'wdt.CTRL', 'construct_build:x',
             'construct'),)), contains='targets a register')
    # several on one device: all bound, in plan order
    plan = prepare(cb.machine_ir(TMP))
    assert [b.hook.id for b in plan.hooks if b.device == 'spare'] == [
        'spare_build', 'spare_seen']
    # a machine runtime hook (validate_hooks)
    raises(UnsupportedHookError, prepare, dataclasses.replace(m, hooks=(
        Hook('rt', 'runtime', 'timer0', 'construct_build:x', 'observe'),)))
    # Python class regions against mmio
    raises(SchemaError, prepare, with_dev(m, 'counter0', mmio=(
        MMIOMapping(0, cb.COUNTER, 0x20),)))
    raises(SchemaError, prepare, with_dev(m, 'counter0', mmio=(
        MMIOMapping(1, cb.COUNTER),)))
    raises(UnknownReferenceError, prepare, with_dev(
        m, 'counter0', python=PythonImpl('construct_build:Nope'), hooks=()))
    raises(SchemaError, prepare, with_dev(
        m, 'counter0', python=PythonImpl('construct_build:Hook'), hooks=()))
    # qemu:D45: declared irq_out lines below the class's IRQ_OUTPUTS
    # (Counter has none, IrqCounter two)
    raises(SchemaError, prepare, with_dev(m, 'counter0', irq_out=(
        IRQOutput('done', 0),)), contains='IRQ_OUTPUTS')
    # (without the runtime hook bound to Counter.read)
    c0 = m.devices[dev_index(m, 'counter0')]
    irqc = with_dev(m, 'counter0', python=PythonImpl(
        'construct_build:IrqCounter', {'start': 0}), hooks=c0.hooks[:1])
    plan = prepare(with_dev(irqc, 'counter0', irq_out=(
        IRQOutput('spare', 0), IRQOutput('done', 1))))
    assert ('IRQ-UNCONNECTED', 'devices.counter0') in [
        (d.code, d.at) for d in plan.diagnostics]
    late = with_dev(irqc, 'counter0', irq_out=(IRQOutput('done', 2),))
    raises(SchemaError, prepare, late, contains='has 2 IRQ outputs')
    # without check_classes the build checks it (test_python_irq_machine)
    prepare(late, check_classes=False)


def test_aliases():
    m = ir()
    node = DeviceNode('t2', compatible=('acme,timer', 'arm,cmsdk-timer'),
                      clock_in={'pclk': ClockRef(clock='refclk')},
                      mmio=(MMIOMapping(0, 0x4002_0000),))
    table = {'arm,cmsdk-timer': AliasEntry(
        'arm,cmsdk-timer', 'qom', qom_type='cmsdk-apb-timer',
        props={'x': PropExpr(source='dts:x')},
        mmio=(MMIOMapper(0),))}
    out, diags = resolve_aliases(add(m, 'devices', node), table)
    t2 = out.devices[-1]
    assert (t2.impl, t2.qom_type) == ('qom', 'cmsdk-apb-timer')
    assert [d.code for d in diags] == ['ALIAS-MAPPER-UNUSED']
    raises(AliasLookupError, resolve_aliases, add(m, 'devices', node), {})
    out, diags = resolve_aliases(add(m, 'devices', dataclasses.replace(
        node, mmio=(MMIOMapping(0, 0x4002_0000, 0x100),))), {},
        allow_fallback=True)
    assert out.devices[-1].impl == 'unimp'
    assert diags[0].code == 'ALIAS-FALLBACK'
    two = dict(table)
    two['acme,timer'] = AliasEntry('acme,timer', 'unimp')
    raises(AliasLookupError, resolve_aliases, add(m, 'devices', node), two,
           contains='ambiguous')
    raises(AliasLookupError, resolve_aliases, m, (
        AliasEntry('a', 'unimp'), AliasEntry('a', 'unimp')))
    raises(AliasLookupError, resolve_aliases, m, {'b': AliasEntry(
        'a', 'unimp')})
    # prepare resolves aliases too
    plan = prepare(add(m, 'devices', node), table)
    assert 't2' in plan.devices


def test_alias_recursion():
    """An alias reaching its own container through another alias."""
    m = ir()
    # a2 in c2 shows alias b2, which shows c2
    m2 = add(m, 'memory',
             MemoryNode('c2', 'container', 0x7000_0000, 0x10000),
             MemoryNode('a2', 'alias', 0x0, 0x1000, alias_of='b2',
                        container='c2'),
             MemoryNode('b2', 'alias', 0x7100_0000, 0x1000, alias_of='c2'))
    raises(SchemaError, validate_machine, m2, contains='render cycle')
    # A1 in ext shows B1, an alias of ext
    m3 = add(m, 'memory',
             MemoryNode('A1', 'alias', 0x4000, 0x1000, alias_of='B1',
                        container='ext'),
             MemoryNode('B1', 'alias', 0x7200_0000, 0x1000, alias_of='ext'))
    raises(SchemaError, validate_machine, m3, contains='render cycle')
    # the same chain outside the container is fine
    validate_machine(add(m, 'memory', MemoryNode(
        'B1', 'alias', 0x7200_0000, 0x1000, alias_of='ext')))


def test_device_alias_window():
    """An alias of a device region: region 0, and the resolved size."""
    m = ir()
    # the wdt mapping states no size; its descriptor's 0x100 counts
    raises(SchemaError, prepare, with_mem(m, 'wdt_win', size=0x200),
           contains='outside the device region')
    # a region that is not 0 is not what the alias shows
    raises(SchemaError, validate_machine, with_dev(
        m, 'wdt', mmio=()), contains='region 0')
    # a QOM device region of unknown size is refused by prepare
    m2 = with_mem(m, 'wdt_win', alias_of='timer0')
    validate_machine(m2)
    raises(SchemaError, prepare, m2, contains='unknown')


def test_construct_outside_hook():
    """construct_from_ir refuses a machine outside its hook."""
    class Fake:
        def _check_hook(self, what):
            raise RuntimeError(f'{what} runs inside the hook')
    raises(RuntimeError, construct.construct_from_ir, Fake(),
           prepare(cb.machine_ir(TMP)), warn=None)
    raises(TypeError, construct.construct_from_ir, Fake(),
           prepare(cb.machine_ir(TMP)), {}, warn=None)


# --- The machine, in a child process ----------------------------------------

CHILD = r'''
import io, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder

target, tmpdir = sys.argv[1], sys.argv[2]
out = {}
warn = io.StringIO()
b = IRBuilder(cb.machine_ir(tmpdir), warn=warn)
m = Machine.local(target, b, **b.local_options())
c = b.result
ext = m._ext
out['warn'] = warn.getvalue().splitlines()
out['diags'] = [[d.code, d.at] for d in c.diagnostics]
out['devices'] = sorted(c.devices)
out['paths'] = {k: v.path for k, v in c.devices.items()}
out['pc'] = m.cpus[0].pc
out['props'] = m.props['phandle-start']
out['clocks'] = {
    'sysclk': c.clocks['sysclk'].hz,
    'refclk': c.clocks['refclk'].hz,
    'timer_pclk': c.devices['timer0'].clock_in('pclk').hz,
    'ssys_out': c.clock_outputs[('ssys', 'sys')].hz,
    'uart_clk': c.devices['uart0'].clock_in('clk').hz,
}
out['gpio'] = {
    'intc': ext._gpio_in_refs(c.devices['intc'].handle),
    'cpu': ext._gpio_in_refs(c.devices['cpu0'].handle),
}
r = c.regions
out['regions'] = {k: [v.addr, v.priority, v.container, v.alias_of,
                      v.readonly] for k, v in sorted(r.items())}
out['wdt_region'] = ext.sysbus_mmio_info(c.devices['wdt'].handle, 0)['path']
out['hooks'] = {k: type(v).__name__ if hasattr(v, 'handle') else v
                for k, v in c.hook_results.items()}
out['counter_start'] = c.devices['counter0'].peripheral.start
out['loaders'] = [d.path for d in c.loaders]
out['report'] = [e.path for e in c.plan.report.entries]
mem = m.memory
out['ready'] = {
    'misc': mem.read(cb.MISC, 4).hex(),
    'scratch': [mem.write(cb.EXT + 0x1000, b'\x11\x22\x33\x44'),
                mem.read(cb.EXT + 0x1000, 4).hex()][1],
    'cfg': mem.read(cb.WDT + 0x40, 1).hex(),
    'boot': mem.read(cb.ENTRY, 8).hex(),
    'raw': mem.read(cb.RAW, 4).hex(),
}
out['stats'] = [ext._regblock_stats(c.devices['wdt'].handle),
                ext._regblock_stats(c.devices['ghost'].handle)]
spare = c.devices['spare']
out['spare'] = [spare.path, spare.type, spare.props['num-lines'],
                spare.realized]
out['uart_migrate_clk'] = c.devices['uart0'].props['migrate-clk']
# the timer's sysbus IRQ was connected as the named GPIO output list
out['timer_gpio'] = ext.object_property_get_str(
    c.devices['timer0'].handle, 'sysbus-irq[0]')
# a sourced clock: clock_set_mul_div propagates to its children
refclk = c.clocks['refclk']
out['muldiv'] = [refclk.has_source,
                 ext.clock_set_mul_div(refclk.handle, 4, 1),
                 c.devices['timer0'].clock_in('pclk').hz,
                 ext.clock_set_mul_div(refclk.handle, 8, 1),
                 c.devices['timer0'].clock_in('pclk').hz]
out['status'] = m.run()
out['result'] = mem.read(cb.RESULT, 24).hex()
out['stats_run'] = [ext._regblock_stats(c.devices['wdt'].handle),
                    ext._regblock_stats(c.devices['ghost'].handle)]
out['win'] = [mem.read(cb.WIN + 0x20, 4).hex(),
              mem.read(0x3000_0000, 4).hex()]
m.close()
print(json.dumps(out))
'''


def run_child(timeout=180, script=CHILD, args=()):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script, _target(), TMP,
                           *args],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1]), proc.stderr


def test_machine():
    """The IR-built machine: construction, state at ready, guest run."""
    out, stderr = run_child()
    # qemu:D42, U283: REG-UNMODELLED surfaced, construction not failed
    assert ['REG-UNMODELLED', 'wdt.registers.CNT'] in out['diags']
    assert ['REG-UNMODELLED', 'ghost.registers.KEY'] in out['diags']
    assert any('REG-UNMODELLED' in w and 'ghost.registers.KEY' in w
               for w in out['warn']), out['warn']
    assert len(out['warn']) == len(out['diags'])
    assert out['devices'] == ['counter0', 'cpu0', 'ghost', 'intc', 'misc',
                              'spare', 'ssys', 'timer0', 'uart0', 'wdt']
    # qemu:D43: a hook constructed spare with its config's props; the
    # lowering attached it as /machine/spare
    assert out['spare'] == ['/machine/spare', 'or-irq', 3, True], \
        out['spare']
    # named GPIO output lowering: timer0's 'sysbus-irq[0]' list output
    assert out['timer_gpio'] == '/machine/intc/unnamed-gpio-in[0]', \
        out['timer_gpio']
    # clock_set_mul_div on the sourced refclk propagates to timer0's pclk
    assert out['muldiv'] == [True, True, cb.SYSCLK_HZ // 4, True,
                             cb.SYSCLK_HZ // cb.REFCLK_MUL], out['muldiv']
    assert out['paths']['cpu0'] == '/machine/cpu[0]'
    assert out['paths']['uart0'] == '/machine/uart0'
    assert out['report'] == ['wdt.registers.CH[0].CFG', 'clocks.sysclk']
    assert out['props'] == 0x100
    # the loader set the reset PC to the ELF entry
    assert out['pc'] == cb.ENTRY, hex(out['pc'])
    assert out['loaders'] == ['/machine/firmware.0']
    # clocks: a derived clock reports its source; its children run at
    # the period times period_mul (clock_set_mul_div); clock_out map
    clk = out['clocks']
    assert clk['sysclk'] == cb.SYSCLK_HZ
    assert clk['refclk'] == cb.SYSCLK_HZ
    assert clk['timer_pclk'] == cb.SYSCLK_HZ // cb.REFCLK_MUL
    assert clk['ssys_out'] == 12_500_000, clk
    assert clk['uart_clk'] == clk['ssys_out']
    # IRQ links: two outputs into the or-irq, its GPIO output into the
    # CPU's IRQ input
    assert out['gpio']['intc'] == {'(unnamed)[0]': 1, '(unnamed)[1]': 1}, \
        out['gpio']
    assert out['gpio']['cpu'] == {'(unnamed)[0]': 1}, out['gpio']
    # memory: [addr, priority, container, alias_of, readonly]
    reg = out['regions']
    sysmem = reg['boot'][2]
    assert reg['boot'] == [0, 0, sysmem, None, True]
    assert reg['sram'][:2] == [0x2000_0000, 0]
    assert reg['sram_hi'][:2] == [0x2000_f000, 1]
    assert reg['scratch'][:3] == [0x1000, 0, '/machine/ext[0]']
    assert reg['sram_win'][3] == '/machine/sram[0]'
    # an alias of the device's MMIO region 0 (the register block's)
    assert reg['wdt_win'][3] == out['wdt_region'] == \
        '/machine/wdt/TIMER0-block[0]', (reg, out['wdt_region'])
    # qemu:D43 construct(ctx) returns: a mapping for python.init (the
    # counter start) and for QOM props (uart0's migrate-clk, False in
    # the IR), None (the machine-level timer hook), a device (spare),
    # and a later hook that checked it unrealized and unparented
    assert out['counter_start'] == cb.COUNTER_START
    assert out['uart_migrate_clk'] is True
    assert out['hooks'] == {
        'counter_start': {'start': cb.COUNTER_START},
        'uart_props': {'migrate-clk': True},
        'timer_seen': None,
        'spare_build': 'Device',
        'spare_seen': None,
    }, out['hooks']
    rdy = out['ready']
    assert rdy['misc'] == '00000000'
    assert rdy['scratch'] == '11223344'
    assert rdy['cfg'] == f'{cb.CFG_RESET:02x}'
    assert rdy['boot'] == cb.program()[:8].hex()
    assert rdy['raw'] == 'efbeadde'
    # the guest: SCRATCH[0], CNT (unmodelled: 0), CFG, the counter, the
    # raw word, the all-unmodelled block (0); then PSCI SYSTEM_OFF
    assert out['status'] == 0
    words = [int.from_bytes(bytes.fromhex(out['result'])[i:i + 4], 'little')
             for i in range(0, 24, 4)]
    assert words == [cb.SCRATCH, 0, cb.CFG_RESET, cb.COUNTER_START,
                     cb.RAW_WORD, 0], [hex(w) for w in words]
    # the alias of the register block shows SCRATCH[0]
    assert out['win'][0] == cb.SCRATCH.to_bytes(4, 'little').hex()
    assert out['win'][1] == 'efbeadde'
    # the unmodelled registers were answered as uncovered accesses
    # (D3): the guest's write and read of CNT, and of the ghost's KEY
    assert out['stats'] == [{'uncovered_reads': 0, 'uncovered_writes': 0},
                            {'uncovered_reads': 0, 'uncovered_writes': 0}]
    assert out['stats_run'] == [{'uncovered_reads': 1,
                                 'uncovered_writes': 1},
                                {'uncovered_reads': 1,
                                 'uncovered_writes': 1}], out['stats_run']
    assert 'Traceback' not in stderr, stderr


test_machine.machine = True

BAD_CLOCK_OUT = r'''
import dataclasses, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
target, tmpdir, case = sys.argv[1], sys.argv[2], sys.argv[3]
m = cb.machine_ir(tmpdir)
if case == 'out':
    devs = tuple(dataclasses.replace(d, clock_out={'sys': 'NOPE'})
                 if d.id == 'ssys' else d for d in m.devices)
else:
    # U454: a qom device's clock_in name it has no input clock of
    devs = tuple(dataclasses.replace(
        d, clock_in={'NOPE_IN': d.clock_in['pclk']})
        if d.id == 'timer0' else d for d in m.devices)
b = IRBuilder(dataclasses.replace(m, devices=devs), warn=None)
try:
    Machine.local(target, b, **b.local_options())
    out = ['built']
except Exception as e:
    out = [type(e).__name__, type(e.__cause__).__name__, str(e.__cause__)]
print(json.dumps(out))
'''


def test_bad_clock_out():
    """A clock_out value that is no QOM output clock, or a clock_in
    name that is no QOM input clock (U454), fails the build."""
    out, _ = run_child(script=BAD_CLOCK_OUT, args=('out',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert "'NOPE'" in out[2], out
    out, _ = run_child(script=BAD_CLOCK_OUT, args=('in',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert "no input clock 'NOPE_IN'" in out[2], out


test_bad_clock_out.machine = True

CPUS_MISMATCH = r'''
import dataclasses, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.ir import DeviceNode, IRQInput
target, tmpdir, case = sys.argv[1], sys.argv[2], sys.argv[3]
m = cb.machine_ir(tmpdir)
if case != 'one-ir-two-option':
    # a second CPU node, the IR's only source of its CPU count (D67)
    devs = m.devices + (DeviceNode('cpu1', role='cpu', impl='qom',
                                   qom_type=cb.CPU_TYPE,
                                   irq_in=(IRQInput('irq', 0),)),)
    m = dataclasses.replace(m, devices=devs)
b = IRBuilder(m, warn=None)
opts = b.local_options()
if case == 'one-ir-two-option':
    opts['cpus'] = 2
elif case == 'two-ir-one-option':
    opts['cpus'] = 1
else:
    opts.pop('cpus')
try:
    Machine.local(target, b, **opts)
    out = ['built']
except Exception as e:
    out = [type(e).__name__, type(e.__cause__).__name__, str(e.__cause__)]
print(json.dumps(out))
'''


def test_cpus_mismatch():
    """D67: the IR's CPU count and the cpus= option must agree."""
    for case, want in (('one-ir-two-option', 'has 1 CPU'),
                       ('two-ir-one-option', 'has 2 CPU'),
                       ('two-ir-no-option', 'has 2 CPU')):
        out, _ = run_child(script=CPUS_MISMATCH, args=(case,))
        assert out[:2] == ['ConstructionError', 'SchemaError'], (case, out)
        assert want in out[2], (case, out)
        assert 'cpus=plan.cpus' in out[2], (case, out)


test_cpus_mismatch.machine = True

BUS_ADDRESS = r'''
import dataclasses, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
target, tmpdir = sys.argv[1], sys.argv[2]
b = IRBuilder(cb.bus_address_ir(), warn=None)
m = Machine.local(target, b)
c = b.result
d = c.devices
out = {
    'rtc': [d['rtc'].path, d['rtc'].props['address']],
    'sd': [d['sd'].path, d['sd'].props['cs']],
    'i2c_kids': [x.path for x in d['i2c_ctl'].bus('i2c').devices],
    'ssi_kids': [x.path for x in d['spi_ctl'].bus('ssi').devices],
}
m.close()
print(json.dumps(out))
'''

BAD_BUS_ADDRESS = r'''
import dataclasses, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
target, tmpdir, case = sys.argv[1], sys.argv[2], sys.argv[3]
m = cb.bus_address_ir()
if case == 'noprop':
    # an SSI peripheral on the I2C bus: it has no "address" property
    devs = tuple(dataclasses.replace(x, bus='i2c0', bus_address=0x10)
                 if x.id == 'sd' else x for x in m.devices)
else:
    # two SSI peripherals at one chip select: QEMU's realize refuses it
    devs = m.devices + (dataclasses.replace(
        next(x for x in m.devices if x.id == 'sd'), id='sd2'),)
b = IRBuilder(dataclasses.replace(m, devices=devs), warn=None)
try:
    Machine.local(target, b)
    out = ['built']
except Exception as e:
    out = [type(e).__name__, type(e.__cause__).__name__, str(e.__cause__)]
print(json.dumps(out))
'''


def test_bus_address_machine():
    """qemu:D43: bus_address lowered to the I2C/SSI address property."""
    out, _ = run_child(script=BUS_ADDRESS)
    assert out['rtc'] == ['/machine/rtc', cb.RTC_ADDR], out
    assert out['sd'] == ['/machine/sd', cb.SD_CS], out
    assert out['i2c_kids'] == ['/machine/rtc'], out
    assert out['ssi_kids'] == ['/machine/sd'], out
    # a device without the bus kind's property: SchemaError before
    # realize
    out, _ = run_child(script=BAD_BUS_ADDRESS, args=('noprop',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert "no 'address' property" in out[2], out
    # an address QEMU refuses at realize: a construction error, no abort
    out, _ = run_child(script=BAD_BUS_ADDRESS, args=('taken',))
    assert out[0] == 'ConstructionError', out
    assert 'in use' in out[2], out


test_bus_address_machine.machine = True

PYTHON_IRQ = r'''
import dataclasses, io, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.ir import IRQLink, IRQOutput, IRQRef, PythonImpl
target, tmpdir, case = sys.argv[1], sys.argv[2], sys.argv[3]
m = cb.machine_ir(tmpdir)
# counter0 is an IrqCounter whose output 1 replaces uart0 on intc's
# 'uart' line; output 0 is declared and left unlinked
devs = tuple(dataclasses.replace(
    d, python=PythonImpl('construct_build:IrqCounter', d.python.init),
    hooks=d.hooks[:1], irq_out=(IRQOutput('spare', 0),
             IRQOutput('done', 2 if case == 'late' else 1)))
    if d.id == 'counter0' else d for d in m.devices)
links = tuple(x for x in m.irq_links if x.id != 'uart_irq') + (
    IRQLink('counter_irq', IRQRef('counter0', 'done'),
            IRQRef('intc', 'uart')),)
m = dataclasses.replace(m, devices=devs, irq_links=links)
if case == 'late':
    # the classes are not checked by prepare: build checks them
    b = IRBuilder(m, warn=None, check_classes=False)
    try:
        Machine.local(target, b, **b.local_options())
        out = ['built']
    except Exception as e:
        out = [type(e).__name__, type(e.__cause__).__name__,
               str(e.__cause__)]
    print(json.dumps(out))
    sys.exit(0)
warn = io.StringIO()
b = IRBuilder(m, warn=warn)
mach = Machine.local(target, b, **b.local_options())
c = b.result
ext = mach._ext
dev = c.devices['counter0']
out = {
    'diags': sorted([d.code, d.at] for d in c.diagnostics
                    if d.code == 'IRQ-UNCONNECTED'),
    'irq_out': len(dev.irq_out),
    'wired': ext.object_property_get_str(dev.handle, 'sysbus-irq[1]'),
    'intc': ext._gpio_in_refs(c.devices['intc'].handle),
}
levels = [ext._peripheral_irq_level(dev.handle, 1)]
mach.memory.write(cb.COUNTER + 4, b'\x01\x00\x00\x00')
levels.append(ext._peripheral_irq_level(dev.handle, 1))
mach.memory.write(cb.COUNTER + 4, b'\x00\x00\x00\x00')
levels.append(ext._peripheral_irq_level(dev.handle, 1))
out['levels'] = levels
out['errors'] = dev._binding.errors
mach.close()
print(json.dumps(out))
'''


def test_python_irq_machine():
    """qemu:D45: a Python node's irq_out lowered to Device.irq_out[n]."""
    out, stderr = run_child(script=PYTHON_IRQ, args=('ok',))
    assert out['diags'] == [['IRQ-UNCONNECTED', 'devices.counter0'],
                            ['IRQ-UNCONNECTED', 'devices.uart0']], out
    assert out['irq_out'] == 2, out
    # the peripheral's sysbus IRQ 1 drives the controller's 'uart' line
    assert out['wired'] == '/machine/intc/unnamed-gpio-in[1]', out
    assert out['intc'] == {'(unnamed)[0]': 1, '(unnamed)[1]': 1}, out
    # the guest-visible write raises and lowers the wired output (the
    # peripheral's committed level; the extension has no reader for a
    # GPIO input's level, so intc's input level is not read: the wire
    # is proven by 'wired' and 'intc' above)
    assert out['levels'] == [False, True, False], out
    assert out['errors'] == 0, out
    assert 'Traceback' not in stderr, stderr
    # a declared line at or above IRQ_OUTPUTS: SchemaError at build
    out, _ = run_child(script=PYTHON_IRQ, args=('late',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert 'has 2 IRQ outputs' in out[2], out


test_python_irq_machine.machine = True


INVERT_IRQ = r'''
import dataclasses, json, sys
import construct_build as cb
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.ir import (DeviceNode, IRQInput, IRQLink, IRQOutput, IRQRef,
                       MMIOMapping, PythonImpl)
target, tmpdir = sys.argv[1], sys.argv[2]
GPIO = 0x4000_7000
m = cb.machine_ir(tmpdir)
# counter0 (an IrqCounter) drives pin 3 of a GPIO port inverted (U455)
devs = tuple(dataclasses.replace(
    d, python=PythonImpl('construct_build:IrqCounter', d.python.init),
    hooks=d.hooks[:1], irq_out=(IRQOutput('done', 1),))
    if d.id == 'counter0' else d for d in m.devices) + (
    DeviceNode('gpio', impl='qom', qom_type='stm32mp1-gpio',
               mmio=(MMIOMapping(0, GPIO, 0x400),),
               irq_in=(IRQInput('pin3', 3),)),)
links = m.irq_links + (
    IRQLink('cd', IRQRef('counter0', 'done'), IRQRef('gpio', 'pin3', 'gpio'),
            invert=True),)
m = dataclasses.replace(m, devices=devs, irq_links=links)
b = IRBuilder(m, warn=None)
mach = Machine.local(target, b, **b.local_options())
c = b.result
ext = mach._ext

def idr():
    return int.from_bytes(mach.memory.read(GPIO + 0x10, 4), 'little') >> 3 & 1

out = {'wired': ext.object_property_get_str(c.devices['counter0'].handle,
                                            'sysbus-irq[1]'),
       'refs': ext._gpio_in_refs(c.devices['gpio'].handle)}
levels = [idr()]
for v in (1, 0, 1):
    mach.memory.write(cb.COUNTER + 4, bytes([v, 0, 0, 0]))
    levels.append(idr())
out['levels'] = levels
mach.close()
print(json.dumps(out))
'''


def test_invert_irq_machine():
    """
    U455: an IRQLink with invert drives its target with the inverted
    level, high before the source first drives it.  The inverter holds a
    reference on the target line (its strong "target" link), which
    `Device.destroy` counts as a connection (``_gpio_in_refs``).
    """
    out, stderr = run_child(script=INVERT_IRQ)
    # the source's sysbus IRQ 1 is the inverter, parented in the machine
    assert out['wired'].startswith('/machine/unattached/'), out
    assert out['refs'] == {'(unnamed)[3]': 1}, out
    # IDR bit 3: high (inverted low), then 0 / 1 / 0 for 1 / 0 / 1
    assert out['levels'] == [1, 0, 1, 0], out
    assert 'Traceback' not in stderr, stderr


test_invert_irq_machine.machine = True


# --- E5 W2: views, links, CPU-source IRQ, boot, shared memory, D68 -------

def test_views():
    m = ir()
    m1 = dataclasses.replace(m, views=(ViewNode('s', 'system'),
                                       ViewNode('iso', None)))
    validate_machine(m1)
    # a memory node or MMIO mapping may name a view as its container
    validate_machine(dataclasses.replace(m1, memory=m1.memory + (
        MemoryNode('vram', 'ram', 0x7000_0000, 0x1000, container='s'),)))
    # moving the raw firmware's RAM into a base-less view invalidates it
    view_only = dataclasses.replace(
        with_mem(m1, 'sram', container='s'),
        views=(ViewNode('s', None), ViewNode('iso', None)))
    raises(SchemaError, validate_machine, view_only,
           contains='system memory')
    validate_machine(dataclasses.replace(view_only, firmware=(
        dataclasses.replace(view_only.firmware[1], view='s'),)))
    validate_machine(with_dev(m1, 'misc', mmio=(
        MMIOMapping(0, cb.MISC, 0x1000, container='s'),)))
    # same address in a view and in the system memory: no overlap
    validate_machine(dataclasses.replace(m1, memory=m1.memory + (
        MemoryNode('v_only', 'ram', 0x7000_0000, 0x1000, container='s'),
        MemoryNode('sys_only', 'ram', 0x7000_0000, 0x1000))))
    # equal priority inside one view overlaps
    raises(AddressOverlapError, validate_machine,
           dataclasses.replace(m1, memory=m1.memory + (
               MemoryNode('va', 'ram', 0, 0x1000, container='s'),
               MemoryNode('vb', 'ram', 0, 0x1000, container='s'))))
    raises(UnknownReferenceError, validate_machine,
           with_mem(m, 'sram', container='nope'))
    raises(UnknownReferenceError, validate_machine,
           with_dev(m, 'misc', mmio=(MMIOMapping(
               0, cb.MISC, 0x1000, container='nope'),)))
    raises(SchemaError, validate_machine,
           dataclasses.replace(m1, views=(ViewNode('s', 'secure'),)))
    raises(SchemaError, validate_machine, dataclasses.replace(
        m1, views=(ViewNode('s', 'system', base_priority=1.5),)))
    raises(SchemaError, validate_machine, dataclasses.replace(
        m1, views=(ViewNode('s', 'system', base_priority=True),)))
    raises(SchemaError, validate_machine, dataclasses.replace(
        m1, views=(ViewNode('s#', 'system'),)))
    raises(SchemaError, validate_machine, dataclasses.replace(
        m1, views=(ViewNode('a b', 'system'),)))
    raises(DuplicateNameError, validate_machine,
           dataclasses.replace(m1, views=(ViewNode('sram', 'system'),)))
    raises(DuplicateNameError, validate_machine,
           add(m1, 'devices', DeviceNode('s', impl='unimp', mmio=(
               MMIOMapping(0, 0x7000_0000, 0x10),))))


def test_links_and_cpu_irq():
    m = ir()
    views = (ViewNode('s', None), ViewNode('ns', 'system'))
    m = dataclasses.replace(m, views=views)
    # 'view:<id>' sugar and explicit LinkRefs validate and normalize
    m2 = with_dev(m, 'cpu0', links={
        'memory': 'view:ns', 'secure-memory': LinkRef(view='s')})
    validate_machine(m2)
    plan = prepare(m2)
    cpu = next(d for d in plan.machine.devices if d.id == 'cpu0')
    assert dict(cpu.links) == {
        'memory': LinkRef(view='ns'),
        'secure-memory': LinkRef(view='s')}, dict(cpu.links)
    # a link to RAM (memory target) and a device target exist
    validate_machine(with_dev(m, 'cpu0', links={
        'memory': LinkRef(memory='sram')}))
    validate_machine(with_dev(m, 'cpu0', links={
        'memory': 'view:ns', 'other': LinkRef(device='ssys')}))
    # bad shape / missing targets
    for ref in (LinkRef(), LinkRef(view='s', memory='sram'),
                LinkRef(device='ssys', view='s'), LinkRef(view=''),
                LinkRef(memory=''), LinkRef(device='')):
        raises(SchemaError, validate_machine,
               with_dev(m, 'cpu0', links={'memory': ref}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'cpu0', links={'memory': 'memory:sram'}))
    raises(SchemaError, validate_machine,
           with_dev(m, 'cpu0', links={'memory': 1}))
    for ref in (LinkRef(view='nope'), LinkRef(memory='nope'),
                LinkRef(device='nope')):
        raises(UnknownReferenceError, validate_machine,
               with_dev(m, 'cpu0', links={'memory': ref}))
    # disabled target devices are not built
    raises(UnknownReferenceError, validate_machine,
           with_dev(with_dev(m, 'timer0', enabled=False), 'cpu0',
                    links={'memory': LinkRef(device='timer0')}))
    # links are QOM link properties: qom devices and CPUs only
    raises(SchemaError, validate_machine,
           with_dev(m, 'counter0', links={'memory': 'view:ns'}),
           contains='no link properties')
    raises(SchemaError, validate_machine,
           with_dev(m, 'uart0', links={'migrate-clk': LinkRef(view='ns')}),
           contains='both props and links')
    raises(SchemaError, validate_machine,
           with_dev(m, 'ssys', links={'self': LinkRef(device='ssys')}),
           contains='cannot target itself')
    # a CPU is not a Device wrapper: LinkRef.device cannot target one
    cpu1 = dataclasses.replace(cpu, id='cpu1')
    two_cpus = add(m, 'devices', cpu1)
    raises(SchemaError, validate_machine,
           with_dev(two_cpus, 'cpu0',
                    links={'other': LinkRef(device='cpu1')}),
           contains='cannot target CPU')
    raises(SchemaError, validate_machine,
           with_dev(two_cpus, 'timer0',
                    links={'cpu': LinkRef(device='cpu0')}),
           contains='cannot target CPU')
    # topological construction creates link targets first
    late = with_dev(m, 'uart0', links={'peer': LinkRef(device='intc')})
    plan = prepare(late)
    assert plan.devices.index('intc') < plan.devices.index('uart0')
    # a CPU is an IRQ source only for gpio lines, by number or NAME[N]
    ok = add(m2, 'irq_links', IRQLink(
        'cpu_timer', IRQRef('cpu0', 0, kind='gpio'),
        IRQRef('intc', 'timer')))
    validate_machine(ok)
    ok_named = add(m2, 'irq_links', IRQLink(
        'cpu_pmu', IRQRef('cpu0', 'pmu-interrupt[0]', kind='gpio'),
        IRQRef('intc', 'uart')))
    validate_machine(ok_named)
    raises(SchemaError, validate_machine, add(m2, 'irq_links', IRQLink(
        'cpu_bad_kind', IRQRef('cpu0', 0), IRQRef('intc', 'timer'))),
        contains='kind "gpio"')
    raises(SchemaError, validate_machine, add(m2, 'irq_links', IRQLink(
        'bad_name', IRQRef('cpu0', 'pmu', kind='gpio'),
        IRQRef('intc', 'timer'))), contains='NAME[N]')
    raises(SchemaError, validate_machine, add(ok, 'irq_links', IRQLink(
        'again', IRQRef('cpu0', 0, kind='gpio'), IRQRef('intc', 'uart'))),
        contains='splitter')
    # an out-of-int32 CPU line is SchemaError before the Cython conversion
    big = 1 << 31
    raises(SchemaError, validate_machine, add(m2, 'irq_links', IRQLink(
        'cpu_big', IRQRef('cpu0', big, kind='gpio'),
        IRQRef('intc', 'timer'))), contains='out of range')
    raises(SchemaError, validate_machine, add(m2, 'irq_links', IRQLink(
        'cpu_big_name', IRQRef('cpu0', f'pmu[{big}]', kind='gpio'),
        IRQRef('intc', 'timer'))), contains='out of range')


def test_firmware_view_and_boot_schema():
    m = ir()
    elf, raw = m.firmware
    m = dataclasses.replace(m, views=(ViewNode('s', 'system'),))

    def fw(*f):
        return dataclasses.replace(m, firmware=f)
    validate_machine(fw(dataclasses.replace(elf, view='s')))
    validate_machine(fw(dataclasses.replace(elf, load_address_offset=0x1000)))
    validate_machine(fw(dataclasses.replace(raw, view='s', offset=1)))
    raises(UnknownReferenceError, validate_machine,
           fw(dataclasses.replace(elf, view='nope')))
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(elf, view='')), contains='view')
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(elf, offset=1)), contains='file offset')
    raises(SchemaError, validate_machine,
           fw(dataclasses.replace(raw, load_address_offset=1)),
           contains='load_address_offset')
    for bad in (-1, True, 4, 5):
        raises(SchemaError, validate_machine,
               fw(dataclasses.replace(raw, offset=bad)))
    # BootSpec / DirectBoot (D69): schema and validation only
    good_db = DirectBoot('kernel.bin', 'initrd.bin',
                         dtb=SourceRef('dtb0', 'dts'),
                         cmdline='console=ttyS0', secure_boot=True,
                         psci_conduit='hvc')
    good = BootSpec('firmware', entry_cpu='cpu0',
                    images=(dataclasses.replace(elf, view='s'),))
    plan = prepare(dataclasses.replace(m, boot=good))
    assert plan.machine.boot == good
    # an image citing a pinned firmware archive member (D22 U399)
    fw_prov = Provenance('firmware', 'fw-archive', 'img/fsbl.stm32',
                         catalog_sha256='1' * 64)
    cited = BootSpec('firmware', entry_cpu='cpu0', images=(
        dataclasses.replace(elf, view='s', provenance=fw_prov),),
        provenance=fw_prov)
    plan = prepare(dataclasses.replace(m, boot=cited,
                                       firmware=(dataclasses.replace(
                                           raw, provenance=fw_prov),)))
    assert plan.machine.boot == cited
    assert plan.machine.boot.images[0].provenance.source == 'firmware'
    assert plan.machine.firmware[0].provenance == fw_prov

    def boot(b):
        return dataclasses.replace(m, boot=b)
    validate_machine(boot(BootSpec('direct', entry_cpu='cpu0',
                                   direct=good_db)))
    validate_machine(boot(BootSpec(
        'direct', entry_cpu='cpu0', direct=DirectBoot('kernel.bin'))))
    raises(SchemaError, validate_machine, boot(BootSpec('junk')))
    raises(UnknownReferenceError, validate_machine,
           boot(BootSpec('firmware', entry_cpu='nope')))
    raises(SchemaError, validate_machine,
           boot(BootSpec('firmware', entry_cpu='timer0')))
    raises(SchemaError, validate_machine,
           boot(BootSpec('direct', entry_cpu='cpu0')))
    raises(SchemaError, validate_machine, boot(BootSpec('direct',
                                                        direct=good_db)))
    raises(SchemaError, validate_machine,
           boot(BootSpec('firmware', direct=good_db)))
    raises(SchemaError, validate_machine, boot(BootSpec(
        'direct', entry_cpu='cpu0', direct=DirectBoot(''))))
    for field, value in (('initrd', 1), ('dtb', 1), ('cmdline', 1),
                         ('secure_boot', 1), ('psci_conduit', 'none')):
        raises(SchemaError, validate_machine, boot(BootSpec(
            'direct', entry_cpu='cpu0',
            direct=dataclasses.replace(good_db, **{field: value}))))
    raises(SchemaError, validate_machine, boot(BootSpec(
        'firmware', images=(dataclasses.replace(elf, path='/nonexistent'),))))


def test_firmware_view_address_space():
    """Firmware range is checked against the target QEMU flatview."""
    base = ir()
    raw = base.firmware[1]
    elf = base.firmware[0]
    m = dataclasses.replace(
        base, views=(ViewNode('s', 'system'),),
        memory=base.memory + (
            MemoryNode('vram', 'ram', 0x1000_0000, 0x1000, container='s'),
            MemoryNode('sysram', 'ram', 0x1200_0000, 0x1000),
            MemoryNode('under', 'ram', 0x1400_0000, 0x1000, container='s',
                       priority=-2),
            MemoryNode('hole', 'container', 0x1600_0000, 0x1000,
                       container='s'),
            MemoryNode('sysshadow', 'ram', 0x1600_0000, 0x1000),
            MemoryNode('c', 'container', 0x1700_0000, 0x2000,
                       container='s'),
            MemoryNode('inner', 'ram', 0x1000, 0x1000, container='c'),
            MemoryNode('valias', 'alias', 0x1800_0000, 0x1000,
                       alias_of='vram', container='s'),
            MemoryNode('sysalias', 'alias', 0x1900_0000, 0x1000,
                       alias_of='sysram', container='s'),
            MemoryNode('partial', 'container', 0x1a00_0000, 0x2000,
                       container='s'),
            MemoryNode('pram', 'ram', 0, 0x1000, container='partial'),
            MemoryNode('partialsys', 'ram', 0x1a00_0000, 0x2000),
            MemoryNode('bigram', 'ram', 0x1b00_0000, 0x10000),
            MemoryNode('overlay', 'ram', 0x1b00_0000, 0x1000,
                       container='s', priority=1),
            MemoryNode('devram', 'ram', 0x1c00_0000, 0x2000),
            MemoryNode('vmem', 'ram', 0x1d00_0000, 0x2000, container='s'),
            MemoryNode('pc', 'container', 0x1e00_0000, 0x2000,
                       container='s'),
            MemoryNode('pbase', 'ram', 0, 0x2000, container='pc'),
            MemoryNode('pover', 'ram', 0, 0x1000, container='pc',
                       priority=1),
            MemoryNode('ncont', 'container', 0x1f00_0000, 0x3000),
            MemoryNode('nram_lo', 'ram', 0, 0x1000, container='ncont'),
            MemoryNode('nram_mid', 'ram', 0x1000, 0x1000,
                       container='ncont'),
            MemoryNode('nb_pos', 'alias', 0x1f10_0000, 0x1000,
                       alias_of='ncont', alias_offset=0x1000),
            MemoryNode('na_pos', 'alias', 0x1f11_0000, 0x1000,
                       alias_of='nb_pos', alias_offset=0),
            MemoryNode('nb_hole', 'alias', 0x1f20_0000, 0x1000,
                       alias_of='ncont', alias_offset=0x2000),
            MemoryNode('na_hole', 'alias', 0x1f21_0000, 0x1000,
                       alias_of='nb_hole', alias_offset=0),
        ),
        devices=base.devices + (
            DeviceNode('sysshadowdev', impl='unimp', mmio=(
                MMIOMapping(0, 0x1c00_0000, 0x1000, priority=1),)),
            DeviceNode('viewshadowdev', impl='unimp', mmio=(
                MMIOMapping(0, 0x1d00_0000, 0x1000, priority=1,
                            container='s'),)),
        ))

    def fw(**kw):
        return dataclasses.replace(
            m, firmware=(dataclasses.replace(raw, **kw),))
    no_base = dataclasses.replace(m, views=(ViewNode('s', None),))

    # a view-only RAM node is not system memory
    raises(SchemaError, validate_machine,
           fw(view=None, load_address=0x1000_0000), contains='system memory')
    validate_machine(fw(view='s', load_address=0x1000_0000))
    # a system node is visible through a view whose base is system
    validate_machine(fw(view=None, load_address=0x1200_0000))
    validate_machine(fw(view='s', load_address=0x1200_0000))
    validate_machine(fw(view='s', load_address=0x1900_0000))
    # (a) a lower-priority view child is visible in a system-memory hole
    validate_machine(fw(view='s', load_address=0x1400_0000))
    validate_machine(dataclasses.replace(
        no_base, firmware=(dataclasses.replace(
            raw, view='s', load_address=0x1400_0000),)))
    # (b) an empty or partial container does not shadow the base;
    # only its leaf children fill their ranges
    validate_machine(fw(view='s', load_address=0x1600_0000))
    validate_machine(fw(view='s', load_address=0x1a00_0000))
    validate_machine(fw(view='s', load_address=0x1a00_1000))
    # (c) a small high-priority overlay shadows only its own range
    validate_machine(fw(view='s', load_address=0x1b00_0000))
    validate_machine(fw(view='s', load_address=0x1b00_1000))
    raises(SchemaError, validate_machine,
           fw(view='s', load_address=0x1b00_0ffe))
    # higher-priority siblings inside a container work the same way
    validate_machine(fw(view='s', load_address=0x1e00_0000))
    validate_machine(fw(view='s', load_address=0x1e00_1000))
    raises(SchemaError, validate_machine,
           fw(view='s', load_address=0x1e00_0ffe))
    # (d) a device MMIO leaf shadows RAM in the system or view
    raises(SchemaError, validate_machine,
           fw(view=None, load_address=0x1c00_0000))
    validate_machine(fw(view=None, load_address=0x1c00_1000))
    raises(SchemaError, validate_machine,
           fw(view='s', load_address=0x1c00_0000))
    validate_machine(fw(view='s', load_address=0x1c00_1000))
    raises(SchemaError, validate_machine,
           fw(view='s', load_address=0x1d00_0000))
    validate_machine(fw(view='s', load_address=0x1d00_1000))
    # container and alias ancestry resolve view-relative addresses
    validate_machine(fw(view='s', load_address=0x1700_1000))
    raises(SchemaError, validate_machine,
           fw(view=None, load_address=0x1700_1000))
    validate_machine(fw(view='s', load_address=0x1800_0000))
    raises(SchemaError, validate_machine,
           fw(view=None, load_address=0x1800_0000))
    # alias chains accumulate each alias_offset; a nested alias maps the
    # intermediate alias window, including holes
    validate_machine(fw(view=None, load_address=0x1f10_0000))
    validate_machine(fw(view=None, load_address=0x1f11_0000))
    raises(SchemaError, validate_machine,
           fw(view=None, load_address=0x1f20_0000))
    raises(SchemaError, validate_machine,
           fw(view=None, load_address=0x1f21_0000))
    # an ELF image's view is validated the same way
    validate_machine(dataclasses.replace(
        m, firmware=(dataclasses.replace(elf, view='s'),)))
    raises(UnknownReferenceError, validate_machine, dataclasses.replace(
        m, firmware=(dataclasses.replace(elf, view='nope'),)))
    # BootSpec images use the same address-space check
    good = BootSpec('firmware', entry_cpu='cpu0', images=(
        dataclasses.replace(raw, view='s', load_address=0x1000_0000),))
    validate_machine(dataclasses.replace(m, boot=good))
    bad = BootSpec('firmware', entry_cpu='cpu0', images=(
        dataclasses.replace(raw, view=None, load_address=0x1000_0000),))
    raises(SchemaError, validate_machine, dataclasses.replace(m, boot=bad),
           contains='system memory')


def test_prepare_resolved_mmio_shadowing():
    """Prepare re-checks raw firmware once resolved device sizes exist."""
    base = ir()
    raw = base.firmware[1]
    block = dataclasses.replace(cb.GHOST_BLOCK, peripheral='shadow')
    m = dataclasses.replace(
        base,
        memory=base.memory + (
            MemoryNode('shadowram', 'ram', 0x7000_0000, 0x1000),),
        devices=base.devices + (
            DeviceNode('shadow', impl='svd_stub', registers=block,
                       mmio=(MMIOMapping(0, 0x7000_0000, priority=1),)),),
        firmware=(dataclasses.replace(raw, load_address=0x7000_0000),))
    # the pure validation pass skips the unknown-size MMIO and accepts
    validate_machine(m)
    # prepare resolves the svd_stub size and re-checks the firmware range
    raises(SchemaError, prepare, m, check_classes=False)
    # outside the resolved 4-byte MMIO leaf, RAM is still visible
    ok = dataclasses.replace(m, firmware=(
        dataclasses.replace(raw, load_address=0x7000_0100),))
    validate_machine(ok)
    prepare(ok, check_classes=False)
    # a BootSpec raw image is re-checked too
    bad_boot = dataclasses.replace(
        m, firmware=(), boot=BootSpec('firmware', entry_cpu='cpu0',
                                      images=(dataclasses.replace(
                                          raw, load_address=0x7000_0000),)))
    validate_machine(bad_boot)
    raises(SchemaError, prepare, bad_boot, check_classes=False)


def test_shared_memory_schema():
    m = dataclasses.replace(ir(), shared_memory=(SharedRAM('ipc', 0x10000),))
    m = add(m, 'memory', MemoryNode(
        'ipc_win', 'alias', 0x7000_0000, 0x4000, alias_of='ipc',
        alias_offset=0x1000))
    validate_machine(m)
    plan = prepare(m)
    assert plan.machine.shared_memory == (SharedRAM('ipc', 0x10000),)
    # a raw firmware image inside an alias of shared RAM is RAM to _in_ram
    raw = m.firmware[1]
    validate_machine(dataclasses.replace(
        m, firmware=(dataclasses.replace(raw, load_address=0x7000_0000),)))
    # a link memory target may name shared memory at the schema level
    validate_machine(with_dev(m, 'ssys', links={
        'dma': LinkRef(memory='ipc')}))
    # alias window, read_only and reference rules
    raises(SchemaError, validate_machine, dataclasses.replace(m, memory=(
        dataclasses.replace(m.memory[-1], alias_offset=0xf000),) + m.memory[
            :-1]), contains='outside shared')
    raises(SchemaError, validate_machine, dataclasses.replace(m, memory=(
        dataclasses.replace(m.memory[-1], read_only=True),) + m.memory[:-1]))
    raises(UnknownReferenceError, validate_machine, dataclasses.replace(
        m, memory=(dataclasses.replace(m.memory[-1], alias_of='nope'),) +
        m.memory[:-1]))
    # SharedRAM shape, id and duplicate rules
    for bad in (0, -1, 0x800, 1.5, True, 1 << 64):
        raises(SchemaError, validate_machine, dataclasses.replace(
            m, shared_memory=(SharedRAM('ipc', bad),)))
    raises(SchemaError, validate_machine, dataclasses.replace(
        m, shared_memory=(SharedRAM('ip#c', 0x1000),)))
    raises(SchemaError, validate_machine, dataclasses.replace(
        m, shared_memory=(SharedRAM('a b', 0x1000),)))
    raises(DuplicateNameError, validate_machine, dataclasses.replace(
        m, shared_memory=(SharedRAM('sram', 0x1000),)))
    raises(DuplicateNameError, validate_machine, add(
        m, 'devices', DeviceNode('ipc', impl='unimp', mmio=(
            MMIOMapping(0, 0x7000_1000, 0x10),))))


def test_schema_only_lowering_unsupported():
    """D65-D69: schema-only items fail clearly in build, before QEMU."""
    class _Fake:
        _target = 'arm'
        _smp_cpus = 1
        props = {'phandle-start': 0x100}

    def build_error(machine, contains):
        plan = prepare(machine)
        try:
            construct.Construction(_Fake(), plan).build()
        except NotImplementedError as e:
            assert contains in str(e), str(e)
            return
        raise AssertionError(f'NotImplementedError not raised ({contains})')

    # D70: shared memory is lowered now; a SharedRAM that was not
    # handed to the instance (Machine.shared_memory) or is larger than
    # its window is a SchemaError, before anything is built
    m = dataclasses.replace(ir(), shared_memory=(SharedRAM('ipc', 0x2000),))
    raises(SchemaError, construct.Construction(_Fake(), prepare(m)).build,
           contains='not handed')

    class _Window:
        size = 0x1000

    class _Granted(_Fake):
        shared_memory = {'ipc': _Window()}

    raises(SchemaError, construct.Construction(_Granted(), prepare(m)).build,
           contains='larger than the window')
    build_error(dataclasses.replace(
        ir(), boot=BootSpec('firmware', entry_cpu='cpu0')), 'boot')
    m = dataclasses.replace(ir(), views=(ViewNode('s', None),),
                            firmware=(dataclasses.replace(
                                ir().firmware[0], view='s'),))
    build_error(m, 'D68')
    m = dataclasses.replace(ir(), firmware=(dataclasses.replace(
        ir().firmware[1], offset=1),))
    build_error(m, 'offset')
    m = dataclasses.replace(ir(), firmware=(dataclasses.replace(
        ir().firmware[0], load_address_offset=0x1000),))
    build_error(m, 'load_address_offset')
    m = dataclasses.replace(ir(), views=(
        ViewNode('s', None, base_priority=0),))
    build_error(m, 'base_priority')


# --- D69: the Python direct boot -------------------------------------------

DIRECT_DRAM = 0x4000_0000
DIRECT_DRAM_SIZE = 0x0100_0000
# movw r0, #8; movt r0, #0x8400 (PSCI SYSTEM_OFF); smc/hvc #0; b .
DIRECT_SMC_OFF = (0xe3000008, 0xe3480400, 0xe1600070, 0xeafffffe)
DIRECT_HVC_OFF = (0xe3000008, 0xe3480400, 0xe1400070, 0xeafffffe)
DIRECT_MARKER = DIRECT_DRAM + 0x100
DIRECT_MAGIC = 0xcafe_beef


def _movw(rd, imm):
    return 0xe300_0000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _movt(rd, imm):
    return 0xe340_0000 | (imm >> 12 & 0xf) << 16 | rd << 12 | imm & 0xfff


def _mov32(rd, value):
    return [_movw(rd, value & 0xffff), _movt(rd, value >> 16)]


def direct_smp_kernel():
    """
    CPU0 wakes CPU1 with PSCI CPU_ON (SMC) at the kernel's offset 0x40,
    waits for CPU1's marker word and powers off; CPU1 writes the marker
    and spins.  A15 MPIDR affinity of cpu_index 1 is 1.
    """
    kernel = DIRECT_DRAM + 0x10000
    cpu0 = (_mov32(0, 0x8400_0003) + [0xe3a01001] +    # CPU_ON; r1 = 1
            _mov32(2, kernel + 0x40) + [0xe3a03000,     # r2 = entry, r3 = 0
                                        0xe1600070] +   # smc #0
            _mov32(5, DIRECT_MARKER) +
            [0xe5954000,                                # ldr r4, [r5]
             0xe3540000,                                # cmp r4, #0
             0x0afffffc] +                              # beq ldr
            list(DIRECT_SMC_OFF))
    assert len(cpu0) == 16, len(cpu0)
    cpu1 = (_mov32(5, DIRECT_MARKER) + _mov32(4, DIRECT_MAGIC) +
            [0xe5854000,                                # str r4, [r5]
             0xeafffffe])                               # b .
    return tuple(cpu0 + cpu1)


def _fdt_node(name, path, props, children=()):
    return dts.FdtNode(name, path, props, tuple(children))


def direct_dtb():
    """A small board DTB with a stale memory node and initrd range."""

    def u32(*v):
        return b''.join(x.to_bytes(4, 'big') for x in v)
    root = _fdt_node('', '/', {
        '#address-cells': u32(1), '#size-cells': u32(1),
        'model': b'direct boot test\x00',
        'compatible': b'pyqemu,direct-test\x00'}, (
            _fdt_node('chosen', '/chosen', {
                'bootargs': b'old\x00',
                'linux,initrd-start': u32(0x1000),
                'linux,initrd-end': u32(0x2000)}),
            _fdt_node('memory@0', '/memory@0', {
                'device_type': b'memory\x00', 'reg': u32(0, 0x1000)}),
            _fdt_node('soc', '/soc', {'ranges': b''}, (
                _fdt_node('uart@1000', '/soc/uart@1000', {
                    'compatible': b'arm,pl011\x00', 'reg': u32(0x1000, 0x100),
                    'phandle': u32(5)}),)),
            _fdt_node('psci', '/psci', {'method': b'bogus\x00'}),
        ))
    return dts.write_fdt(dts.FdtTree(root, memreserve=((0x10, 0x20),)))


DIRECT_NS = 0x4e53         # 'NS': the SCR read trapped (non-secure)
DIRECT_S = 0x5ec5          # the SCR read worked (secure)


def direct_scr_kernel():
    """
    Proves the security state: the kernel reads SCR (mrc p15, 0, r6,
    c1, c1, 0), which is UNDEFINED at non-secure PL1, stores DIRECT_S
    at DIRECT_MARKER and powers off by PSCI HVC; the undefined
    instruction handler at offset 0x40 (reached through
    direct_scr_vectors()) stores DIRECT_NS instead and powers off.
    """
    def mark(value):
        return (_mov32(5, DIRECT_MARKER) + [_movw(4, value),
                                            0xe5854000] +   # str r4, [r5]
                list(DIRECT_HVC_OFF))
    main = [0xee116f11] + mark(DIRECT_S)
    main += [0xeafffffe] * (16 - len(main))
    return tuple(main + mark(DIRECT_NS))


def direct_scr_vectors(tmp):
    """A raw image at 0: the undefined-instruction vector -> 0x40."""
    path = os.path.join(tmp, 'direct-vectors.bin')
    words = (0xeafffffe, 0xe51ff004, DIRECT_DRAM + 0x10000 + 0x40)
    with open(path, 'wb') as fh:
        fh.write(b''.join(w.to_bytes(4, 'little') for w in words))
    return FirmwareImage(path, 'raw', Provenance('ir', 'direct', 'test'),
                         load_address=0)


def direct_ir(tmp, *, conduit='smc', secure_boot=True, has_el3=False,
              initrd=True, dtb='file', cmdline='console=ttyAMA0',
              target='arm', kernel=None, cpu_type=None, links=None,
              cpu_props=None, firmware=()):
    """A two-CPU machine IR with a direct boot of a tiny kernel."""
    words = kernel or (DIRECT_HVC_OFF if conduit == 'hvc'
                       else DIRECT_SMC_OFF)
    kpath = os.path.join(tmp, 'direct-kernel.bin')
    with open(kpath, 'wb') as fh:
        fh.write(b''.join(w.to_bytes(4, 'little') for w in words))
    ipath = None
    if initrd:
        ipath = os.path.join(tmp, 'direct-initrd.bin')
        with open(ipath, 'wb') as fh:
            fh.write(b'INITRD' * 100)
    dpath = dtb
    if dtb == 'file':
        dpath = os.path.join(tmp, 'direct.dtb')
        with open(dpath, 'wb') as fh:
            fh.write(direct_dtb())
    cpu = {} if has_el3 is None else {'has_el3': has_el3}
    cpu.update(cpu_props or {})
    qom = cpu_type or cb.CPU_TYPE
    return MachineIR(
        name='direct-boot-test', target=target,
        memory=(MemoryNode('sram', 'ram', 0, 0x10000),
                MemoryNode('dram', 'ram', DIRECT_DRAM, DIRECT_DRAM_SIZE)),
        views=(ViewNode('ns', 'system'),) if links else (),
        firmware=tuple(firmware),
        devices=(DeviceNode('cpu0', role='cpu', impl='qom',
                            qom_type=qom, props=cpu, links=links or {}),
                 DeviceNode('cpu1', role='cpu', impl='qom',
                            qom_type=qom, props=cpu)),
        boot=BootSpec('direct', 'cpu0', direct=DirectBoot(
            kpath, ipath, dpath, cmdline, secure_boot, conduit)))


def test_direct_boot_plan():
    """D69: prepare plans the layout, the patched DTB and the CPUs."""
    plan = prepare(direct_ir(TMP))
    p = plan.direct_boot
    assert p.ram == 'dram' and p.ram_base == DIRECT_DRAM, p
    assert p.kernel_address == DIRECT_DRAM + 0x10000 == p.entry, p
    assert p.kernel_size == 16, p
    assert p.initrd_address == DIRECT_DRAM + DIRECT_DRAM_SIZE // 2, p
    assert p.initrd_size == 600, p
    assert p.dtb_address == p.initrd_address + 0x1000, p
    assert dict(p.registers) == {0: 0, 1: 0xffff_ffff, 2: p.dtb_address}
    assert dict(p.cpu_props['cpu0']) == {'psci-conduit': 1}, p
    assert dict(p.cpu_props['cpu1']) == {'psci-conduit': 1,
                                         'start-powered-off': True}, p
    with open(os.path.join(TMP, 'direct-kernel.bin'), 'rb') as fh:
        assert p.kernel_sha256 == hashlib.sha256(fh.read()).hexdigest()
    src = dts.read_fdt(direct_dtb())
    out = dts.read_fdt(p.dtb)
    assert '/memory@0' not in out.nodes
    assert out.node(f'/memory@{DIRECT_DRAM:x}').prop_u32s('reg') == (
        DIRECT_DRAM, DIRECT_DRAM_SIZE)
    chosen = out.node('/chosen')
    assert chosen.prop_string('bootargs') == 'console=ttyAMA0'
    assert chosen.prop_u32('linux,initrd-start') == p.initrd_address
    assert chosen.prop_u32('linux,initrd-end') == p.initrd_address + 600
    psci = out.node('/psci')
    assert psci.prop_string('method') == 'smc'
    assert psci.prop_strings('compatible') == (
        'arm,psci-1.0', 'arm,psci-0.2', 'arm,psci')
    assert psci.prop_u32('cpu_on') == 0x8400_0003
    assert out.node('/soc') == src.node('/soc')
    assert out.root.prop('model') == src.root.prop('model')
    assert out.memreserve == src.memreserve
    # no initrd, no cmdline, conduit disabled: stale initrd range gone,
    # bootargs and /psci kept, DTB right after the (empty) initrd slot
    p = prepare(direct_ir(TMP, initrd=False, cmdline=None,
                          conduit='disabled')).direct_boot
    out = dts.read_fdt(p.dtb)
    assert p.initrd_address is None and p.initrd_size == 0, p
    assert p.dtb_address == DIRECT_DRAM + DIRECT_DRAM_SIZE // 2, p
    assert not out.node('/chosen').has_prop('linux,initrd-start')
    assert out.node('/chosen').prop_string('bootargs') == 'old'
    assert out.node('/psci').prop_string('method') == 'bogus'
    assert dict(p.cpu_props['cpu1']) == {'psci-conduit': 0,
                                         'start-powered-off': True}, p
    # None: the CPUs are left as the IR builds them; both None and
    # disabled on SMP warn, smc/hvc do not
    plan = prepare(direct_ir(TMP, conduit=None))
    assert not plan.direct_boot.cpu_props, plan.direct_boot
    for conduit, warned in ((None, True), ('disabled', True),
                            ('smc', False)):
        codes = [x.code for x in prepare(direct_ir(
            TMP, conduit=conduit)).diagnostics]
        assert ('DIRECT-SMP-NO-PSCI' in codes) == warned, (conduit, codes)
    # an empty cmdline keeps the DT's bootargs, as hw/arm/boot.c does
    p = prepare(direct_ir(TMP, cmdline='')).direct_boot
    assert dts.read_fdt(p.dtb).node('/chosen').prop_string(
        'bootargs') == 'old'
    # a SourceRef DTB comes from prepare(dtbs=): bytes or a DtbArtifact
    ref = dataclasses.replace(direct_ir(TMP), boot=BootSpec(
        'direct', 'cpu0', direct=dataclasses.replace(
            direct_ir(TMP).boot.direct, dtb=SourceRef('board', 'dts'))))

    class _Artifact:
        data = direct_dtb()
    assert prepare(ref, dtbs={'board': direct_dtb()}).direct_boot.dtb == \
        prepare(direct_ir(TMP)).direct_boot.dtb
    assert prepare(ref, dtbs={'board': _Artifact()}).direct_boot.dtb == \
        prepare(direct_ir(TMP)).direct_boot.dtb
    raises(SchemaError, prepare, ref, contains='dtbs=')
    raises(SchemaError, prepare, ref, dtbs={'board': 1},
           contains='not a DtbArtifact')
    raises(TypeError, prepare, ref, dtbs=[('board', direct_dtb())])
    svd_ref = dataclasses.replace(ref, boot=BootSpec(
        'direct', 'cpu0', direct=dataclasses.replace(
            ref.boot.direct, dtb=SourceRef('board', 'svd'))))
    raises(SchemaError, prepare, svd_ref, dtbs={'board': direct_dtb()},
           contains='not a dts')
    # a target without a direct-boot layout is not planned
    assert prepare(direct_ir(TMP), check_classes=False).direct_boot
    m = dataclasses.replace(direct_ir(TMP), target='riscv32')
    assert prepare(m).direct_boot is None


def test_direct_boot_failures():
    """D69: bad direct blocks, files, DTBs, RAM, CPUs and lowerings."""
    m = direct_ir(TMP)
    d = m.boot.direct

    def with_direct(**kw):
        return dataclasses.replace(m, boot=dataclasses.replace(
            m.boot, direct=dataclasses.replace(d, **kw)))
    # the schema (validate_machine): no entry_cpu, no direct block, bad
    # fields, a conduit that is not one
    raises(SchemaError, prepare, dataclasses.replace(
        m, boot=dataclasses.replace(m.boot, entry_cpu=None)),
        contains='entry_cpu')
    raises(SchemaError, prepare, dataclasses.replace(
        m, boot=dataclasses.replace(m.boot, direct=None)))
    for kw in ({'kernel': ''}, {'initrd': ''}, {'dtb': 1},
               {'cmdline': 1}, {'secure_boot': 'yes'},
               {'psci_conduit': 'psci'}):
        raises(SchemaError, prepare, with_direct(**kw))
    # the files
    empty = os.path.join(TMP, 'direct-empty.bin')
    open(empty, 'wb').close()  # pylint: disable=consider-using-with
    raises(SchemaError, prepare, with_direct(kernel='/nonexistent'),
           contains='not a file')
    raises(SchemaError, prepare, with_direct(kernel=empty),
           contains='is empty')
    raises(SchemaError, prepare, with_direct(initrd='/nonexistent'),
           contains='initrd')
    raises(SchemaError, prepare, with_direct(dtb=None), contains='ATAG')
    raises(SchemaError, prepare, with_direct(dtb='/nonexistent'))
    bad = os.path.join(TMP, 'direct-bad.dtb')
    with open(bad, 'wb') as fh:
        fh.write(direct_dtb()[:-8])
    raises(DtsCompileError, prepare, with_direct(dtb=bad))
    with open(bad, 'wb') as fh:
        fh.write(b'\x00' * 64)
    raises(DtsCompileError, prepare, with_direct(dtb=bad), contains='magic')
    # the RAM: images that do not fit, no RAM in the system memory
    big = os.path.join(TMP, 'direct-big.bin')
    with open(big, 'wb') as fh:
        fh.truncate(DIRECT_DRAM_SIZE)
    raises(SchemaError, prepare, with_direct(kernel=big),
           contains='kernel')
    raises(SchemaError, prepare, with_direct(initrd=big), contains='initrd')
    with open(big, 'wb') as fh:
        fh.truncate(DIRECT_DRAM_SIZE // 2 - 0x800)
    raises(SchemaError, prepare, with_direct(initrd=big), contains='DTB')
    raises(SchemaError, prepare, dataclasses.replace(
        m, views=(ViewNode('s', None),), memory=(
            MemoryNode('dram', 'ram', DIRECT_DRAM, DIRECT_DRAM_SIZE,
                       container='s'),)), contains='RAM node')
    # an overlay that shadows the planned DTB range is not RAM there
    shadow = add(m, 'devices', DeviceNode('hole', impl='unimp', mmio=(
        MMIOMapping(0, DIRECT_DRAM + DIRECT_DRAM_SIZE // 2 + 0x1000,
                    0x1000, priority=1),)))
    raises(SchemaError, prepare, shadow, contains='boot.direct.dtb')
    # a CPU that links a view does not see the system memory (U417)
    raises(NotImplementedError, prepare,
           direct_ir(TMP, links={'memory': LinkRef(view='ns')}),
           contains='U417')
    raises(NotImplementedError, prepare,
           direct_ir(TMP, links={'secure-memory': LinkRef(memory='dram')}),
           contains='secure-memory')
    # a firmware image beside a direct boot: no second PC setter, no
    # raw image over the kernel, initrd or DTB
    raw = FirmwareImage(d.kernel, 'raw', Provenance('ir', 'direct', 'test'),
                        load_address=DIRECT_DRAM + 0x10_0000)
    prepare(dataclasses.replace(m, firmware=(raw,)))
    raises(SchemaError, prepare, dataclasses.replace(m, firmware=(
        dataclasses.replace(raw, cpu='cpu1'),)), contains='PC')
    for addr, what in ((DIRECT_DRAM + 0x10008, 'kernel'),
                       (DIRECT_DRAM + DIRECT_DRAM_SIZE // 2, 'initrd'),
                       (DIRECT_DRAM + DIRECT_DRAM_SIZE // 2 + 0x1000,
                        'DTB')):
        raises(SchemaError, prepare, dataclasses.replace(m, firmware=(
            dataclasses.replace(raw, load_address=addr),)), contains=what)
    # without an initrd the DTB takes the initrd's slot: an overlap there
    # is the DTB's
    no_initrd = direct_ir(TMP, initrd=False)
    raises(SchemaError, prepare, dataclasses.replace(no_initrd, firmware=(
        dataclasses.replace(raw, load_address=DIRECT_DRAM +
                            DIRECT_DRAM_SIZE // 2),)), contains='DTB')
    m = direct_ir(TMP)
    # the conduit sets CPU properties the IR must not set itself
    raises(SchemaError, prepare, with_dev(m, 'cpu1', props={
        'has_el3': False, 'start-powered-off': True}),
        contains='start-powered-off')
    raises(SchemaError, prepare, with_dev(m, 'cpu0', props={
        'has_el3': False, 'psci-conduit': 1}), contains='psci-conduit')

    # lowerings refused before QEMU is touched
    class _Fake:
        _target = 'arm'
        _smp_cpus = 2
        props = {}

    with_images = dataclasses.replace(m, boot=dataclasses.replace(
        m.boot, images=(FirmwareImage(
            d.kernel, 'raw', Provenance('ir', 'direct', 'test'),
            load_address=DIRECT_DRAM + 0x10_0000),)))
    raises(NotImplementedError,
           construct.Construction(_Fake(), prepare(with_images)).build,
           contains='D68')
    rv = dataclasses.replace(m, target='riscv32')

    class _FakeRv(_Fake):
        _target = 'riscv32'
    raises(NotImplementedError,
           construct.Construction(_FakeRv(), prepare(rv)).build,
           contains='riscv32')


DIRECT_BOOT = r'''
import hashlib, json, os, sys
import test_construct as tc
from pyqemu import board, dts
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
target, tmpdir, case = sys.argv[1], sys.argv[2], sys.argv[3]
kw = {'ok': {}, 'ns-el2': {'has_el3': True, 'secure_boot': False},
      'ns-el1': {'has_el3': True, 'secure_boot': False, 'conduit': 'hvc',
                 'cpu_props': {'has_el2': False},
                 'kernel': tc.direct_scr_kernel(),
                 'firmware': (tc.direct_scr_vectors(tmpdir),)},
      'secure-el3': {'has_el3': True, 'conduit': None},
      'hvc-el2': {'conduit': 'hvc'},
      'smc-el3': {'has_el3': True},
      'smp': {'kernel': tc.direct_smp_kernel()},
      'changed': {},
      'mprofile': {'cpu_type': 'cortex-m3-arm-cpu', 'has_el3': None,
                   'conduit': None}}[case]
ir = tc.direct_ir(tmpdir, target=target, **kw)
b = IRBuilder(ir, warn=None)
if case == 'changed':
    # the kernel changes between prepare() and the build
    with open(ir.boot.direct.kernel, 'ab') as fh:
        fh.write(b'\0\0\0\0')
try:
    m = Machine.local(target, b, **b.local_options())
except Exception as e:
    cause = e.__cause__ or e
    out = [type(e).__name__,
           type(e.__cause__).__name__ if e.__cause__ else None, str(cause)]
    print(json.dumps(out))
    sys.exit(0)
p = b.plan.direct_boot
c = b.result
ext = m._ext
cpu0, cpu1 = c.devices['cpu0'], c.devices['cpu1']
if case == 'ns-el1':
    out = {'entry_el': c.entry_el, 'mode': cpu0.register(25) & 0x1f,
           'cpu1_mode': cpu1.register(25) & 0x1f,
           'regs': [cpu0.register(0), cpu0.register(1), cpu0.register(2),
                    cpu0.pc] == [0, 0xffffffff, p.dtb_address, p.entry],
           'run': m.run(),
           'marker': int.from_bytes(m.memory.read(tc.DIRECT_MARKER, 4),
                                    'little')}
    m.close()
    print(json.dumps(out))
    sys.exit(0)
if case == 'smp':
    before = m.memory.read(tc.DIRECT_MARKER, 4)
    status = m.run()
    print(json.dumps({'before': before.hex(), 'run': status,
                      'marker': m.memory.read(tc.DIRECT_MARKER, 4).hex()}))
    m.close()
    sys.exit(0)


def regs():
    return [cpu0.register(0), cpu0.register(1), cpu0.register(2), cpu0.pc]


def read(addr, path):
    with open(path, 'rb') as fh:
        data = fh.read()
    return m.memory.read(addr, len(data)) == data


d = ir.boot.direct
out = {
    'kernel': read(p.kernel_address, d.kernel),
    'initrd': read(p.initrd_address, d.initrd),
    'dtb': m.memory.read(p.dtb_address, len(p.dtb)) == p.dtb,
    'dtb_bootargs': dts.read_fdt(m.memory.read(p.dtb_address, len(p.dtb)))
    .node('/chosen').prop_string('bootargs'),
    'expect': [0, 0xffffffff, p.dtb_address, p.entry],
    'ready': regs(),
    'entry_el': c.entry_el,
    'mode': [cpu0.register(25) & 0x1f, cpu1.register(25) & 0x1f],
    'cpu1': [board._get_prop(ext, cpu1.handle, 'start-powered-off'),
             board._get_prop(ext, cpu1.handle, 'psci-conduit')],
    'cpu0': [board._get_prop(ext, cpu0.handle, 'start-powered-off'),
             board._get_prop(ext, cpu0.handle, 'psci-conduit')],
}
out['bad_reg'] = []
for n in (-1, 1 << 20):
    try:
        cpu0.register(n)
        out['bad_reg'].append(None)
    except Exception as e:
        out['bad_reg'].append(type(e).__name__)
try:
    cpu0.set_reset_registers({0: 1})
    out['outside_hook'] = None
except RuntimeError as e:
    out['outside_hook'] = str(e)
cpu0.pc = 0x1234
out['moved'] = cpu0.pc
# 2B: the guest's (here Python's) writes over the kernel and the DTB
# are undone by a system reset, which also re-applies the registers
# and the EL drop
m.memory.write(p.kernel_address, b'\xff' * 16)
m.memory.write(p.dtb_address, b'\0' * 64)
out['clobbered'] = not read(p.kernel_address, d.kernel)
m.reset()
out['reset'] = regs()
out['reset_mode'] = [cpu0.register(25) & 0x1f, cpu1.register(25) & 0x1f]
out['restored'] = [read(p.kernel_address, d.kernel),
                   m.memory.read(p.dtb_address, len(p.dtb)) == p.dtb,
                   read(p.initrd_address, d.initrd)]
if case != 'secure-el3':
    out['run'] = m.run()
m.close()
print(json.dumps(out))
'''


def test_direct_boot_machine():
    """D69: a direct boot lowered into a machine and run to power-off."""
    if _target() != 'arm':
        print('SKIP test_direct_boot_machine: the direct boot is lowered '
              'for the arm target only')
        return
    out, stderr = run_child(script=DIRECT_BOOT, args=('ok',))
    assert out['kernel'] and out['initrd'] and out['dtb'], out
    assert out['dtb_bootargs'] == 'console=ttyAMA0', out
    assert out['ready'] == out['expect'], out
    assert out['cpu0'] == [False, 1] and out['cpu1'] == [True, 1], out
    assert out['bad_reg'] == ['ValueError', 'QEMUError'], out
    assert 'construction hook' in out['outside_hook'], out
    assert out['moved'] == 0x1234, out
    assert out['clobbered'], out
    assert out['reset'] == out['expect'], out
    assert out['restored'] == [True, True, True], out
    assert out['run'] == 0, out
    # an A15 without EL3 resets to Hyp: EL2, nothing to drop
    assert out['entry_el'] == 2 and out['mode'] == [0x1a, 0x1a], out
    assert 'Traceback' not in stderr, stderr
    # 1A: a non-secure entry on a CPU with EL3 drops every CPU to
    # non-secure Hyp (EL2; Hyp mode exists in non-secure state only),
    # again after a reset, and the kernel still powers off by SMC PSCI
    out, stderr = run_child(script=DIRECT_BOOT, args=('ns-el2',))
    assert out['entry_el'] == 2, out
    assert out['mode'] == [0x1a, 0x1a] == out['reset_mode'], out
    assert out['ready'] == out['expect'] == out['reset'], out
    assert out['clobbered'] and out['restored'] == [True] * 3, out
    assert out['run'] == 0, out
    assert 'Traceback' not in stderr, stderr
    # ... and to non-secure SVC (EL1) without EL2: the guest's SCR read
    # is UNDEFINED there (its handler marks NS), and HVC PSCI is legal
    out, stderr = run_child(script=DIRECT_BOOT, args=('ns-el1',))
    assert out == {'entry_el': 1, 'mode': 0x13, 'cpu1_mode': 0x13,
                   'regs': True, 'run': 0, 'marker': DIRECT_NS}, out
    assert 'Traceback' not in stderr, stderr
    # a secure boot on a CPU with EL3 stays in Secure SVC (EL3), not
    # dropped, before and after a reset (no PSCI here: not run)
    out, stderr = run_child(script=DIRECT_BOOT, args=('secure-el3',))
    assert out['entry_el'] == 3, out
    assert out['mode'] == [0x13, 0x13] == out['reset_mode'], out
    assert out['ready'] == out['expect'] == out['reset'], out
    assert out['restored'] == [True] * 3, out
    assert 'Traceback' not in stderr, stderr
    out, _ = run_child(script=DIRECT_BOOT, args=('hvc-el2',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert '"hvc"' in out[2] and 'EL2' in out[2], out
    out, _ = run_child(script=DIRECT_BOOT, args=('smc-el3',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert '"smc"' in out[2] and 'EL3' in out[2], out
    out, _ = run_child(script=DIRECT_BOOT, args=('changed',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert 'changed since prepare()' in out[2], out
    # armv7m cannot take this path: the pyqemu-board refuses an
    # M-profile CPU before the direct boot is lowered
    out, _ = run_child(script=DIRECT_BOOT, args=('mprofile',))
    assert out[:2] == ['ConstructionError', 'RealizeError'], out
    assert 'Cortex-M' in out[2], out
    # secondary bring-up end to end: CPU1 starts powered off, CPU0's
    # PSCI CPU_ON wakes it at its entry, its marker store is seen by
    # CPU0, which then powers the machine off
    out, stderr = run_child(script=DIRECT_BOOT, args=('smp',))
    assert out == {'before': '00000000', 'run': 0,
                   'marker': DIRECT_MAGIC.to_bytes(4, 'little').hex()}, out
    assert 'Traceback' not in stderr, stderr


test_direct_boot_machine.machine = True


VIEWS_LINKS = r'''
import json, os, sys
from pyqemu import board
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.ir import (
    DeviceNode, FirmwareImage, InterruptController, IRQLink, IRQRef,
    LinkRef, MachineIR, MemoryNode, MMIOMapping, Provenance, ViewNode,
)
target, tmpdir, case = sys.argv[1], sys.argv[2], sys.argv[3]
CPU = 'cortex-a15-arm-cpu'
line = 99 if case == 'bad-line' else 0
raw = os.path.join(tmpdir, 'views-links-raw.bin')
with open(raw, 'wb') as fh:
    fh.write(b'\x78\x56\x34\x12')
prov = Provenance('ir', 'views-links-test', 'test_construct.py')
ir = MachineIR(
    name='views-links-test', target=target,
    memory=(MemoryNode('ram', 'ram', 0, 0x10000),
            MemoryNode('ramwin', 'alias', 0x2000_0000, 0x2000,
                       alias_of='ram'),
            MemoryNode('tgt_win', 'alias', 0x3000_0000, 0x100,
                       alias_of='tgt'),
            MemoryNode('secram', 'ram', 0x1000_0000, 0x1000,
                       container='s')),
    views=(ViewNode('s', None), ViewNode('ns', 'system')),
    devices=(
        DeviceNode('cpu0', role='cpu', impl='qom', qom_type=CPU,
                   props={'has_el3': True},
                   links={'memory': 'view:ns',
                          'secure-memory': LinkRef(view='s')}),
        # device-valued link, target serial is built first by topology
        DeviceNode('gcr', impl='qom', qom_type='max78000-gcr',
                   links={'sram': LinkRef(memory='ram'),
                          'uart0': LinkRef(device='serial')}),
        DeviceNode('serial', impl='qom', qom_type='max78000-uart'),
        DeviceNode('dma0', impl='qom', qom_type='pl080',
                   links={'downstream': LinkRef(memory='ramwin')}),
        # alias of a device region: tgt must be built before dma1
        DeviceNode('dma1', impl='qom', qom_type='pl080',
                   links={'downstream': LinkRef(memory='tgt_win')}),
        DeviceNode('tgt', impl='qom', qom_type='stellaris-sys',
                   mmio=(MMIOMapping(0, 0x4000_0000, 0x1000),)),
        # an MMIO mapping into a view
        DeviceNode('viewdev', impl='qom', qom_type='stellaris-sys',
                   mmio=(MMIOMapping(0, 0x1000_1000, 0x1000,
                                     container='s'),)),
        DeviceNode('intc', impl='qom', qom_type='or-irq',
                   props={'num-lines': 2}),
        # U453: an optional DMA link of a QOM device, resolved by the
        # same generic lowering: to a view, and to a memory node
        DeviceNode('sdmmc0', impl='qom', qom_type='stm32mp1-sdmmc',
                   links={'dma-memory': LinkRef(view='ns')}),
        DeviceNode('sdmmc1', impl='qom', qom_type='stm32mp1-sdmmc',
                   links={'dma-memory': LinkRef(memory='ram')}),
    ),
    controllers=(InterruptController('intc', 'intc', 2,
                                     line_names=('timer', 'uart')),),
    irq_links=(
        IRQLink('cpu_timer', IRQRef('cpu0', line, kind='gpio'),
                IRQRef('intc', 'timer')),
        IRQLink('cpu_pmu', IRQRef('cpu0', 'pmu-interrupt[0]', kind='gpio'),
                IRQRef('intc', 'uart')),
    ),
    firmware=(FirmwareImage(raw, 'raw', prov, load_address=0),),
)
b = IRBuilder(ir, warn=None)
try:
    m = Machine.local(target, b, **b.local_options())
except Exception as e:
    cause = e.__cause__ or e
    out = [type(e).__name__,
           type(e.__cause__).__name__ if e.__cause__ else None, str(cause)]
    print(json.dumps(out))
    sys.exit(0)
c = b.result
ext = m._ext
out = {
    'cpu_links': [board._get_prop(ext, c.devices['cpu0'].handle, 'memory'),
                  board._get_prop(ext, c.devices['cpu0'].handle,
                                  'secure-memory')],
    'view_paths': [c.views['ns'].path, c.views['s'].path],
    'dma': c.devices['dma0'].props['downstream'],
    'ramwin_path': c.regions['ramwin'].path,
    'dma1': c.devices['dma1'].props['downstream'],
    'tgt_win_path': c.regions['tgt_win'].path,
    'tgt_win_alias': c.regions['tgt_win'].alias_of,
    'tgt_region': ext.sysbus_mmio_info(c.devices['tgt'].handle,
                                       0)['path'],
    'gcr_links': [
        board._get_prop(ext, c.devices['gcr'].handle, 'sram'),
        board._get_prop(ext, c.devices['gcr'].handle, 'uart0')],
    'ram_path': c.regions['ram'].path,
    'sdmmc_dma': [c.devices['sdmmc0'].props['dma-memory'],
                  c.devices['sdmmc1'].props['dma-memory']],
    'serial_path': c.devices['serial'].path,
    'viewdev_container': c.devices['viewdev'].mmio[0].container,
    'intc': ext._gpio_in_refs(c.devices['intc'].handle),
    'secram_container': c.regions['secram'].container,
    'fw': m.memory.read(0, 4).hex(),
    'order_ok': (b.plan.devices.index('tgt') <
                 b.plan.devices.index('dma1') and
                 b.plan.devices.index('serial') <
                 b.plan.devices.index('gcr')),
}
m.close()
print(json.dumps(out))
'''


def test_views_links_cpu_irq_machine():
    """D65/D66/D67: view/link lowering and CPU-sourced gpio IRQ."""
    out, stderr = run_child(script=VIEWS_LINKS, args=('ok',))
    assert out['cpu_links'] == out['view_paths'], out
    assert out['view_paths'][0] == '/machine/ns[0]', out
    assert out['view_paths'][1] == '/machine/s[0]', out
    assert out['secram_container'] == out['view_paths'][1], out
    assert out['dma'] == out['ramwin_path'], out
    assert out['dma1'] == out['tgt_win_path'], out
    assert out['tgt_win_alias'] == out['tgt_region'], out
    assert out['gcr_links'] == [out['ram_path'], out['serial_path']], out
    assert out['sdmmc_dma'] == [out['view_paths'][0], out['ram_path']], out
    assert out['viewdev_container'] == out['view_paths'][1], out
    assert out['intc'] == {'(unnamed)[0]': 1, '(unnamed)[1]': 1}, out
    assert out['fw'] == '78563412', out
    assert out['order_ok'], out
    assert 'Traceback' not in stderr, stderr
    # a CPU output line that does not exist is checked at build time
    out, _ = run_child(script=VIEWS_LINKS, args=('bad-line',))
    assert out[:2] == ['ConstructionError', 'SchemaError'], out
    assert 'no GPIO output line' in out[2], out


test_views_links_cpu_irq_machine.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if getattr(fn, 'machine', False) and reason:
            print(f'SKIP {name}: {reason}')
            continue
        try:
            fn()
            ran += 1
            print(f'PASS {name}')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
