# SPDX-License-Identifier: GPL-2.0-or-later
#
# Build callables for the HSEM one-owner/synchronous-path scenario of
# tests/pyqemu/test_stm32mp1_peripherals.py (U373, D71): two spawned
# children connected by the D6 link.
#
# - "owner": the A7 side, the owner of the state: the
#   pyqemu.machines.stm32mp1_peripherals.Hsem "hsem" at BASE, serving
#   its "mcu" port (attribute template requester_id 2: core id 2), and
#   a guest that spins.
# - "mcu": the M4 side: an HsemProxy "hsem" at BASE (a synchronous
#   blocking proxy of the owner's "mcu" port) whose IRQ output 0 (the
#   owner's HSEM_IT2, mirrored over the link) drives the GPIO input of a
#   LevelProbe at PROBE, and MCU_PROG.  The CPU is a Cortex-A15 standing
#   in for the M4: only its accesses matter.
# - "clock" (U373, no link): a spinning guest, an Rtc at RTC_BASE driven
#   by the virtual clock the extension hands to its callbacks, and a
#   VtimeProbe at VPROBE that answers handle.vtime_ns.
#
# MCU_PROG (llvm-mc -triple=armv7a -mcpu=cortex-a15, at 0): r0 = BASE,
# r2 = RESULT; RLR3 (one-step lock, LOCK | core 2 expected) at RESULT +
# 4; C2IER = 1 << 3; R3 = 0x200 (free semaphore 3: core 2, PROCID 0);
# R3 again (0 expected) at RESULT + 8; R4 = LOCK | 0x205 (two-step lock,
# PROCID 5); R4 at RESULT + 12 (LOCK | 0x205 expected); MAGIC at
# RESULT; spin.  Every HSEM access is executed by the owner's model
# before the next instruction, or the values differ.
#   movw r0, #0; movt r0, #0x4000; movw r2, #0x8000
#   ldr r1, [r0, #0x8c]; str r1, [r2, #4]
#   mov r3, #8; str r3, [r0, #0x110]
#   mov r1, #0x200; str r1, [r0, #0xc]; ldr r1, [r0, #0xc]
#   str r1, [r2, #8]
#   movw r1, #0x205; movt r1, #0x8000; str r1, [r0, #0x10]
#   ldr r1, [r0, #0x10]; str r1, [r2, #12]
#   movw r1, #0xd00e; movt r1, #0x600d; str r1, [r2]; b .

import struct

from pyqemu.board import AccessSize, MMIORegion, Peripheral
from pyqemu.machines.stm32mp1_peripherals import Hsem, HsemProxy, Rtc

CPU_TYPE = 'cortex-a15-arm-cpu'
BASE = 0x4000_0000
RESULT = 0x8000
MAGIC = 0x600dd00e
PROBE = 0x4001_0000
RTC_BASE = 0x4002_0000
VPROBE = 0x4003_0000

MCU_PROG = struct.pack(
    '<20I',
    0xe3000000, 0xe3440000, 0xe3082000, 0xe590108c,     # 0x00
    0xe5821004, 0xe3a03008, 0xe5803110, 0xe3a01c02,     # 0x10
    0xe580100c, 0xe590100c, 0xe5821008, 0xe3001205,     # 0x20
    0xe3481000, 0xe5801010, 0xe5901010, 0xe582100c,     # 0x30
    0xe30d100e, 0xe346100d, 0xe5821000, 0xeafffffe)     # 0x40

SPIN = struct.pack('<I', 0xeafffffe)


def _machine(m, program):
    m.add_cpu(CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, program)


def owner(m):
    """The HSEM owner (A7 side): a spinning guest, Hsem at BASE."""
    _machine(m, SPIN)
    m.add_peripheral(Hsem(''), name='hsem', base=BASE)


class LevelProbe(Peripheral):
    """0x0: the level of GPIO input 0, 0x4: its rising edges."""

    REGIONS = (MMIORegion('probe', 0x8, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    GPIO_INPUTS = 1

    def __init__(self):
        self.level = self.rises = 0

    def reset(self, kind):
        pass

    def gpio_input(self, line, level):
        self.rises += bool(level) and not self.level
        self.level = int(bool(level))

    def read(self, region, offset, size, attrs):
        return self.level if offset == 0 else self.rises


def mcu(m):
    """The non-owner (M4 side): MCU_PROG, an HsemProxy at BASE whose
    IRQ output 0 drives a LevelProbe at PROBE."""
    _machine(m, MCU_PROG)
    hsem = m.add_peripheral(HsemProxy(), name='hsem', base=BASE)
    probe = m.add_peripheral(LevelProbe(), base=PROBE)
    hsem.irq_out[0].connect(probe.gpio_in(0))


class VtimeProbe(Peripheral):
    """0x0/0x4: the low/high word of handle.vtime_ns of this read."""

    REGIONS = (MMIORegion('vprobe', 0x8, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        return (self.handle.vtime_ns >> (8 * offset)) & 0xffff_ffff


def clock(m):
    """A spinning guest, an Rtc at RTC_BASE, a VtimeProbe at VPROBE."""
    _machine(m, SPIN)
    m.add_peripheral(Rtc(''), base=RTC_BASE)
    m.add_peripheral(VtimeProbe(), base=VPROBE)
