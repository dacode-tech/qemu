# SPDX-License-Identifier: GPL-2.0-or-later
#
# Guests and Python peripherals for the G3 link port tests (U217, D44):
# tests/pyqemu/test_link_port.py (two spawned children over the real
# link endpoint) and the IRQ-output and hand-off scenarios of
# tests/pyqemu/test_peripheral.py (local machines).
#
# - Bridge: a Python peripheral with one IRQ output and three link
#   ports, "irq" (one irq line, inout), "bus" (an mmio initiator) and
#   "regs" (its own register region served on the link).  As the
#   "initiator" (child A) it forwards a guest doorbell as a link level
#   and runs remote MMIO reads/writes for the guest; as the "target"
#   (child B) a received level raises its IRQ output into the CPU and
#   the guest's ACK lowers it and answers with a level back.
# - IrqRegs: a local peripheral whose register write sets its IRQ output
#   (the deferred commit), with an ACK register for the guest's ISR.
# - Build callables for Machine.spawn ("link_build:initiator",
#   "target", "writer"): one
#   Cortex-A15, RAM at 0 with the program, the peripheral at BASE.
#
# It imports pyqemu.board (pure Python) and never an extension itself.
# The A32 programs were assembled with llvm-mc -triple=armv7a
# -mcpu=cortex-a15 (-mattr=+virtualization for hvc) and linked with
# ld.lld at 0; the listings are next to each program.

import struct

from pyqemu.board import (
    AccessSize,
    LinkPort,
    MMIORegion,
    Peripheral,
    PeripheralDecodeError,
)

CPU_TYPE = 'cortex-a15-arm-cpu'
PSCI_CONDUIT_HVC = 2
BASE = 0x4000_0000
# where the guests leave their results (RAM)
RESULT = 0x8000
MAGIC = 0x600dd00e

# Child A ("initiator"): r0 = BASE; a remote write of 0x12345678 at
# offset 0x20 of the peer's region (RADDR 0x10, RDATA 0x14, RCMD 0x18 =
# 2), wait for STATUS bit 1; a remote read of offset 0x20 (RCMD = 1),
# r5 = RDATA; a remote read at 0x1000, outside the peer's region (a bus
# error), r6 = RERR (0x1c); then the doorbell: DOORBELL (0x0) = 1, wait
# for STATUS bit 0 (the peer's "done" level) high, DOORBELL = 0, wait
# for it low; store MAGIC, r5, r6 at RESULT and spin.  wait_done (0x9c)
# polls STATUS bit 1.
INITIATOR = struct.pack(
    '<43I',
    0xe3000000, 0xe3440000, 0xe3a01020, 0xe5801010,     # 0x00
    0xe3051678, 0xe3411234, 0xe5801014, 0xe3a01002,     # 0x10
    0xe5801018, 0xeb00001c, 0xe3a01020, 0xe5801010,     # 0x20 bl wait_done
    0xe3a01001, 0xe5801018, 0xeb000017, 0xe5905014,     # 0x30
    0xe3a01a01, 0xe5801010, 0xe3a01001, 0xe5801018,     # 0x40
    0xeb000011, 0xe590601c, 0xe3a01001, 0xe5801000,     # 0x50
    0xe5901004, 0xe3110001, 0x0afffffc, 0xe3a01000,     # 0x60 w1
    0xe5801000, 0xe5901004, 0xe3110001, 0x1afffffc,     # 0x70 w2
    0xe3082000, 0xe5825004, 0xe5826008, 0xe30d100e,     # 0x80
    0xe346100d, 0xe5821000, 0xeafffffe, 0xe5901004,     # 0x90 wait_done
    0xe3110002, 0x0afffffc, 0xe12fff1e)

# Child B ("target"): the vector table at 0 (reset -> main, IRQ ->
# isr); main: "cpsie i", then "wfi; b" forever.  isr (0x2c): ACK (0x8)
# = 1, increment the word at RESULT, "subs pc, lr, #4".
TARGET = struct.pack(
    '<20I',
    0xea000006, 0xeafffffe, 0xeafffffe, 0xeafffffe,     # vectors
    0xeafffffe, 0xeafffffe, 0xea000003, 0xeafffffe,
    0xf1080080, 0xe320f003, 0xeafffffd,                 # 0x20 main
    0xe3000000, 0xe3440000, 0xe3a01001, 0xe5801008,     # 0x2c isr
    0xe3082000, 0xe5923000, 0xe2833001, 0xe5823000,
    0xe25ef004)

