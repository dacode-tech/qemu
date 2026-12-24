# SPDX-License-Identifier: GPL-2.0-or-later
#
# Guests and Python peripherals for the D71 tests (E8 W3 M2):
# tests/pyqemu/test_link_sync.py.
#
# - Ipcc: an IPCC-like doorbell with event-mirrored state, the default
#   sync semantics across the link (D71).  Each instance keeps its own
#   flags; a change is mirrored as a level event (gpio link ports), so no
#   guest access waits for the link.  Build callables "ipcc_a" (the
#   sender's guest sets two channels in turn and waits for each to be
#   cleared by the peer) and "ipcc_b" (the receiver's ISR clears them).
# - Hsem: an HSEM-like semaphore block with one owner, hosted by child
#   B and served on its "regs" mmio port.  HsemProxy: child A's view of
#   it, a region marked as a synchronous blocking proxy
#   (LinkPort(sync=True)): every access by A's guest is executed by B's
#   model while A's vCPU waits with the BQL released.  Build callables
#   "hsem_a" and "hsem_b": the two guests take and hand over semaphore 0
#   through the owner, which only works if every access completes
#   before the next instruction.
#
# The HSEM naming is test-only: the generic flag is LinkPort.sync.  It
# imports pyqemu.board (pure Python) and never an extension itself.  The
# A32 programs were assembled with llvm-mc -triple=armv7a
# -mcpu=cortex-a15 and linked with ld.lld at 0; the listings are next to
# each program.

import struct
import time

from pyqemu.board import (
    AccessSize,
    LinkPort,
    MMIORegion,
    Peripheral,
    PeripheralDecodeError,
)

CPU_TYPE = 'cortex-a15-arm-cpu'
BASE = 0x4000_0000
CTL_BASE = BASE + 0x1000
RESULT = 0x8000
MAGIC = 0x600dd00e
LOCK = 1 << 31
# the core id of an access: the owner's guest (specified attributes) is
# core 1, an access that came over the link (unspecified attributes) is
# core 2 -- a test convention, the link carries no attributes (D72)
CORE_LOCAL = 1
CORE_LINK = 2

# Child A of the doorbell: r0 = BASE; SET (0x0) = 1 (channel 0), wait
# until OUT (0x8) bit 0 is clear (the peer cleared it, mirrored back);
# SET = 2 (channel 1), wait for OUT bit 1 clear; MAGIC at RESULT; spin.
#   movw r0, #0; movt r0, #0x4000; mov r1, #1; str r1, [r0]
#   1: ldr r1, [r0, #8]; tst r1, #1; bne 1b; mov r1, #2; str r1, [r0]
#   2: ldr r1, [r0, #8]; tst r1, #2; bne 2b
#   movw r2, #0x8000; movw r1, #0xd00e; movt r1, #0x600d; str r1, [r2]
#   b .
IPCC_A = struct.pack(
    '<17I',
    0xe3000000, 0xe3440000, 0xe3a01001, 0xe5801000,     # 0x00
    0xe5901008, 0xe3110001, 0x1afffffc, 0xe3a01002,     # 0x10
    0xe5801000, 0xe5901008, 0xe3110002, 0x1afffffc,     # 0x20
    0xe3082000, 0xe30d100e, 0xe346100d, 0xe5821000,     # 0x30
    0xeafffffe)

# Child B of the doorbell: vectors (reset -> main, IRQ -> isr); main:
# "cpsie i", then "wfi; b" forever.  isr (0x2c): r1 = IN (0xc), CLR
# (0x4) = r1, increment the word at RESULT, "subs pc, lr, #4".
IPCC_B = struct.pack(
    '<20I',
    0xea000006, 0xeafffffe, 0xeafffffe, 0xeafffffe,     # vectors
    0xeafffffe, 0xeafffffe, 0xea000003, 0xeafffffe,
    0xf1080080, 0xe320f003, 0xeafffffd,                 # 0x20 main
    0xe3000000, 0xe3440000, 0xe590100c, 0xe5801004,     # 0x2c isr
    0xe3082000, 0xe5923000, 0xe2833001, 0xe5823000,
    0xe25ef004)

