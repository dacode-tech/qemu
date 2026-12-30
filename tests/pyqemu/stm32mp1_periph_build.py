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
# - "rtc_events" (U386, no link): an idle guest and an Rtc whose alarm
#   and wakeup flags raise its outputs on virtual time alone (below).
# - "rtc_prer_events" (U391, no link): the same with PRER PREDIV_A=0x7f,
#   PREDIV_S=0x7f (2 Hz ck_spre): alarm A at 00:00:02 (1 s) and the
#   ck_spre wakeup at 0.5 s.
# - "rtc_rcc_events" (U393, no link): an Rcc whose rtc_ck clock output
#   drives the clock input of an Rtc that follows it (below).
# - "lptim_events" (U481, no link): an Lptim clocked at 32768 Hz that
#   the guest starts as Linux's stm32-lp clockevent does, then idles
#   (below).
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

from pyqemu.board import AccessSize, Attrs, MMIORegion, Peripheral
from pyqemu.machines.stm32mp1 import Rcc, rcc_init
from pyqemu.machines.stm32mp1_peripherals import (
    Hsem, HsemProxy, Lptim, Rtc,
)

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


# U386: the RTC's alarm and wakeup events without a guest access.  The
# guest idles in WFI and never touches the RTC (CountingRtc counts the
# accesses after the build); alarm A matches at calendar 00:00:03 of the
# reset date (virtual time 3 s; RTC_WKUP_ALARM, output 0), the wakeup
# timer (ck_spre, WUT 0: a 1 s period) is secure per RTC_SMCR
# (WUTDPROT=0), so WUTF reaches RTC_WKUP_ALARM_S (output 2).  Each
# output drives an EdgeProbe.
PROBE_A = 0x4004_0000
PROBE_W = 0x4005_0000
WFI = struct.pack('<2I', 0xe320f003, 0xeafffffd)


class CountingRtc(Rtc):
    """An Rtc that counts read/write callbacks once counting is set."""

    def __init__(self, regs, **kw):
        super().__init__(regs, **kw)
        self.counting = False
        self.accesses = 0

    def read(self, region, offset, size, attrs):
        self.accesses += self.counting
        return super().read(region, offset, size, attrs)

    def write(self, region, offset, value, size, attrs):
        self.accesses += self.counting
        super().write(region, offset, value, size, attrs)


