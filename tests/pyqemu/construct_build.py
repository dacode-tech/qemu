# SPDX-License-Identifier: GPL-2.0-or-later
#
# The machine IR of tests/pyqemu/test_construct.py (U24): a pyqemu-board
# machine written as a pyqemu.ir.MachineIR and built by
# pyqemu.construct inside the construction hook.  Imported by the test
# (pure Python) and by its child process; it never imports an extension
# itself.  The Python peripheral class and the construction hooks are
# imported by path ("construct_build:Counter", "construct_build:...").
#
# The guest program (A32, an ELF image loaded at 0x100 by QEMU's loader
# device, which sets the reset PC to its entry) writes and reads the
# SVD-backed register block, reads the Python peripheral, the raw
# firmware word and the all-unmodelled block, stores the results in
# SRAM and powers off through PSCI (HVC).

import dataclasses
import hashlib
import os
import struct

from pyqemu import svd
from pyqemu.ir import (
    Access, BusNode, ClockNode, ClockRef, DeviceNode, FirmwareImage, Hook,
    InterruptController, IRQInput, IRQLink, IRQOutput, IRQRef, MachineIR,
    MemoryNode,
    MMIOMapping, Override, PortDecl, Provenance, PythonImpl, Register,
    RegisterBlock,
)
from pyqemu.peripheral import (
    AccessSize, MMIORegion, Peripheral, PeripheralDecodeError,
)

TESTS = os.path.dirname(os.path.abspath(__file__))
SVD = os.path.join(TESTS, 'data', 'svd', 'rich.svd')

CPU_TYPE = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_HVC = 2
ENTRY = 0x100
RESULT = 0x2000_0000
RAW = 0x2000_8000
RAW_WORD = 0xdeadbeef
WDT = 0x4000_0000           # the SVD base of TIMER0 (rich.svd)
COUNTER = 0x4000_1000
MISC = 0x4000_3000
SSYS = 0x4000_4000
UART = 0x4000_5000
GHOST = 0x4000_6000
TIMER = 0x4001_0000
EXT = 0x5000_0000
WIN = 0x6000_0000
SYSCLK_HZ = 24_000_000      # after the clocks.sysclk override
REFCLK_MUL = 8              # refclk consumers: 24 MHz / 8 = 3 MHz
CFG_RESET = 0x77            # after the wdt.CH[0].CFG override
SCRATCH = 0xcafe1234
COUNTER_START = 7           # from the merge hook

PROV = Provenance('ir', 'construct-test', 'construct_build.py')
OVR = Provenance('override', 'construct-test', 'construct_build.py')


def wdt_block():
    """rich.svd's TIMER0 block as device wdt: some registers unmodelled."""
    with open(SVD, 'rb') as f:
        data = f.read()
    dev = svd.parse_svd(data, source_id='rich-svd',
                        catalog_sha256=hashlib.sha256(data).hexdigest(),
                        origin='rich.svd')
    p = dev.peripheral('TIMER0')
    return dataclasses.replace(p.registers, peripheral='wdt'), p.base


# a block whose only register has no Register API mask: nregs == 0
GHOST_BLOCK = RegisterBlock('GHOST', 'ghost', 'little', 32, registers=(
    Register('KEY', 0x0, 32, Access.WRITE_ONCE, 0, 0xffffffff),))


class Counter(Peripheral):
    """One 32-bit register at 0 that starts at ``start``."""

    REGIONS = (MMIORegion(name='regs', size=0x10, valid=AccessSize(1, 4),
                          impl=AccessSize(1, 4)),)

    def __init__(self, start=0):
        self.start = start & 0xffffffff
        self.value = self.start

    def realize(self):
        pass

    def reset(self, kind):
        self.value = self.start

    def read(self, region, offset, size, attrs):
        if offset == 0:
            return self.value
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        if offset == 0:
            self.value = value
        else:
            raise PeripheralDecodeError(f'no register at {offset:#x}')

    def unrealize(self):
        pass


class IrqCounter(Counter):
    """
    A Counter with two sysbus IRQ outputs (qemu:D45): a write of v at
    offset 4 sets output 1 to bit 0 of v (committed when it returns).
    """

    IRQ_OUTPUTS = 2

    def write(self, region, offset, value, size, attrs):
        if offset == 4:
            self.handle.set_irq(1, bool(value & 1))
        else:
            super().write(region, offset, value, size, attrs)


# construction hooks

# (qemu:D43: one construct(ctx) call each, before the target is built)

def pick_start(ctx):
    """A mapping for a Python peripheral: updates python.init."""
    return {'start': ctx.config['default']}


def uart_props(ctx):
    """A mapping for a QOM device: updates its props."""
    assert ctx.device is None and ctx.node.id == 'uart0', ctx.node.id
    # the device uart0's clock comes from is built already
    assert 'ssys' in ctx.construction.devices
    assert 'uart0' not in ctx.construction.devices
    assert ctx.machine is ctx.construction.machine
    return {'migrate-clk': True}