# Local IRQ scenario: vectors as TARGET; main: r0 = BASE, "cpsie i",
# write 1 to RAISE (0x0: the peripheral sets its IRQ output, committed
# when the write returns), wait until the ISR counted once at RESULT,
# then PSCI SYSTEM_OFF ("hvc #0").  isr (0x54) as TARGET's.
IRQ_SELF = struct.pack(
    '<30I',
    0xea000006, 0xeafffffe, 0xeafffffe, 0xeafffffe,     # vectors
    0xeafffffe, 0xeafffffe, 0xea00000d, 0xeafffffe,
    0xe3000000, 0xe3440000, 0xf1080080, 0xe3a01001,     # 0x20 main
    0xe5801000, 0xe3082000, 0xe5923000, 0xe3530001,
    0x1afffffc, 0xe3000008, 0xe3480400, 0xe1400070,
    0xeafffffe,
    0xe3000000, 0xe3440000, 0xe3a01001, 0xe5801008,     # 0x54 isr
    0xe3082000, 0xe5923000, 0xe2833001, 0xe5823000,
    0xe25ef004)

# Child A of the link-DOWN scenario ("writer"): r0 = BASE, RADDR =
# 0x20; forever: RDATA += 1, RCMD = 2 (a remote write of RDATA), wait
# for STATUS bit 1 (done; RERR counts the failed ones).
WRITER = struct.pack(
    '<13I',
    0xe3000000, 0xe3440000, 0xe3a01020, 0xe5801010,     # 0x00
    0xe5901014, 0xe2811001, 0xe5801014, 0xe3a01002,     # 0x10 loop
    0xe5801018, 0xe5901004, 0xe3110002, 0x0afffffc,     # 0x24 w
    0xeafffff6)

_REGS = (MMIORegion('regs', 0x100, valid=AccessSize(4, 4),
                    impl=AccessSize(4, 4)),)