# Child A of the HSEM scenario (every access below BASE + 0x100 is a
# synchronous proxy access executed by B's model): r0 = BASE, r2 =
# RESULT, r3 = LOCK | 1; r1 = RLR[0] (0x80, a one-step lock: LOCK | 2
# expected), stored at RESULT + 4; R[1] (0x4) = LOCK | 2 (the signal "A
# holds semaphore 0"); wait until R[2] (0x8) is locked (B's signal "B
# tried and failed"); R[0] = 2 (unlock semaphore 0); poll R[0], storing
# each value at RESULT + 8, until it reads LOCK | 1 (B took it); MAGIC at
# RESULT; spin.
#   movw r0, #0; movt r0, #0x4000; movw r2, #0x8000
#   movw r3, #1; movt r3, #0x8000
#   ldr r1, [r0, #0x80]; str r1, [r2, #4]
#   movw r1, #2; movt r1, #0x8000; str r1, [r0, #4]
#   1: ldr r1, [r0, #8]; tst r1, #0x80000000; beq 1b
#   mov r1, #2; str r1, [r0]
#   2: ldr r1, [r0]; str r1, [r2, #8]; cmp r1, r3; bne 2b
#   movw r1, #0xd00e; movt r1, #0x600d; str r1, [r2]; b .
HSEM_A = struct.pack(
    '<23I',
    0xe3000000, 0xe3440000, 0xe3082000, 0xe3003001,     # 0x00
    0xe3483000, 0xe5901080, 0xe5821004, 0xe3001002,     # 0x10
    0xe3481000, 0xe5801004, 0xe5901008, 0xe3110102,     # 0x20
    0x0afffffc, 0xe3a01002, 0xe5801000, 0xe5901000,     # 0x30
    0xe5821008, 0xe1510003, 0x1afffffb, 0xe30d100e,     # 0x40
    0xe346100d, 0xe5821000, 0xeafffffe)                 # 0x50

# Child B of the HSEM scenario (the owner: local accesses): r0 = BASE,
# r2 = RESULT, r3 = LOCK | 1; wait until R[1] is locked (A's signal);
# r1 = RLR[0] (fails: LOCK | 2 expected), stored at RESULT + 4; R[2] =
# LOCK | 1 (the signal); poll RLR[0] until it reads LOCK | 1 (B owns
# semaphore 0), store it at RESULT + 8; MAGIC at RESULT; spin.
#   movw r0, #0; movt r0, #0x4000; movw r2, #0x8000
#   movw r3, #1; movt r3, #0x8000
#   1: ldr r1, [r0, #4]; tst r1, #0x80000000; beq 1b
#   ldr r1, [r0, #0x80]; str r1, [r2, #4]; str r3, [r0, #8]
#   2: ldr r1, [r0, #0x80]; cmp r1, r3; bne 2b
#   str r1, [r2, #8]; movw r1, #0xd00e; movt r1, #0x600d; str r1, [r2]
#   b .
HSEM_B = struct.pack(
    '<19I',
    0xe3000000, 0xe3440000, 0xe3082000, 0xe3003001,     # 0x00
    0xe3483000, 0xe5901004, 0xe3110102, 0x0afffffc,     # 0x10
    0xe5901080, 0xe5821004, 0xe5803008, 0xe5901080,     # 0x20
    0xe1510003, 0x1afffffc, 0xe5821008, 0xe30d100e,     # 0x30
    0xe346100d, 0xe5821000, 0xeafffffe)                 # 0x40

_W32 = dict(valid=AccessSize(4, 4), impl=AccessSize(4, 4))