def build_spare(ctx):
    """A constructed device: the lowering attaches it (not the hook)."""
    # pylint: disable=import-outside-toplevel
    from pyqemu.board import Device
    return Device(ctx.node.qom_type, **{'num-lines': ctx.config['lines']})


def spare_seen(ctx):
    """
    A later hook of spare: sees the device the first one made, not yet
    attached; after a constructed device only None may be returned.
    """
    dev = ctx.device
    assert (dev.type, dev.realized, dev.path, dev.props['num-lines']) == \
        (ctx.node.qom_type, False, None, 3), dev
    return None


def observe_machine(ctx):
    """A machine-level hook on the timer: None, the lowering goes on."""
    assert ctx.binding.owner is None and ctx.device is None
    assert ctx.node.qom_type == 'cmsdk-apb-timer'
    return None


# DeviceNode.bus_address (qemu:D43): an I2C and an SSI device

I2C = 0x4002_0000
SPI = 0x4002_1000
RTC_ADDR = 0x68
SD_CS = 1


def bus_address_ir():
    """
    A ds1338 at I2C address RTC_ADDR on a versatile_i2c's "i2c" bus and
    an ssi-sd at chip select SD_CS on a pl022's "ssi" bus.
    """
    return MachineIR(
        name='bus-address-test', target='arm',
        buses=(BusNode('i2c0', 'i2c-bus', provider='i2c_ctl',
                       local_name='i2c'),
               BusNode('spi0', 'SSI', provider='spi_ctl', local_name='ssi')),
        devices=(
            DeviceNode('cpu0', role='cpu', impl='qom', qom_type=CPU_TYPE),
            DeviceNode('i2c_ctl', impl='qom', qom_type='versatile_i2c',
                       mmio=(MMIOMapping(0, I2C),)),
            DeviceNode('rtc', impl='qom', qom_type='ds1338', bus='i2c0',
                       bus_address=RTC_ADDR),
            DeviceNode('spi_ctl', impl='qom', qom_type='pl022',
                       mmio=(MMIOMapping(0, SPI),)),
            DeviceNode('sd', impl='qom', qom_type='ssi-sd', bus='spi0',
                       bus_address=SD_CS),
        ))


# the guest program

def movw(rd, imm):
    imm &= 0xffff
    return 0xe3000000 | ((imm >> 12) << 16) | (rd << 12) | (imm & 0xfff)


def movt(rd, imm):
    return movw(rd, imm) | 0x00400000


def ldr(rt, rn, off=0):
    return 0xe5900000 | (rn << 16) | (rt << 12) | off


def strw(rt, rn, off=0):
    return 0xe5800000 | (rn << 16) | (rt << 12) | off


def ldrb(rt, rn, off=0):
    return 0xe5d00000 | (rn << 16) | (rt << 12) | off


def mov32(rd, v):
    return [movw(rd, v), movt(rd, v >> 16)]


def program():
    """RESULT[0..5]: SCRATCH[0], CNT, CH[0].CFG, counter, raw, ghost."""
    insns = mov32(3, RESULT) + mov32(1, WDT) + mov32(0, SCRATCH)
    insns += [strw(0, 1, 0x20), ldr(2, 1, 0x20), strw(2, 3, 0)]
    insns += [strw(0, 1, 0x0c), ldr(2, 1, 0x0c), strw(2, 3, 4)]
    insns += [ldrb(2, 1, 0x40), strw(2, 3, 8)]
    insns += mov32(1, COUNTER) + [ldr(2, 1), strw(2, 3, 12)]
    insns += mov32(1, RAW) + [ldr(2, 1), strw(2, 3, 16)]
    insns += mov32(1, GHOST) + [strw(0, 1), ldr(2, 1), strw(2, 3, 20)]
    insns += [0xe3000008, 0xe3480400, 0xe1400070, 0xeafffffe]  # PSCI off
    return struct.pack(f'<{len(insns)}I', *insns)


def elf32(code, entry=ENTRY):
    """A minimal ELF32 ARM executable: one PT_LOAD of code at entry."""
    ident = b'\x7fELF' + bytes([1, 1, 1, 0]) + bytes(8)
    ehdr = struct.pack('<16sHHIIIIIHHHHHH', ident, 2, 40, 1, entry, 52, 0,
                       0x05000000, 52, 32, 1, 40, 0, 0)
    phdr = struct.pack('<8I', 1, 84, entry, entry, len(code), len(code), 5,
                       4)
    return ehdr + phdr + code


def write_firmware(tmpdir):
    """The ELF program and the raw data word; their paths."""
    elf = os.path.join(tmpdir, 'program.elf')
    raw = os.path.join(tmpdir, 'data.bin')
    with open(elf, 'wb') as f:
        f.write(elf32(program()))
    with open(raw, 'wb') as f:
        f.write(struct.pack('<I', RAW_WORD))
    return elf, raw