class Bridge(Peripheral):
    """
    Registers (32-bit): 0x00 DOORBELL (W: the level of the link "irq"
    line 0), 0x04 STATUS (R: bit 0 the peer's level on "irq" line 0,
    bit 1 the remote operation done, bit 2 it failed), 0x08 ACK (W:
    lower the IRQ output, count, raise "done" towards the peer), 0x0c
    ACKS, 0x10 RADDR, 0x14 RDATA, 0x18 RCMD (W: 1 remote read of RADDR
    into RDATA, 2 remote write of RDATA at RADDR, through the "bus"
    port), 0x1c RERR (failed remote operations), 0x20-0x3c SCRATCH,
    0x40 EVENTS (link level events received), 0x44 UNSPEC (accesses
    with unspecified attributes: the link-served ones and the
    monitor's), 0x48 VTIME (1 if every event carried a non-zero
    virtual time), 0x4c IRQ (the IRQ output level set).
    """

    REGIONS = _REGS
    IRQ_OUTPUTS = 1
    LINK_PORTS = (LinkPort('irq', 'irq', 'inout', 1),
                  LinkPort('bus', 'mmio', 'out'),
                  LinkPort('regs', 'mmio', 'in', region='regs'))

    def __init__(self, role):
        assert role in ('initiator', 'target')
        self.role = role
        self.reset(None)

    def reset(self, kind):
        self.doorbell = 0
        self.remote = False
        self.done = False
        self.failed = False
        self.errors = 0
        self.acks = 0
        self.raddr = 0
        self.rdata = 0
        self.scratch = [0] * 8
        self.events = 0
        self.unspec = 0
        self.vtime_ok = 1
        if self.handle is not None:
            self.handle.set_irq(0, False)

    def _complete(self, value, error):
        if error is not None:
            self.errors += 1
            self.failed = True
        elif value is not None:
            self.rdata = value
        self.done = True

    def read(self, region, offset, size, attrs):
        if attrs.unspecified:
            self.unspec += 1
        if offset == 0x00:
            return self.doorbell
        if offset == 0x04:
            return (int(self.remote) | int(self.done) << 1 |
                    int(self.failed) << 2)
        if offset == 0x0c:
            return self.acks
        if offset == 0x10:
            return self.raddr
        if offset == 0x14:
            return self.rdata
        if offset == 0x1c:
            return self.errors
        if 0x20 <= offset < 0x40:
            return self.scratch[(offset - 0x20) // 4]
        if offset == 0x40:
            return self.events
        if offset == 0x44:
            return self.unspec
        if offset == 0x48:
            return self.vtime_ok
        if offset == 0x4c:
            return int(self.handle.irq(0))
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        if attrs.unspecified:
            self.unspec += 1
        if offset == 0x00:
            self.doorbell = value & 1
            self.handle.set_level('irq', 0, self.doorbell)
        elif offset == 0x08:
            self.handle.set_irq(0, False)
            self.acks += 1
            self.handle.set_level('irq', 0, True)
        elif offset == 0x10:
            self.raddr = value
        elif offset == 0x14:
            self.rdata = value
        elif offset == 0x18:
            self.done = self.failed = False
            if value == 1:
                self.handle.mmio_read('bus', self.raddr, 4, self._complete)
            elif value == 2:
                self.handle.mmio_write('bus', self.raddr, 4, self.rdata,
                                       self._complete)
        elif 0x20 <= offset < 0x40:
            self.scratch[(offset - 0x20) // 4] = value
        else:
            raise PeripheralDecodeError(f'no register at {offset:#x}')

    def link_event(self, port, line, level, vtime_ns):
        self.events += 1
        if not vtime_ns:
            self.vtime_ok = 0
        self.remote = level
        if self.role == 'target':
            if level:
                # the request: interrupt the guest
                self.handle.set_irq(0, True)
            else:
                # the request was withdrawn: withdraw "done"
                self.handle.set_level('irq', 0, False)


class IrqRegs(Peripheral):
    """
    0x00 RAISE (W: IRQ output 0 = value & 1), 0x08 ACK (W: lower it,
    count), 0x0c ACKS (R), 0x10 LEVEL (R: the level set).  The probe,
    if set, runs inside every write (for the callback-guard checks).
    """

    REGIONS = (MMIORegion('irq', 0x20, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    IRQ_OUTPUTS = 2

    def __init__(self, probe=None):
        self.probe = probe
        self.acks = 0
        self.resets = []

    def reset(self, kind):
        self.resets.append(kind.name)
        self.handle.set_irq(0, False)
        self.handle.set_irq(1, False)

    def read(self, region, offset, size, attrs):
        if offset == 0x0c:
            return self.acks
        if offset == 0x10:
            return int(self.handle.irq(0))
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        if self.probe is not None:
            self.probe(self, offset, value)
        if offset == 0x00:
            self.handle.set_irq(0, value & 1)
        elif offset == 0x04:
            self.handle.set_irq(1, value & 1)
        elif offset == 0x08:
            self.handle.set_irq(0, False)
            self.acks += 1
        else:
            raise PeripheralDecodeError(f'no register at {offset:#x}')


def _cpu(m):
    return m.add_cpu(CPU_TYPE, **{'psci-conduit': PSCI_CONDUIT_HVC})


def initiator(m):
    """Child A: the INITIATOR guest and a Bridge "br" at BASE."""
    _cpu(m)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, INITIATOR)
    m.add_peripheral(Bridge('initiator'), name='br', base=BASE)


def target(m):
    """Child B: the TARGET guest, a Bridge "br" whose IRQ output 0 is the
    CPU's IRQ input (ARM_CPU_IRQ, input line 0)."""
    cpu = _cpu(m)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, TARGET)
    dev = m.add_peripheral(Bridge('target'), name='br', base=BASE)
    dev.irq_out[0].connect(cpu._gpio_in(0))  # pylint: disable=W0212


def writer(m):
    """Child A of the link-DOWN scenario: the WRITER guest, a Bridge."""
    _cpu(m)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, WRITER)
    m.add_peripheral(Bridge('initiator'), name='br', base=BASE)