class Ipcc(Peripheral):
    """
    An IPCC-like doorbell, event-mirrored (D71's default).  Registers
    (32-bit): 0x00 SET (W: raise own channels, bit n), 0x04 CLR (W:
    clear the peer's channels as received, bit n), 0x08 OUT (R: own
    channels not yet cleared by the peer), 0x0c IN (R: the peer's
    channels received), 0x10 IRQS (R: receive interrupts raised), 0x14
    EVENTS (R: link events), 0x18 VTIME (R: 1 if every event carried a
    non-zero virtual time).  IRQ output 0: a channel was received.
    Link ports, two lines each: "tx" (out: own channel levels), "rx"
    (in: the peer's "tx"), "clr" (out: a received channel was cleared),
    "ack" (in: the peer's "clr").  The four-phase handshake per
    channel: tx up, clr up (the flag is cleared on both sides), tx down,
    clr down.
    """

    REGIONS = (MMIORegion('ipcc', 0x20, **_W32),)
    IRQ_OUTPUTS = 1
    LINK_PORTS = (LinkPort('tx', 'gpio', 'out', 2),
                  LinkPort('rx', 'gpio', 'in', 2),
                  LinkPort('clr', 'gpio', 'out', 2),
                  LinkPort('ack', 'gpio', 'in', 2))

    def __init__(self):
        self.reset(None)

    def reset(self, kind):
        self.out = 0
        self.inp = 0
        self.irqs = 0
        self.events = 0
        self.vtime_ok = 1
        if self.handle is not None:
            self.handle.set_irq(0, False)

    def read(self, region, offset, size, attrs):
        regs = {0x08: self.out, 0x0c: self.inp, 0x10: self.irqs,
                0x14: self.events, 0x18: self.vtime_ok}
        if offset not in regs:
            raise PeripheralDecodeError(f'no register at {offset:#x}')
        return regs[offset]

    def write(self, region, offset, value, size, attrs):
        if offset == 0x00:
            for n in range(2):
                if value & (1 << n) and not self.out & (1 << n):
                    self.out |= 1 << n
                    self.handle.set_level('tx', n, True)
        elif offset == 0x04:
            for n in range(2):
                if value & self.inp & (1 << n):
                    self.inp &= ~(1 << n)
                    self.handle.set_level('clr', n, True)
            self.handle.set_irq(0, self.inp != 0)
        else:
            raise PeripheralDecodeError(f'no register at {offset:#x}')

    def link_event(self, port, line, level, vtime_ns, applied_ns):
        self.events += 1
        if not vtime_ns or not applied_ns:
            self.vtime_ok = 0
        if port == 'rx':
            if level:
                self.inp |= 1 << line
                self.irqs += 1
                self.handle.set_irq(0, True)
            else:
                # the sender saw the clear: end the handshake
                self.handle.set_level('clr', line, False)
        elif port == 'ack' and level:
            self.out &= ~(1 << line)
            self.handle.set_level('tx', line, False)