class EdgeProbe(Peripheral):
    """GPIO input 0: 0x0 level, 0x4 rising edges, 0x8/0xc the virtual
    time of the first rise (low/high), 0x10 the access count of the
    counted peripheral it was built with (a CountingRtc's or, U481, a
    CountingLptim's ``accesses``)."""

    REGIONS = (MMIORegion('edge', 0x20, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    GPIO_INPUTS = 1

    def __init__(self, rtc):
        self.rtc = rtc
        self.level = self.rises = self.first = 0

    def reset(self, kind):
        pass

    def gpio_input(self, line, level):
        if level and not self.level:
            self.rises += 1
            if self.rises == 1:
                self.first = self.handle.vtime_ns
        self.level = int(bool(level))

    def read(self, region, offset, size, attrs):
        if offset == 0:
            return self.level
        if offset == 4:
            return self.rises
        if offset in (8, 12):
            return (self.first >> (8 * (offset - 8))) & 0xffff_ffff
        return self.rtc.accesses


def rtc_events(m):
    """An idle guest; a CountingRtc whose alarm A and secure wakeup
    timer drive two EdgeProbes (above)."""
    _machine(m, WFI)
    rtc = CountingRtc('')
    dev = m.add_peripheral(rtc, base=RTC_BASE)
    a = m.add_peripheral(EdgeProbe(rtc), base=PROBE_A)
    w = m.add_peripheral(EdgeProbe(rtc), base=PROBE_W)
    dev.irq_out[0].connect(a.gpio_in(0))
    dev.irq_out[2].connect(w.gpio_in(0))
    sec = Attrs(secure=True)
    for off, value in ((0x20, 0xE00B),             # SMCR: WUTDPROT=0
                       (0x24, 0xCA), (0x24, 0x53),  # WPR
                       (0x40, 0x80_80_80_03),       # ALRMAR: ss = 03
                       (0x14, 0),                   # WUTR: WUT = 0
                       # CR: WUCKSEL ck_spre, ALRAE, WUTE, ALRAIE, WUTIE
                       (0x18, 4 | 1 << 8 | 1 << 10 | 1 << 12 | 1 << 14)):
        rtc.write(0, off, value, 4, sec)
    rtc.counting = True


def rtc_prer_events(m):
    """An idle guest; a CountingRtc with PRER PREDIV_A=0x7f,
    PREDIV_S=0x7f (2 Hz ck_spre): the secure wakeup (WUT=0) rises at
    0.5 s and alarm A (00:00:02) at 1 s of virtual time."""
    _machine(m, WFI)
    rtc = CountingRtc('')
    dev = m.add_peripheral(rtc, base=RTC_BASE)
    a = m.add_peripheral(EdgeProbe(rtc), base=PROBE_A)
    w = m.add_peripheral(EdgeProbe(rtc), base=PROBE_W)
    dev.irq_out[0].connect(a.gpio_in(0))
    dev.irq_out[2].connect(w.gpio_in(0))
    sec = Attrs(secure=True)
    for off, value in ((0x24, 0xCA), (0x24, 0x53),  # WPR
                       (0xC, 0x80),                 # INIT
                       (0x10, 0x7F00_7F),           # PRER: 2 Hz
                       (0xC, 0),                    # leave INIT
                       (0x20, 0xE00B),              # SMCR: WUTDPROT=0
                       (0x40, 0x8000_0002),         # ALRMAR: 00:00:02
                       (0x14, 0),                   # WUTR: WUT = 0
                       # CR: WUCKSEL ck_spre, ALRAE, WUTE, ALRAIE, WUTIE
                       (0x18, 4 | 1 << 8 | 1 << 10 | 1 << 12 | 1 << 14)):
        rtc.write(0, off, value, 4, sec)
    rtc.counting = True


# U393: the RCC drives the RTC's clock.  The RCC (synthetic SVD RCC
# block, tests/pyqemu/stm32mp157_synth.py) at RCC_BASE selects HSE /
# (RTCDIV + 1) = 24 MHz / 64 = 375 kHz; the Rtc at RTC_BASE follows its
# rtc_ck input (rtcclk_hz=None) with PRER PREDIV_A=124, PREDIV_S=2999,
# so ck_spre is 1 Hz only through that clock.  The build programs it
# through the bus (each RCC write's commit propagates the clock into the
# Rtc's clock_changed), sets alarm A at 00:00:02 and the secure ck_spre
# wakeup (WUT=0: 1 s), then gates the clock (RTCCKEN=0) at virtual time
# ~0.  The machine-ready (system) reset then clears HSEON and RTCDIV
# but keeps RCC_BDCR (VSW domain) and the RTC (backup domain).
# RCC_PROG (llvm-mc -triple=armv7a -mcpu=cortex-a15, at 0) counts
# 250000000 loop iterations (0.5 s under icount shift=0), starts the
# HSE, sets RTCDIV, writes RCC_BDCR = HSE | RTCCKEN (the selection is
# write-once: unchanged), then STAMP (which records the virtual time of
# that write), and idles:
#   movw r0, #0; movt r0, #0x4006; movw r1, #0xb280; movt r1, #0xee6
#   1: subs r1, r1, #1; bne 1b
#   mov r2, #0x100; str r2, [r0, #0xc]; mov r2, #0x3f; str r2, [r0, #0x44]
#   movw r2, #0x20; movt r2, #0x31; str r2, [r0, #0x140]
#   movw r3, #0; movt r3, #0x4007; str r2, [r3]
#   2: wfi; b 2b
# The calendar and the wakeup counter stand still while the clock is
# off, so the wakeup rises 1 s and the alarm 2 s after it runs again.
RCC_BASE = 0x4006_0000
STAMP = 0x4007_0000
RCC_PROG = struct.pack(
    '<18I',
    0xe3000000, 0xe3440006, 0xe30b1280, 0xe3401ee6,     # 0x00
    0xe2511001, 0x1afffffd, 0xe3a02c01, 0xe580200c,     # 0x10
    0xe3a0203f, 0xe5802044, 0xe3002020, 0xe3402031,     # 0x20
    0xe5802140, 0xe3003000, 0xe3443007, 0xe5832000,     # 0x30
    0xe320f003, 0xeafffffd)                             # 0x40


class StampProbe(Peripheral):
    """A write records handle.vtime_ns; 0x0/0x4 read it (low/high)."""

    REGIONS = (MMIORegion('stamp', 0x8, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self):
        self.stamp = 0

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        return (self.stamp >> (8 * offset)) & 0xffff_ffff

    def write(self, region, offset, value, size, attrs):
        self.stamp = self.handle.vtime_ns


def rtc_rcc_events(m):
    """An Rcc driving a following Rtc (above); the guest re-enables the
    gated RTC clock at ~0.5 s."""
    import stm32mp157_synth  # pylint: disable=import-outside-toplevel
    _machine(m, RCC_PROG)
    block = stm32mp157_synth.svd().peripheral('RCC').registers
    rcc = m.add_peripheral(Rcc(**rcc_init(block)), base=RCC_BASE)
    rtc = CountingRtc('', rtcclk_hz=None)
    dev = m.add_peripheral(rtc, base=RTC_BASE,
                           clocks={'rtc_ck': rcc.clock_out('rtc_ck')})
    a = m.add_peripheral(EdgeProbe(rtc), base=PROBE_A)
    w = m.add_peripheral(EdgeProbe(rtc), base=PROBE_W)
    m.add_peripheral(StampProbe(), base=STAMP)
    dev.irq_out[0].connect(a.gpio_in(0))
    dev.irq_out[2].connect(w.gpio_in(0))
    sec = Attrs(secure=True)

    def wr(addr, value, attrs=None):
        m.memory.write(addr, value.to_bytes(4, 'little'), attrs=attrs)

    bdcr = RCC_BASE + 0x140
    wr(RCC_BASE + 0x0C, 1 << 8)                 # HSEON
    wr(RCC_BASE + 0x44, 0x3F)                   # RTCDIV: HSE / 64
    wr(bdcr, 0x20 | 3 << 16 | 1 << 20)          # RTCSRC=HSE, RTCCKEN
    for off, value in ((0x24, 0xCA), (0x24, 0x53),  # WPR
                       (0xC, 0x80),                 # INIT
                       (0x10, 124 << 16 | 2999),    # PRER: 1 Hz
                       (0xC, 0),                    # leave INIT
                       (0x20, 0xE00B),              # SMCR: WUTDPROT=0
                       (0x40, 0x8000_0002),         # ALRMAR: 00:00:02
                       (0x14, 0),                   # WUTR: WUT = 0
                       # CR: WUCKSEL ck_spre, ALRAE, WUTE, ALRAIE, WUTIE
                       (0x18, 4 | 1 << 8 | 1 << 10 | 1 << 12 | 1 << 14)):
        wr(RTC_BASE + off, value, sec)
    wr(bdcr, 0x20 | 3 << 16)                    # gate the RTC clock
    rtc.counting = True


# U481: the LPTIM's autoreload match without a guest access.  A
# ClockSource drives the Lptim's ker_ck at 32768 Hz (the LSE); LPTIM_PROG
# (llvm-mc -triple=armv7a -mcpu=cortex-a15, at 0) programs the Lptim at
# LPTIM_BASE as Linux's stm32_clkevent_lp_set_timer does on an MP15
# (CR 0, IER ARRMIE, CR ENABLE, ARR 0x4000, CR SNGSTRT | ENABLE: a
# one-shot event 16384 clocks = 0.5 s ahead), writes STAMP (the virtual
# time just after the start) and idles in WFI.  The Lptim output drives
# an EdgeProbe at PROBE_A; CountingLptim counts the guest's accesses
# (five; the expiry is no access).
#   movw r0, #0; movt r0, #0x4008
#   mov r1, #0; str r1, [r0, #0x10]; mov r1, #2; str r1, [r0, #0x8]
#   mov r1, #1; str r1, [r0, #0x10]; mov r1, #0x4000; str r1, [r0, #0x18]
#   mov r1, #3; str r1, [r0, #0x10]
#   movw r3, #0; movt r3, #0x4007; str r1, [r3]
#   1: wfi; b 1b
LPTIM_BASE = 0x4008_0000
LPTIM_HZ = 32_768
LPTIM_PROG = struct.pack(
    '<17I',
    0xe3000000, 0xe3440008, 0xe3a01000, 0xe5801010,     # 0x00
    0xe3a01002, 0xe5801008, 0xe3a01001, 0xe5801010,     # 0x10
    0xe3a01901, 0xe5801018, 0xe3a01003, 0xe5801010,     # 0x20
    0xe3003000, 0xe3443007, 0xe5831000, 0xe320f003,     # 0x30
    0xeafffffd)                                         # 0x40


class ClockSource(Peripheral):
    """No register: clock output ``out`` at ``hz`` from every reset."""

    REGIONS = (MMIORegion('clk', 0x4, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    CLOCK_OUTPUTS = ('out',)

    def __init__(self, hz):
        self.hz = hz

    def reset(self, kind):
        self.handle.set_clock('out', self.hz)

    def read(self, region, offset, size, attrs):
        return 0


class CountingLptim(Lptim):
    """An Lptim that counts its read/write callbacks."""

    def __init__(self, regs, **kw):
        self.accesses = 0
        super().__init__(regs, **kw)

    def read(self, region, offset, size, attrs):
        self.accesses += 1
        return super().read(region, offset, size, attrs)

    def write(self, region, offset, value, size, attrs):
        self.accesses += 1
        super().write(region, offset, value, size, attrs)


def lptim_events(m):
    """An Lptim clocked by a ClockSource, started by the guest (above);
    its output drives an EdgeProbe at PROBE_A."""
    _machine(m, LPTIM_PROG)
    src = m.add_peripheral(ClockSource(LPTIM_HZ), base=RCC_BASE)
    lptim = CountingLptim('')
    dev = m.add_peripheral(lptim, base=LPTIM_BASE,
                           clocks={'ker_ck': src.clock_out('out')})
    a = m.add_peripheral(EdgeProbe(lptim), base=PROBE_A)
    m.add_peripheral(StampProbe(), base=STAMP)
    dev.irq_out[0].connect(a.gpio_in(0))