def machine_ir(tmpdir):
    """The machine of the integration test (firmware files in tmpdir)."""
    elf, raw = write_firmware(tmpdir)
    wdt, wdt_base = wdt_block()
    assert wdt_base == WDT
    return MachineIR(
        name='construct-test', target='arm',
        props={'phandle-start': 0x100},
        memory=(
            MemoryNode('boot', 'rom', 0x0, 0x1000),
            MemoryNode('sram', 'ram', 0x2000_0000, 0x1_0000),
            # a prioritized overlay: sram is then mapped with priority 0
            MemoryNode('sram_hi', 'ram', 0x2000_f000, 0x1000, priority=1),
            MemoryNode('sram_win', 'alias', 0x3000_0000, 0x1000,
                       alias_of='sram', alias_offset=0x8000),
            MemoryNode('ext', 'container', EXT, 0x1_0000),
            MemoryNode('scratch', 'ram', 0x1000, 0x1000, container='ext'),
            # an alias of a device's MMIO region (the register block)
            MemoryNode('wdt_win', 'alias', WIN, 0x100, alias_of='wdt'),
        ),
        buses=(BusNode('sysbus', 'sysbus'),),
        clocks=(
            ClockNode('sysclk', 'source', hz=16_000_000),
            ClockNode('refclk', 'derived', source='sysclk',
                      period_mul=REFCLK_MUL, period_div=1),
        ),
        controllers=(
            InterruptController('nvic', 'intc', 2,
                                line_names=('timer', 'uart')),
        ),
        devices=(
            DeviceNode('cpu0', role='cpu', impl='qom', qom_type=CPU_TYPE,
                       props={'psci-conduit': PSCI_CONDUIT_HVC},
                       irq_in=(IRQInput('irq', 0),)),
            DeviceNode(
                'counter0', impl='python',
                python=PythonImpl('construct_build:Counter', {'start': 0}),
                mmio=(MMIOMapping(0, COUNTER, 0x10),),
                hooks=(Hook('counter_start', 'construct', 'counter0',
                            'construct_build:pick_start', 'construct',
                            {'default': COUNTER_START}),
                       Hook('counter_read', 'runtime', 'counter0',
                            'construct_build:Counter.read', 'replace'))),
            DeviceNode('wdt', impl='svd_stub', registers=wdt,
                       mmio=(MMIOMapping(0, WDT),)),
            DeviceNode('ghost', impl='svd_stub', registers=GHOST_BLOCK,
                       mmio=(MMIOMapping(0, GHOST, 0x10),)),
            DeviceNode('misc', impl='unimp',
                       mmio=(MMIOMapping(0, MISC, 0x1000, priority=-1000),)),
            DeviceNode('ssys', impl='qom', qom_type='stellaris-sys',
                       mmio=(MMIOMapping(0, SSYS, 0x1000),),
                       clock_out={'sys': 'SYSCLK'}),
            DeviceNode('timer0', impl='qom', qom_type='cmsdk-apb-timer',
                       clock_in={'pclk': ClockRef(clock='refclk')},
                       mmio=(MMIOMapping(0, TIMER),),
                       # the sysbus IRQ as the named GPIO output list
                       irq_out=(IRQOutput('irq', 'sysbus-irq[0]'),)),
            DeviceNode('uart0', impl='qom', qom_type='pl011', bus='sysbus',
                       props={'migrate-clk': False},
                       clock_in={'clk': ClockRef(device='ssys',
                                                 output='sys')},
                       mmio=(MMIOMapping(0, UART, 0x1000),),
                       irq_out=(IRQOutput('intr', 0),),
                       hooks=(Hook('uart_props', 'construct', 'uart0',
                                   'construct_build:uart_props',
                                   'construct'),)),
            DeviceNode('intc', impl='qom', qom_type='or-irq',
                       props={'num-lines': 2},
                       irq_out=(IRQOutput('out', 0),)),
            # constructed by a hook, attached by the lowering; a second
            # hook sees the constructed device
            DeviceNode('spare', impl='qom', qom_type='or-irq',
                       hooks=(Hook('spare_build', 'construct', 'spare',
                                   'construct_build:build_spare',
                                   'construct', {'lines': 3}),
                              Hook('spare_seen', 'construct', 'spare',
                                   'construct_build:spare_seen',
                                   'construct'))),
        ),
        irq_links=(
            IRQLink('timer_irq', IRQRef('timer0', 'irq', kind='gpio'),
                    IRQRef('intc', 'timer')),
            IRQLink('uart_irq', IRQRef('uart0', 0), IRQRef('intc', 1)),
            IRQLink('cpu_irq', IRQRef('intc', 0, kind='gpio'),
                    IRQRef('cpu0', 0)),
        ),
        firmware=(
            FirmwareImage(elf, 'elf', PROV, cpu='cpu0'),
            FirmwareImage(raw, 'raw', PROV, load_address=RAW),
        ),
        overrides=(
            Override('wdt.CH[0].CFG', 'merge', {'reset': CFG_RESET},
                     'board reset value', OVR),
            Override('clocks.sysclk', 'merge', {'hz': SYSCLK_HZ},
                     'board crystal', OVR),
        ),
        hooks=(Hook('timer_seen', 'construct', 'timer0',
                    'construct_build:observe_machine', 'construct'),),
        ports=(PortDecl('console', 'uart', 'inout'),),
    )