class Hsem(Peripheral):
    """
    The owner's HSEM-like block (child B), 8 semaphores.  0x00 + 4n R[n]
    (W: LOCK | id takes semaphore n if free, id alone frees it if id
    owns it, otherwise nothing; R: LOCK | owner, or 0), 0x80 + 4n RLR[n]
    (R: a one-step lock by the reading core, then R[n]'s value: LOCK |
    own id means the read took it), 0xc0 LOCKS (R: locks taken), 0xc4
    CONTENDED (R: lock attempts on a semaphore another core held), 0xc8
    LINKED (R: accesses below 0xc0 that came over the link), 0xd0 SLOW
    (R: answers 0x5105 after sleeping ``slow_s`` seconds; for the
    timeout case).  The core id of a write is in the value; that of an
    RLR read is CORE_LOCAL for the guest's accesses, CORE_LINK for the
    link's (unspecified attributes).
    """

    REGIONS = (MMIORegion('sem', 0x100, **_W32),)
    LINK_PORTS = (LinkPort('regs', 'mmio', 'in', region='sem'),)

    def __init__(self, slow_s=0.0):
        self.slow_s = slow_s
        self.reset(None)

    def reset(self, kind):
        self.owner = [0] * 8
        self.locks = 0
        self.contended = 0
        self.linked = 0

    def _value(self, n):
        return LOCK | self.owner[n] if self.owner[n] else 0

    def _lock(self, n, core):
        if self.owner[n] == 0:
            self.owner[n] = core
            self.locks += 1
        elif self.owner[n] != core:
            self.contended += 1

    def read(self, region, offset, size, attrs):
        if offset < 0xc0 and attrs.unspecified:
            self.linked += 1
        if offset < 0x20:
            return self._value(offset // 4)
        if 0x80 <= offset < 0xa0:
            n = (offset - 0x80) // 4
            self._lock(n, CORE_LINK if attrs.unspecified else CORE_LOCAL)
            return self._value(n)
        if offset == 0xc0:
            return self.locks
        if offset == 0xc4:
            return self.contended
        if offset == 0xc8:
            return self.linked
        if offset == 0xd0:
            time.sleep(self.slow_s)
            return 0x5105
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        if offset < 0xc0 and attrs.unspecified:
            self.linked += 1
        if offset >= 0x20:
            raise PeripheralDecodeError(f'no register at {offset:#x}')
        n, core = offset // 4, value & 0xff
        if not core:
            return
        if value & LOCK:
            self._lock(n, core)
        elif self.owner[n] == core:
            self.owner[n] = 0


class HsemProxy(Peripheral):
    """
    A non-owner's view of the HSEM (child A): region "sem" is a
    synchronous blocking proxy of the owner's "regs" port (its accesses
    never reach read/write), region "ctl" is local: 0x0 CALLS (R: how
    often read/write were called for "sem"; must stay 0).
    """

    REGIONS = (MMIORegion('sem', 0x100, **_W32),
               MMIORegion('ctl', 0x10, **_W32))

    def __init__(self, deadline_ms=None):
        self.LINK_PORTS = (LinkPort('sem', 'mmio', 'out', region='sem',
                                    sync=True, deadline_ms=deadline_ms),)
        self.calls = 0

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        if region == 0:
            self.calls += 1
            raise PeripheralDecodeError('a proxied region reached Python')
        if offset == 0x0:
            return self.calls
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        self.calls += region == 0
        raise PeripheralDecodeError(f'no register at {offset:#x}')


def _machine(m, program):
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, program)


def ipcc_a(m):
    """The doorbell's sender: IPCC_A and an Ipcc "ipcc" at BASE."""
    _machine(m, IPCC_A)
    m.add_peripheral(Ipcc(), name='ipcc', base=BASE)


def ipcc_b(m):
    """The doorbell's receiver: IPCC_B and an Ipcc "ipcc" whose IRQ
    output 0 is the CPU's IRQ input."""
    _machine(m, IPCC_B)
    cpu = m.cpus[0]
    dev = m.add_peripheral(Ipcc(), name='ipcc', base=BASE)
    dev.irq_out[0].connect(cpu._gpio_in(0))  # pylint: disable=W0212


def hsem_a(m, deadline_ms=None):
    """The non-owner: HSEM_A, an HsemProxy "hsem" ("sem" at BASE, "ctl"
    at CTL_BASE)."""
    _machine(m, HSEM_A)
    dev = m.add_peripheral(HsemProxy(deadline_ms), name='hsem', base=BASE)
    dev.mmio[1].map(CTL_BASE)


def hsem_b(m, slow_s=0.0):
    """The owner: HSEM_B and the Hsem "hsem" at BASE."""
    _machine(m, HSEM_B)
    m.add_peripheral(Hsem(slow_s), name='hsem', base=BASE)
