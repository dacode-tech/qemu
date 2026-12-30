#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP15x BSEC, HSEM, IPCC, RNG, RTC and TAMP Python peripherals
# (E11 W4, U373; pyqemu.machines.stm32mp1_peripherals):
#
# - pure Python: each model's registers, reset, IRQ outputs and events
#   driven through read/write with a bound PeripheralHandle (no QEMU),
#   the SVD-derived init and the DK2 machine IR's Python nodes and GIC
#   links (over the pinned ST SVD when it is available, as
#   test_stm32mp157c_dk2.py);
# - with a build tree: the DK2 machine built in a fresh child process,
#   the models reached through the secure/non-secure views (OTP profile,
#   TAMP backup registers kept over a machine reset, HSEM core ids and
#   reset, IPCC RX0 pending at its GIC SPI, RNG, RTC), so an svd_stub
#   left in their place fails;
# - U386: the RTC's alarm matching computed from the masks (checked
#   against stepping), its timer requests (alarm, wakeup/WUTF with each
#   clock, INIT, reset, backup-domain reset, SMCR routing) through a
#   bound handle, and, with a build tree, its alarm and secure wakeup
#   outputs rising in a spawned child whose guest never accesses it
#   (default clock and icount);
# - U391: the RTC PRER divisors (calendar, SSR and ck_spre wakeup
#   rates), WUCKSEL choices with a non-default PRER, RTC_CR/PRER/ICSR
#   write rules and SVD reset values, an injected RTCCLK, and with a
#   build tree the idle alarm/wakeup timing at a non-default PRER;
# - U388, with a build tree: RTC alarm/wakeup and TAMP tamper interrupts
#   pending across a machine reset are pending at their GIC SPIs again
#   after it, with no access to the RTC or TAMP;
# - with a build tree and the link runtime (protobuf, the schema): the
#   HSEM one-owner synchronous path in two spawned children (D71), the
#   M4 side's HsemProxy accesses executed by the owner's model with core
#   id 2 before the next instruction; skipped (77) without them.
#
# Run:
#   tests/pyqemu/test_stm32mp1_peripherals.py
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_stm32mp1_peripherals.py \
#       --pkgdir <build>/pyqemu --gendir <build> [--module qemu._qemu_arm] \
#       [-k NAME] [-x NAME]

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
GENDIR = os.environ.get('PYQEMU_LINK_GENDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
SVD_ENV = 'PYQEMU_STM32MP157_SVD'
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
WHEEL = os.path.join(SRCROOT, 'python', 'wheels',
                     'qemu_qmp-0.0.6-py3-none-any.whl')
for p in (WHEEL, os.path.join(SRCROOT, 'python'), SRCROOT, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)
sys.dont_write_bytecode = True

# pylint: disable=wrong-import-position
from pyqemu.catalogue import InputCache  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    Access, Field, ProvenanceError, Register, RegisterBlock, SchemaError,
)
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
from pyqemu.machines import stm32mp1_peripherals as mp  # noqa: E402
from pyqemu.machines import stm32mp157 as soc  # noqa: E402
from pyqemu.peripheral import (  # noqa: E402
    Attrs, PeripheralBusError, PeripheralDecodeError, PeripheralHandle,
)
import stm32mp157_synth as synth  # noqa: E402
import stm32mp1_periph_build as pb  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
LOCK = 1 << 31
NS = Attrs()
SEC = Attrs(secure=True)
MCU = Attrs(requester_id=mp.HSEM_MCU_REQUESTER)
_SVD = []


def svd():
    """The imported ST SVD, or None when it is not available locally."""
    if not _SVD:
        try:
            _SVD.append(dk2.load_svd(InputCache.user(allow_fetch=False),
                                     local=os.environ.get(SVD_ENV) or None))
        except ProvenanceError as e:
            _SVD.append(None)
            print(f'note: no STM32MP157 SVD ({e})')
    return _SVD[0]


def bind(p, name='dev'):
    """Bind a handle as add_peripheral would (no link service)."""
    p.handle = PeripheralHandle(name, p.IRQ_OUTPUTS, tuple(p.LINK_PORTS),
                                gpio_inputs=p.GPIO_INPUTS,
                                clock_inputs=p.CLOCK_INPUTS,
                                clock_outputs=p.CLOCK_OUTPUTS)
    p.reset(None)
    return p


def rd(p, off, attrs=NS, size=4):
    return p.read(0, off, size, attrs)


def wr(p, off, value, attrs=NS, size=4):
    p.write(0, off, value, size, attrs)


def irqs(p):
    return [p.handle.irq(n) for n in range(p.IRQ_OUTPUTS)]


# --- pure Python ------------------------------------------------------------

def test_regs_init():
    """SVD table: reset, field write mask, write-only reads 0, bad shape."""
    rw, ro, wo = Access.RW, Access.RO, Access.WO
    # plain registers of an HSEM (offsets it has no behaviour for)
    block = RegisterBlock('x-block', 'x', 'little', 32, registers=(
        Register('A', 0x300, 32, rw, 0x5, 0xffff_ffff,
                 fields=(Field('F', 0, 4, rw), Field('S', 4, 4, ro))),
        Register('W', 0x304, 32, wo, 0, 0xffff_ffff),
        Register('K', 0x3F0, 32, ro, 0x21, 0xffff_ffff)))
    assert mp.regs_init(block, 0x400) == '300:5:ffffff0f:ffffffff,' \
        '304:0:ffffffff:0,3f0:21:0:ffffffff'
    r = mp.Hsem(mp.regs_init(block, 0x400))
    wr(r, 0x300, 0x1_00ff)
    assert rd(r, 0x300) == 0x1_000f and rd(r, 0x3F0) == 0x21
    wr(r, 0x301, 0x3, size=1)
    assert rd(r, 0x300) == 0x1_030f and rd(r, 0x301, size=1) == 3
    wr(r, 0x304, 0x1234)
    wr(r, 0x3F0, 0)
    assert rd(r, 0x304) == 0 and rd(r, 0x3F0) == 0x21
    assert rd(r, 0x308) == 0                             # outside the table
    r.reset(None)
    assert rd(r, 0x300) == 0x5
    try:
        mp.regs_init(block, 0x100)
    except SchemaError:
        pass
    else:
        raise AssertionError('a register outside the block accepted')
    for bad in ('0:0:0', 'x:0:0:0', '2:0:0:0', '400:0:0:0', '0:0:0:0,0:0:0:0'):
        try:
            mp.Hsem(bad)
        except ValueError:
            continue
        raise AssertionError(f'regs {bad!r} accepted')


def test_bsec():
    """BSEC: DK2 profile, OTP mode, ops, sticky locks, OTP_LOCK."""
    b = bind(mp.Bsec('', mp.otp_text()))
    data = 0x200
    assert b.mode == mp.BSEC_OPEN
    assert rd(b, data + 4 * 16) == 0x1000_0000          # package AC
    assert rd(b, data + 4 * 59, SEC) == 0x1272_2301     # MB1272 C-01
    assert rd(b, data + 4 * 1) == 0
    assert rd(b, 0xC) == 1                               # SECURE, no PWRON
    assert rd(b, 0x14) == 0xE                            # DENABLE: open
    # no power: no operation
    wr(b, 0x8, 0x5, SEC)
    wr(b, 0x4, 0x100 | 70, SEC)
    assert b.fuse(70) == 0
    wr(b, 0x0, 0xF, SEC)                                # PWRUP
    assert rd(b, 0xC) == 1 | 1 << 5                      # PWRON
    wr(b, 0x4, 0x100 | 70, SEC)                         # program
    assert b.fuse(70) == 5 and rd(b, data + 4 * 70, SEC) == 0
    wr(b, 0x4, 70, SEC)                                 # reload shadow
    assert rd(b, data + 4 * 70, SEC) == 5
    # SPLOCK: programming refused, PROGFAIL; sticky (a 0 clears nothing)
    wr(b, 0x6C, 1 << (70 - 64), SEC)
    wr(b, 0x6C, 0, SEC)
    assert rd(b, 0x6C) == 1 << 6
    wr(b, 0x8, 0x8, SEC)
    wr(b, 0x4, 0x100 | 70, SEC)
    assert b.fuse(70) == 5 and rd(b, 0xC) & (1 << 4)
    # SRLOCK: a reload keeps the shadow (write-1-to-set, no key)
    wr(b, 0x8, 0x7, SEC)
    wr(b, 0x4, 0x100 | 71, SEC)
    assert b.fuse(71) == 7 and not rd(b, 0xC) & (1 << 4)
    wr(b, 0x9C, 1 << (71 - 64), SEC)
    wr(b, 0x9C, 0, SEC)
    assert rd(b, 0x9C) == 1 << 7
    wr(b, 0x4, 71, SEC)
    assert rd(b, data + 4 * 71, SEC) == 0
    # SWLOCK: a shadow write is ignored
    wr(b, data + 4 * 5, 0xAB, SEC)
    wr(b, 0x7C, 1 << 5, SEC)
    wr(b, data + 4 * 5, 0xCD, SEC)
    assert rd(b, data + 4 * 5) == 0xAB
    # permanent lock (TF-A encoding): word 2 (lock word 0, bits 5:4)
    wr(b, 0x8, 3 << 4, SEC)
    wr(b, 0x4, 0x300 | 0, SEC)
    assert rd(b, 0x4C) == 1 << 2
    wr(b, 0x8, 1, SEC)
    wr(b, 0x4, 0x100 | 2, SEC)
    assert b.fuse(2) == 0 and rd(b, 0xC) & (1 << 4)
    # upper word 40 (lock word 4 + 0, bit 8)
    wr(b, 0x8, 1 << 8, SEC)
    wr(b, 0x4, 0x300 | 4, SEC)
    assert rd(b, 0x50) == 1 << 8
    # reset: fuses and permanent locks stay, sticky locks and shadows
    # are reset/reloaded
    b.reset(None)
    assert b.fuse(70) == 5 and rd(b, data + 4 * 70, SEC) == 5
    assert rd(b, data + 4 * 71, SEC) == 7 and rd(b, data + 4 * 5) == 0
    assert rd(b, 0x6C) == rd(b, 0x9C) == rd(b, 0x7C) == 0
    assert rd(b, 0x4C) == 1 << 2 and rd(b, 0xC) == 1
    assert rd(b, 0x0) == 0xE
    # byte lanes of a shadow register
    assert rd(b, data + 4 * 16 + 2, size=2) == 0x1000
    # a bad profile fails at construction
    for bad in ('60:1', 'zz:1', '1'):
        try:
            mp.Bsec('', bad)
        except ValueError:
            continue
        raise AssertionError(f'otp {bad!r} accepted')


def test_bsec_lock_register():
    """BSEC_OTP_LOCK: sticky; GPLOCK, DENREG, OTP (upper reload)."""
    b = bind(mp.Bsec('', mp.otp_text()))
    wr(b, 0x0, 1, SEC)
    wr(b, 0x14, 0x20, SEC)                              # DENABLE: SPIDEN
    assert rd(b, 0x14) == 0x20
    wr(b, 0x10, 1 << 2 | 1 << 4 | 1, SEC)               # DENREG, GPLOCK, OTP
    wr(b, 0x10, 0, SEC)                                 # sticky
    assert rd(b, 0x10) == 0x15
    wr(b, 0x14, 0xE, SEC)                               # DENABLE locked
    assert rd(b, 0x14) == 0x20
    wr(b, 0x8, 1, SEC)
    wr(b, 0x4, 0x100 | 3, SEC)                          # GPLOCK: no program
    assert b.fuse(3) == 0 and rd(b, 0xC) & (1 << 4)
    wr(b, 0x4, 0x300 | 0, SEC)                          # nor a lock
    assert rd(b, 0x4C) == 0
    wr(b, data_off(59), 0, SEC)                         # shadow write
    wr(b, 0x4, 59, SEC)                                 # OTP: no reload
    assert rd(b, data_off(59), SEC) == 0
    wr(b, 0x4, 16, SEC)                                 # lower reloads
    assert rd(b, data_off(16)) == 0x1000_0000
    b.reset(None)
    assert rd(b, 0x10) == 0 and rd(b, 0x14) == 0xE
    assert rd(b, data_off(59), SEC) == 0x1272_2301


def data_off(word):
    return 0x200 + 4 * word


def test_bsec_trustzone():
    """BSEC TrustZone (RM0436): NS writes and NS upper reads: SLVERR."""
    b = bind(mp.Bsec('', mp.otp_text()))
    for off in (0x0, 0x4, 0x10, 0x14, 0x7C, data_off(3), data_off(40)):
        bus_error(lambda o=off: wr(b, o, 1))
        bus_error(lambda o=off: wr(b, o, 1, Attrs(unspecified=True)))
    assert rd(b, 0x0) == 0xE and rd(b, 0x7C) == 0      # nothing changed
    assert rd(b, data_off(16)) == 0x1000_0000           # NS lower read
    bus_error(lambda: rd(b, data_off(59)))              # NS upper read
    assert rd(b, data_off(59), SEC) == 0x1272_2301
    # the secure world opens nothing more: the rules are fixed by mode
    wr(b, 0x10, 0x1F, SEC)
    bus_error(lambda: wr(b, 0x8, 1))
    # closed device: same permissions, DENABLE resets to 0
    c = bind(mp.Bsec('', mp.otp_text(((0, 0x45),))))
    assert c.mode == mp.BSEC_CLOSED and rd(c, 0x14) == 0 and rd(c, 0xC) == 1
    # OTP-INVALID: nothing writable, control secure-read only, upper 0
    v = bind(mp.Bsec('', mp.otp_text(((0, 0x0), (40, 0x99)))))
    assert v.mode == mp.BSEC_INVALID and rd(v, 0xC, SEC) == 1 << 2
    bus_error(lambda: rd(v, 0xC))
    bus_error(lambda: rd(v, data_off(1), SEC))
    bus_error(lambda: wr(v, 0x0, 1, SEC))
    assert v._shadow[40] == 0          # pylint: disable=protected-access
    for cfg0, mode in ((0x05, 'open'), (0x28, 'open'), (0x0C, 'open'),
                       (0x21, 'open'), (0x65, 'closed'), (0x17, 'open'),
                       (0x01, 'invalid'), (0x40, 'invalid')):
        assert mp.otp_mode(cfg0) == mode, (cfg0, mode)


def bus_error(fn):
    try:
        fn()
    except PeripheralBusError:
        return
    raise AssertionError('no bus error')


def test_hsem():
    """HSEM: core ids, one/two-step lock, unlock, CR clear, IRQs, reset."""
    h = bind(mp.Hsem(''), 'hsem')
    assert mp.Hsem.coreid(None) == mp.Hsem.coreid(NS) == 1
    assert mp.Hsem.coreid(Attrs(unspecified=True)) == 1
    assert mp.Hsem.coreid(MCU) == 2
    # one-step lock by the MPU; the MCU's then fails
    assert rd(h, 0x80) == LOCK | 0x100
    assert rd(h, 0x80, MCU) == LOCK | 0x100
    assert h.semaphore(0) == (1, 0)
    # two-step lock: a COREID other than the master's is ignored
    wr(h, 0x4, LOCK | 0x100 | 5, MCU)
    assert rd(h, 0x4) == 0
    wr(h, 0x4, LOCK | 0x200 | 5, MCU)
    assert rd(h, 0x4) == LOCK | 0x205 and rd(h, 0x6, size=2) == 0x8000
    wr(h, 0x4, LOCK | 0x100 | 5)                         # held: no change
    assert h.semaphore(1) == (2, 5)
    # unlock: owner COREID and PROCID only
    wr(h, 0x4, 0x200 | 4, MCU)
    wr(h, 0x4, 0x200 | 5)                                # MPU: not its core
    assert h.semaphore(1) == (2, 5)
    wr(h, 0x100, 1 << 1)                                 # C1IER
    wr(h, 0x110, 1 << 1)                                 # C2IER
    assert irqs(h) == [False, False]
    dropped = h.handle.stats['dropped']
    wr(h, 0x4, 0x200 | 5, MCU)
    assert h.semaphore(1) is None
    assert rd(h, 0x108) == rd(h, 0x118) == 1 << 1        # ISR both cores
    assert rd(h, 0x10C) == 1 << 1 and irqs(h) == [True, True]
    # the MCU line went to the mcu_irq link port (no link: dropped)
    assert h.handle.stats['dropped'] == dropped + 1
    wr(h, 0x104, 1 << 1)                                 # C1ICR
    assert rd(h, 0x108) == 0 and rd(h, 0x104) == 0
    assert irqs(h) == [False, True]
    wr(h, 0x114, 1 << 1)
    assert irqs(h) == [False, False]
    assert h.handle.stats['dropped'] == dropped + 2
    # HSEM_CR: the key must match HSEM_KEYR
    wr(h, 0x144, 0x1234_FFFF)
    assert rd(h, 0x144) == 0x1234_0000
    assert rd(h, 0x8C, MCU) == LOCK | 0x200
    wr(h, 0x10, LOCK | 0x200 | 9, MCU)
    wr(h, 0x140, 0x4321_0200)
    assert h.semaphore(3) and h.semaphore(4)
    wr(h, 0x140, 0x1234_0200)
    assert h.semaphore(3) is None and h.semaphore(4) is None
    assert h.semaphore(0) == (1, 0)                      # the MPU's stays
    assert rd(h, 0x140) == 0
    # SVD-only registers read their table values, reset frees everything
    wr(h, 0x100, 1)
    wr(h, 0x0, 0x100)
    assert irqs(h)[0]
    h.reset(None)
    assert all(h.semaphore(n) is None for n in range(32))
    assert irqs(h) == [False, False] and rd(h, 0x100) == 0
    assert rd(h, 0x144) == 0
    # the link ports: the served mcu port's template gives core id 2,
    # the proxy is a synchronous blocking proxy of the same region
    ports = {p.name: p for p in mp.Hsem.LINK_PORTS}
    assert ports['mcu'].serves and ports['mcu'].attrs == MCU
    assert ports['mcu_irq'].sends and ports['mcu_irq'].kind == 'irq'
    proxy = {p.name: p for p in mp.HsemProxy.LINK_PORTS}
    assert proxy['hsem'].sync and proxy['hsem'].region == 'hsem'
    assert mp.HsemProxy.REGIONS[0].size == mp.Hsem.REGIONS[0].size
    hp = bind(mp.HsemProxy(), 'hsem')
    hp.link_event('irq', 0, True, 1, 2)
    assert irqs(hp) == [True]
    hp.link_event('irq', 0, False, 1, 2)
    assert irqs(hp) == [False]
    for fn in (lambda: rd(hp, 0x80), lambda: wr(hp, 0x0, 1)):
        try:
            fn()
        except PeripheralDecodeError:
            continue
        raise AssertionError('a proxied access reached the model')


def test_ipcc():
    """IPCC: set/clear, status, masks, RX-occupied/TX-free IRQs, reset."""
    c = bind(mp.Ipcc(''))
    assert rd(c, 0x3F0) & 0xFF == mp.IPCC_CHANNELS
    assert rd(c, 0x4) == 0xffff_ffff and irqs(c) == [False] * 4
    wr(c, 0x0, 0x1_0001)                                 # C1: RXOIE, TXFIE
    assert irqs(c) == [False] * 4                        # all masked
    wr(c, 0x4, 0)                                        # C1MR: unmask
    assert irqs(c) == [False, True, False, False]        # TX free
    wr(c, 0x8, 0x3F << 16)                               # C1 sets ch0-5
    assert rd(c, 0xC) == 0x3F and rd(c, 0x8) == 0
    assert irqs(c) == [False, False, False, False]
    wr(c, 0x10, 0x1)                                     # C2: RXOIE
    wr(c, 0x14, 0x3E)                                    # C2MR: ch0 only
    assert irqs(c) == [False, False, True, False]
    wr(c, 0x18, 1)                                       # C2 clears ch0
    assert rd(c, 0xC) == 0x3E and irqs(c) == [False, True, False, False]
    wr(c, 0x18, 1 << 18)                                 # C2 sets ch2
    assert rd(c, 0x1C) == 0x4 and irqs(c)[0]
    wr(c, 0x8, 1 << 2)                                   # C1 clears ch2
    assert rd(c, 0x1C) == 0 and not irqs(c)[0]
    wr(c, 0xC, 0xFF)                                     # status is RO
    wr(c, 0x3F0, 0)
    assert rd(c, 0xC) == 0x3E and rd(c, 0x3F0) & 0xFF == 6
    c.reset(None)
    assert rd(c, 0xC) == 0 and rd(c, 0x0) == 0 and irqs(c) == [False] * 4


def test_rng():
    """RNG: host entropy by default, injected source, errors, IE, reset."""
    r = bind(mp.Rng(''))
    assert r.source is os.urandom
    assert rd(r, 0x4) == 0 and rd(r, 0x8) == 0
    wr(r, 0x0, 1 << 2)
    assert rd(r, 0x4) == 1
    seq = [rd(r, 0x8) for _ in range(16)]
    assert all(seq) and len(set(seq)) == 16              # host data
    other = mp.Rng('')
    wr(other, 0x0, 1 << 2)
    assert [rd(other, 0x8) for _ in range(16)] != seq
    # an injected source: its bytes, zero words skipped
    feed = iter([b'\0\0\0\0', b'\x01\x02\x03\x04', b'\xff\0\0\0'])
    t = bind(mp.Rng('', source=lambda n: next(feed)))
    wr(t, 0x0, 1 << 2)
    assert [rd(t, 0x8), rd(t, 0x8)] == [0x0403_0201, 0xff]
    # the source fails: seed error (SECS, SEIS), DR reads 0, IRQ with IE
    assert rd(t, 0x8) == 0
    assert rd(t, 0x4) == (1 << 2) | (1 << 6)
    wr(t, 0x0, 3 << 2)
    assert irqs(t) == [True]
    wr(t, 0x4, 0)                                        # SEIS rc_w0
    assert rd(t, 0x4) == 1 << 2
    t.reset(None)
    assert irqs(t) == [False] and rd(t, 0x0) == 0 and rd(t, 0x4) == 0
    wr(r, 0x0, 3 << 2)
    assert irqs(r) == [True]
    r.reset(None)
    assert irqs(r) == [False]
    try:
        mp.Rng('', source=1)
    except TypeError:
        pass
    else:
        raise AssertionError('a non-callable source accepted')


def set_calendar(t, tr, dr, attrs=NS):
    wr(t, 0x24, 0xCA, attrs)
    wr(t, 0x24, 0x53, attrs)
    wr(t, 0xC, 1 << 7, attrs)
    wr(t, 0x0, tr, attrs)
    wr(t, 0x4, dr, attrs)
    wr(t, 0xC, 0, attrs)


def test_rtc():
    """RTC: WPR, init mode, INITS, alarm A event/IRQ, backup domain."""
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock            # pylint: disable=protected-access
    assert rd(t, 0x4) == 0x2101 and rd(t, 0xC) == 0x7    # SVD reset: WF
    assert rd(t, 0x8) == 0                               # SSR reset value
    assert rd(t, 0x20) == 0xE00F                         # all unprotected
    wr(t, 0xC, 1 << 7)                                   # locked: ignored
    assert not rd(t, 0xC) & (1 << 6)
    wr(t, 0x24, 0xCA)
    wr(t, 0x24, 0x53)
    wr(t, 0x0, 0x23_5958)                                # not in init mode
    assert rd(t, 0x0) == 0
    wr(t, 0xC, 1 << 7)
    assert rd(t, 0xC) & 0xE0 == 0xC0                     # INIT, INITF
    wr(t, 0x0, 0x23_5958)                                # 23:59:58
    wr(t, 0x4, 0x26_9231)                                # 2026-12-31 Thu
    wr(t, 0xC, 0)
    vclock[0] = 100_000                  # two RTCCLK cycles set RSF
    assert rd(t, 0xC) & 0xF0 == 0x30                     # RSF, INITS
    assert rd(t, 0x8) == 0xFF                            # SSR: PREDIV_S
    # alarm A at 00:00:00, any date (MSK4)
    wr(t, 0x40, 1 << 31)
    wr(t, 0x18, 1 << 8 | 1 << 12)                        # ALRAE, ALRAIE
    assert not rd(t, 0xC) & 1                            # ALRAWF drops
    wr(t, 0x40, 0)                                       # alarm enabled
    assert rd(t, 0x40) == 1 << 31
    t.advance(1)
    assert rd(t, 0x50) == 0 and irqs(t) == [False] * 4
    t.advance(1)
    assert rd(t, 0x0) == 0 and rd(t, 0x4) == 0x27_A101   # 2027-01-01 Fri
    assert rd(t, 0x50) == 1 and rd(t, 0x54) == 1 and rd(t, 0x58) == 0
    assert irqs(t) == [True, False, False, False]
    # the level survives a reset: reset() keeps driving it (U388); the
    # GIC side is test_reset_irq_redrive
    t.reset(None)
    assert irqs(t) == [True, False, False, False]
    assert rd(t, 0x50) == 1 and irqs(t) == [True, False, False, False]
    wr(t, 0x5C, 1)                                       # SCR
    assert rd(t, 0x50) == 0 and irqs(t) == [False] * 4
    # the protection locks again on a wrong key
    wr(t, 0x24, 0xFF)
    wr(t, 0x18, 0)
    assert rd(t, 0x18) == 1 << 8 | 1 << 12
    # a system reset keeps the calendar and the WPR unlock state
    # (RM0436 50.3.9: the protection mechanism is not affected)
    wr(t, 0x24, 0xCA)
    wr(t, 0x24, 0x53)
    t.reset(None)
    wr(t, 0x18, 0)
    assert rd(t, 0x18) == 0 and rd(t, 0x4) >> 16 == 0x27
    # backup-domain reset restores the SVD values and relocks WPR
    wr(t, 0x24, 0xCA)
    wr(t, 0x24, 0x53)
    t.backup_reset()
    assert rd(t, 0x4) == 0x2101 and rd(t, 0x18) == 0 and rd(t, 0x0) == 0
    assert rd(t, 0xC) == 0x7 and rd(t, 0x8) == 0         # SVD reset values
    wr(t, 0xC, 1 << 7)                                   # locked: ignored
    assert not rd(t, 0xC) & 0x80


def test_rtc_clock():
    """RTC driven by a clock: the calendar advances, the alarm fires."""
    now = [5 * 10**9]
    t = bind(mp.Rtc('', clock=lambda: now[0]))
    set_calendar(t, 0x12_0000, 0x26_B225)                # 2026-12-25 Fri
    assert rd(t, 0x0) == 0x12_0000
    now[0] += 61 * 10**9 + 5
    assert rd(t, 0x0) == 0x12_0101                       # +61 s
    # alarm B at 12:02:00 (date masked), enabled
    wr(t, 0x48, 1 << 31 | 0x12_0200)
    wr(t, 0x18, 1 << 9 | 1 << 13)
    now[0] += 58 * 10**9
    assert rd(t, 0x50) == 0
    now[0] += 2 * 10**9
    assert rd(t, 0x50) == 2 and irqs(t) == [True, False, False, False]
    # init mode stops it, leaving it restarts from the clock
    wr(t, 0x24, 0xCA)
    wr(t, 0x24, 0x53)
    wr(t, 0xC, 1 << 7)
    now[0] += 3600 * 10**9
    wr(t, 0xC, 0)
    assert rd(t, 0x0) == 0x12_0201
    # a long gap jumps (three days later, same time)
    now[0] += 3 * 86400 * 10**9
    assert rd(t, 0x4) == 0x26_3228                       # 2026-12-28 Mon
    try:
        mp.Rtc('', clock=3)
    except TypeError:
        pass
    else:
        raise AssertionError('a non-callable clock accepted')


def test_rtc_vclock():
    """The RTC without an injected clock follows handle.vtime_ns."""
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock          # pylint: disable=protected-access
    assert t.handle.vtime_ns == 0
    vclock[0] = 3 * 10**9 + 1                            # the extension
    assert rd(t, 0x0) == 0x03 and t.handle.vtime_ns == vclock[0]
    set_calendar(t, 0x09_5900, 0x26_B225)                # 09:59:00
    vclock[0] += 60 * 10**9
    assert rd(t, 0x0) == 0x10_0000                       # +60 s
    # a machine reset keeps the calendar running (virtual time goes on)
    t.reset(None)
    vclock[0] += 5 * 10**9
    assert rd(t, 0x0) == 0x10_0005
    # an unbound RTC without a clock stands still
    u = mp.Rtc('')
    u.advance(0)
    assert rd(u, 0x0) == 0


def test_rtc_trustzone():
    """RTC_SMCR (RM0436): secure-only SMCR, DECPROT, per-feature bits."""
    t = bind(mp.Rtc(''))
    # at reset every register is writable by both worlds but SMCR
    wr(t, 0x20, 0)
    assert rd(t, 0x20) == 0xE00F
    set_calendar(t, 0x08_0000, 0x26_B225)
    assert rd(t, 0x0) == 0x08_0000
    # ALRADPROT=0: alarm A secure; its flag goes to the secure line
    wr(t, 0x20, 0xE00E, SEC)
    assert rd(t, 0x20) == 0xE00E
    wr(t, 0x40, 1 << 31 | 1 << 23 | 1 << 15 | 0x01)      # NS: ignored
    assert rd(t, 0x40) == 0
    wr(t, 0x18, 1 << 8 | 1 << 12 | 1 << 9)               # NS: ALRB only
    assert rd(t, 0x18) == 1 << 9
    wr(t, 0x40, 1 << 31 | 1 << 23 | 1 << 15 | 0x01, SEC)
    wr(t, 0x18, 1 << 8 | 1 << 12 | 1 << 9, SEC)
    t.advance(1)
    assert rd(t, 0x50) == 1 and rd(t, 0x54) == 0 and rd(t, 0x58) == 1
    assert irqs(t) == [False, False, True, False]
    wr(t, 0x5C, 1)                                       # NS clear: ignored
    assert rd(t, 0x50) == 1
    wr(t, 0x5C, 1, SEC)
    assert rd(t, 0x50) == 0 and irqs(t) == [False] * 4
    # INITDPROT=0: calendar, WPR and INIT secure
    wr(t, 0x20, 0xA00F, SEC)
    wr(t, 0x24, 0xCA)
    wr(t, 0x24, 0x53)
    wr(t, 0xC, 1 << 7)
    assert not rd(t, 0xC) & (1 << 7)
    # DECPROT=0: everything secure-write, reads still open
    wr(t, 0x20, 0x600F, SEC)
    wr(t, 0x28, 1)                                       # CALR
    assert rd(t, 0x28) == 0 and rd(t, 0x0) == 0x08_0001
    wr(t, 0x28, 1, SEC)
    assert rd(t, 0x28) == 1
    # SMCR is backup domain: a system reset keeps it
    t.reset(None)
    assert rd(t, 0x20) == 0x600F
    t.backup_reset()
    assert rd(t, 0x20) == 0xE00F


def _brute_next(alrm, after, limit):
    """The first second after ``after`` (within ``limit`` s) matching
    ``alrm``, by stepping and comparing the BCD fields as the part."""
    t = after
    for _ in range(limit):
        t += datetime.timedelta(seconds=1)
        bcd = mp._bcd                    # pylint: disable=protected-access
        if not alrm >> 7 & 1 and alrm & 0x7F != bcd(t.second):
            continue
        if not alrm >> 15 & 1 and alrm >> 8 & 0x7F != bcd(t.minute):
            continue
        if not alrm >> 23 & 1 and alrm >> 16 & 0x3F != bcd(t.hour):
            continue
        if not alrm >> 31 & 1:
            if alrm >> 30 & 1:
                if alrm >> 24 & 0xF != t.isoweekday():
                    continue
            elif alrm >> 24 & 0x3F != bcd(t.day):
                continue
        return t
    return None


def test_rtc_alarm_next():
    """U386: an alarm's next match from its masks, not by stepping."""
    dt = datetime.datetime
    start = dt(2026, 12, 31, 23, 58, 30)
    msk = 1 << 31 | 1 << 23 | 1 << 15 | 1 << 7
    for alrm in (msk, msk & ~(1 << 7) | 0x30,                 # ss = 30
                 1 << 31 | 1 << 23 | 0x05_00,                 # mm:ss 05:00
                 1 << 31 | 0x00_00_00,                        # 00:00:00
                 1 << 31 | 0x23_59_00,                        # 23:59:00
                 1 << 31 | 1 << 7 | 0x12_02_00,               # 12:02:xx
                 0x01_00_00_10):                              # day 1
        want = _brute_next(alrm, start, 2 * 86400)
        assert want is not None, hex(alrm)
        assert mp.alarm_next(alrm, start) == want, (hex(alrm), want)
    # strictly after: the current second does not match again
    assert mp.alarm_next(msk, start) == start + datetime.timedelta(seconds=1)
    # long gaps: day 31 skips the short months, a weekday the week
    assert mp.alarm_next(0x31_00_00_00, dt(2027, 2, 1)) == \
        dt(2027, 3, 31)
    assert mp.alarm_next(0x29_00_00_00, dt(2027, 2, 1)) == \
        dt(2027, 3, 29)
    assert mp.alarm_next(1 << 30 | 0x01_08_00_00, dt(2026, 12, 25)) == \
        dt(2026, 12, 28, 8)                                   # Mon 08:00
    # invalid BCD fields never match
    for bad in (msk & ~(1 << 7) | 0x7A, msk & ~(1 << 23) | 0x24 << 16,
                0x00_00_00_00 | 1 << 23 | 1 << 15 | 1 << 7,
                1 << 30 | 0x08 << 24 | 1 << 23 | 1 << 15 | 1 << 7):
        assert mp.alarm_next(bad, start) is None, hex(bad)


def unlock(t, attrs=NS):
    wr(t, 0x24, 0xCA, attrs)
    wr(t, 0x24, 0x53, attrs)


def deadline(t):
    return t.handle.timer_deadline_ns


def test_rtc_timer_requests():
    """U386: the RTC arms its timer for the next alarm/wakeup event."""
    S = 10**9
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock          # pylint: disable=protected-access
    timer = t.handle._timer            # pylint: disable=protected-access
    assert deadline(t) is None
    set_calendar(t, 0x23_5958, 0x26_9231)                # 23:59:58
    # alarm A at 00:00:00, any date: armed 2 s ahead
    wr(t, 0x40, 1 << 31)
    wr(t, 0x18, 1 << 8 | 1 << 12)
    assert deadline(t) == 2 * S and timer[0] is True
    timer[0] = False                                     # committed
    # the expiry (the extension sets vtime, clears the deadline)
    vclock[0], timer[1] = 2 * S, None
    t.timer_expired()
    assert t._sr == 1 and irqs(t) == [True, False, False, False]
    assert deadline(t) is None                           # flag set: idle
    wr(t, 0x5C, 1)                                       # SCR: next day
    assert deadline(t) == (2 + 86400) * S
    # initialization mode stops the calendar and the alarms
    unlock(t)
    wr(t, 0xC, 1 << 7)
    assert deadline(t) is None
    vclock[0] = 10 * S
    wr(t, 0xC, 0)                                        # restarts at 10 s
    assert deadline(t) == (10 + 86400) * S
    wr(t, 0x18, 0)                                       # disabled
    assert deadline(t) is None
    # wakeup on ck_spre, WUT 1: a 2 s period from the enable, no drift
    v = vclock[0] = 20 * S + 123
    wr(t, 0x14, 1)
    wr(t, 0x18, 4 | 1 << 10 | 1 << 14)
    assert rd(t, 0xC) & 4 == 0                           # WUTWF drops
    assert deadline(t) == v + 2 * S
    vclock[0] = v + 2 * S
    t.timer_expired()
    assert rd(t, 0x50) == 4 and irqs(t)[0] is True       # WUTF
    assert deadline(t) is None
    vclock[0] = v + 3 * S
    wr(t, 0x5C, 4)                                       # CWUTF
    assert irqs(t)[0] is False and deadline(t) == v + 4 * S
    vclock[0] = v + 9 * S + S // 2                       # no callback
    assert rd(t, 0x50) == 4                              # counted on access
    wr(t, 0x5C, 4)
    assert deadline(t) == v + 10 * S
    # INIT stops a ck_spre wakeup; it restarts when INIT is left
    wr(t, 0xC, 1 << 7)
    assert deadline(t) is None
    vclock[0] = v + 30 * S
    assert rd(t, 0x50) == 0
    wr(t, 0xC, 0)
    assert deadline(t) == v + 32 * S
    # RTCCLK/2, WUT 0: 2 cycles of 32768 Hz, rounded up to the ns
    wr(t, 0x18, 0)
    w = vclock[0] = 40 * S
    wr(t, 0x14, 0)
    wr(t, 0x18, 3 | 1 << 10 | 1 << 14)
    assert deadline(t) == w + 61036                      # 61035.156 ns
    # ... and it keeps counting in INIT
    wr(t, 0xC, 1 << 7)
    assert deadline(t) == w + 61036
    vclock[0] = w + S
    assert rd(t, 0x50) == 4
    wr(t, 0xC, 0)
    # a system reset: the extension cancelled the timer, reset() re-arms
    wr(t, 0x5C, 4)
    armed = deadline(t)
    assert armed is not None
    timer[0], timer[1] = False, None
    t.reset(None)
    assert deadline(t) == armed and timer[0] is True
    # a backup-domain reset stops the wakeup timer
    t.backup_reset()
    assert deadline(t) is None and rd(t, 0x18) == 0


def test_rtc_timer_secure_and_clock():
    """U386: a secure wakeup's WUTF on the secure output; an injected
    clock never arms the virtual timer; a long gap flags an alarm."""
    S = 10**9
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock          # pylint: disable=protected-access
    wr(t, 0x20, 0xE00B, SEC)                             # WUTDPROT=0
    unlock(t)
    wr(t, 0x14, 0)                                       # NS: ignored
    assert rd(t, 0x14) == 0xFFFF
    wr(t, 0x14, 0, SEC)
    wr(t, 0x18, 4 | 1 << 10 | 1 << 14)                   # NS: ignored
    assert rd(t, 0x18) == 0 and deadline(t) is None
    wr(t, 0x18, 4 | 1 << 10 | 1 << 14, SEC)
    assert deadline(t) == S
    vclock[0] = S
    t.timer_expired()
    assert rd(t, 0x58) == 4 and rd(t, 0x54) == 0
    assert irqs(t) == [False, False, True, False]
    # an injected clock: next_event_ns in its time, no timer request
    now = [0]
    u = bind(mp.Rtc('', clock=lambda: now[0]))
    set_calendar(u, 0x12_0000, 0x26_B225)                # Fri 12:00:00
    wr(u, 0x40, 1 << 31 | 0x12_00_30)                    # 12:00:30
    wr(u, 0x18, 1 << 8 | 1 << 12)
    assert u.next_event_ns() == 30 * S and deadline(u) is None
    now[0] = 30 * S
    u.timer_expired()
    assert rd(u, 0x50) == 1 and u.next_event_ns() is None
    # a gap of three days with the alarm in its middle (one jump)
    wr(u, 0x5C, 1)
    wr(u, 0x40, 0)
    wr(u, 0x18, 0)
    unlock(u)
    wr(u, 0x40, 0x27_09_00_00)                           # day 27 09:00
    wr(u, 0x18, 1 << 8)
    now[0] += 3 * 86400 * S
    assert rd(u, 0x4) == 0x26_3228 and rd(u, 0x50) == 1


def test_rtc_prer_rates():
    """U391: PRER-derived calendar/SSR rates and RTCCLK injection."""
    S = 10**9
    # default reset PRER 0x007F00FF: 32768 / (128*256) = 1 Hz
    now = [0]
    t = bind(mp.Rtc('', clock=lambda: now[0]))
    assert rd(t, 0x10) == 0x7F00FF
    # PRER requires WPR unlock and initialization mode
    wr(t, 0x10, 0x0000_00FF)
    assert rd(t, 0x10) == 0x7F00FF
    unlock(t)
    wr(t, 0x10, 0x0000_00FF)
    assert rd(t, 0x10) == 0x7F00FF
    # PREDIV_A=0, PREDIV_S=0xFF -> 32768 / 256 = 128 Hz
    wr(t, 0xC, 1 << 7)
    wr(t, 0x10, 0xFFFF_FFFF)             # reserved bits ignored
    assert rd(t, 0x10) == 0x7F7FFF
    wr(t, 0x10, 0x0000_00FF)
    assert rd(t, 0x10) == 0x0000_00FF
    wr(t, 0x0, 0x12_0000)                # 12:00:00
    wr(t, 0x4, 0x26_B225)                # 2026-12-25 Fri
    wr(t, 0xC, 0)
    assert rd(t, 0x8) == 0xFF            # SSR at phase 0
    period = 256 * S // 32768            # 7,812,500 ns exactly
    now[0] = period - 1
    assert rd(t, 0x0) == 0x12_0000
    now[0] = period
    assert rd(t, 0x0) == 0x12_0001
    # SSR counts down on ck_apre = RTCCLK/(PREDIV_A+1) = 32768 Hz
    now[0] += 100_000
    assert rd(t, 0x8) == 252             # 255 - (3 RTCCLK ticks // 1)
    now[0] = 3 * period
    assert rd(t, 0x0) == 0x12_0003
    # PREDIV_A=0x7F, PREDIV_S=0x7F -> 32768 / 16384 = 2 Hz
    now2 = [1000]
    u = bind(mp.Rtc('', clock=lambda: now2[0]))
    unlock(u)
    wr(u, 0xC, 1 << 7)
    wr(u, 0x10, 0x7F00_7F)
    wr(u, 0x0, 0x12_0000)
    wr(u, 0x4, 0x26_B225)
    wr(u, 0xC, 0)
    assert rd(u, 0x8) == 0x7F            # SSR at phase 0
    now2[0] += 250_000_000               # phase 8192 of 16384
    assert rd(u, 0x8) == 63              # 127 - (8192 // 128)
    assert rd(u, 0x0) == 0x12_0000
    now2[0] += 250_000_000 - 1
    assert rd(u, 0x0) == 0x12_0000
    now2[0] += 1
    assert rd(u, 0x0) == 0x12_0001
    # PREDIV_A=0, PREDIV_S=0: division factors are field + 1 = 1,
    # not a zero divisor: ck_spre = RTCCLK = 32768 Hz
    now3 = [0]
    z = bind(mp.Rtc('', clock=lambda: now3[0]))
    unlock(z)
    wr(z, 0xC, 1 << 7)
    wr(z, 0x10, 0)
    wr(z, 0x0, 0x12_0000)
    wr(z, 0x4, 0x26_B225)
    wr(z, 0xC, 0)
    assert rd(z, 0x8) == 0
    now3[0] = 30517                     # floor(30517*32768/1e9) = 0
    assert rd(z, 0x0) == 0x12_0000
    now3[0] = 30518                     # one RTCCLK tick
    assert rd(z, 0x0) == 0x12_0001
    # an injected RTCCLK (LSI 32000 Hz): default PRER period 1.024 s
    now4 = [0]
    l = bind(mp.Rtc('', clock=lambda: now4[0], rtcclk_hz=32000))
    unlock(l)
    wr(l, 0xC, 1 << 7)
    wr(l, 0x0, 0x12_0000)
    wr(l, 0x4, 0x26_B225)
    wr(l, 0xC, 0)
    now4[0] = 32768 * S // 32000 - 1
    assert rd(l, 0x0) == 0x12_0000
    now4[0] += 1
    assert rd(l, 0x0) == 0x12_0001
    for bad in (0, -1, True, 32768.0, '32768'):
        try:
            mp.Rtc('', rtcclk_hz=bad)
        except ValueError:
            continue
        raise AssertionError(f'rtcclk_hz {bad!r} accepted')


def test_rtc_write_rules():
    """U391: RTC_CR/PRER/ICSR write rules and reset values (RM0436)."""
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock            # pylint: disable=protected-access
    assert rd(t, 0xC) == 0x7 and rd(t, 0x8) == 0
    vclock[0] = 61036                    # two RTCCLK cycles
    assert rd(t, 0xC) & 0x20             # RSF
    assert rd(t, 0x8) == 0xFF            # SSR shadow valid
    # WPR locked: no INIT, PRER or TR write
    wr(t, 0xC, 1 << 7)
    assert not rd(t, 0xC) & 0xC0
    wr(t, 0x10, 0x0000_00FF)
    assert rd(t, 0x10) == 0x7F00FF
    unlock(t)
    # TR/DR/PRER only in initialization mode
    wr(t, 0x10, 0x0000_00FF)
    assert rd(t, 0x10) == 0x7F00FF
    wr(t, 0x0, 0x12_0000)
    assert rd(t, 0x0) == 0
    wr(t, 0xC, 1 << 7)
    assert rd(t, 0xC) & 0xE0 == 0xC0     # INIT, INITF; RSF clear
    assert rd(t, 0xC) & 0x07 == 0        # WF bits clear in init
    wr(t, 0x10, 0xFFFF_FFFF)             # reserved bits ignored
    assert rd(t, 0x10) == 0x7F7FFF
    wr(t, 0x10, 0x0000_00FF)
    assert rd(t, 0x10) == 0x0000_00FF
    # FMT/REFCKON writable in initialization mode only
    wr(t, 0x18, (1 << 6) | (1 << 4))
    assert rd(t, 0x18) == ((1 << 6) | (1 << 4))
    wr(t, 0x0, 0x05_0000)                # 05:00:00
    wr(t, 0x4, 0x26_B225)                # 2026-12-25 Fri
    # INIT re-entry is idempotent: the calendar values stay
    wr(t, 0xC, 1 << 7)
    wr(t, 0xC, 0)
    assert rd(t, 0x0) == 0x05_0000
    assert rd(t, 0xC) & 0x07 == 0x07     # WF bits back outside init
    wr(t, 0x18, 0)                       # outside init: locked
    assert rd(t, 0x18) == ((1 << 6) | (1 << 4))
    # ADD1H/SUB1H: one-hour shifts outside init, write-only (read 0)
    wr(t, 0x18, 1 << 16)
    assert rd(t, 0x0) == 0x06_0000
    assert rd(t, 0x18) == ((1 << 6) | (1 << 4))
    wr(t, 0x18, 1 << 17)
    assert rd(t, 0x0) == 0x05_0000
    # clear FMT/REFCKON in init mode
    wr(t, 0xC, 1 << 7)
    wr(t, 0x18, 0)
    wr(t, 0xC, 0)
    assert rd(t, 0x18) == 0
    # WUCKSEL writable only while WUTE=0; WUTR only when WUTWF=1
    wr(t, 0x14, 0)
    wr(t, 0x18, 4 | 1 << 10)             # ck_spre, WUTE
    assert not rd(t, 0xC) & 4            # WUTWF clears
    wr(t, 0x14, 0x1234)                  # WUTE=1: ignored
    assert rd(t, 0x14) == 0
    wr(t, 0x18, 3 | 1 << 10)             # WUCKSEL locked
    assert rd(t, 0x18) & 7 == 4
    wr(t, 0x18, 0)                       # WUTE clears, WUCKSEL stays
    assert not rd(t, 0x18) & (1 << 10)
    assert rd(t, 0x18) & 7 == 4
    wr(t, 0x14, 0x1234)                  # allowed now (WUTE=0)
    assert rd(t, 0x14) == 0x1234
    wr(t, 0x18, 3)                       # WUCKSEL changes now
    assert rd(t, 0x18) & 7 == 3
    # alarm registers: writable while disabled or in init mode
    wr(t, 0x40, 0x8000_0000)
    wr(t, 0x18, 1 << 8)                  # ALRAE
    wr(t, 0x40, 0x8000_0005)             # enabled: ignored
    assert rd(t, 0x40) == 0x8000_0000
    wr(t, 0xC, 1 << 7)
    assert rd(t, 0xC) & 0x07 == 0        # all WF bits clear in init
    wr(t, 0x40, 0x8000_0005)             # init: allowed
    assert rd(t, 0x40) == 0x8000_0005
    wr(t, 0xC, 0)
    # a system reset clears INIT/INITF/RSF but not WPR (RM0436 50.3.9)
    wr(t, 0xC, 1 << 7)
    t.reset(None)
    assert not rd(t, 0xC) & 0xE0
    wr(t, 0xC, 1 << 7)                   # still unlocked after reset
    assert rd(t, 0xC) & 0x80
    wr(t, 0x0, 0x01_0000)                # TR writable in init
    assert rd(t, 0x0) == 0x01_0000
    wr(t, 0xC, 0)
    wr(t, 0x24, 0xFF)                    # a wrong key locks again
    wr(t, 0xC, 1 << 7)
    assert not rd(t, 0xC) & 0x80


def test_rtc_clock_input():
    """U393: rtcclk_hz=None follows the rtc_ck clock input: no clock
    (the RCC's reset) stops everything, LSE/LSI/HSE rates and a gate
    change the calendar rate from the current phase, and the alarm and
    wakeup timer are re-armed at the new rate's instant."""
    S = 10**9
    for bad in (0, -1, True, 1.5):
        try:
            mp.Rtc('', rtcclk_hz=bad)
        except ValueError:
            continue
        raise AssertionError(f'rtcclk_hz={bad!r} accepted')
    t = bind(mp.Rtc('', rtcclk_hz=None))
    assert mp.Rtc.CLOCK_INPUTS == ('rtc_ck',)
    h = t.handle
    vclock = h._vclock                   # pylint: disable=protected-access
    cin = h._clock_in                    # pylint: disable=protected-access

    def feed(hz):
        # as the extension: record the value, then the callback
        cin[0] = hz
        t.clock_changed('rtc_ck', hz)

    assert t.rtcclk_hz == 0
    # no RTCCLK: registers accessible, INITF stays 0, TR not writable
    unlock(t)
    wr(t, 0xC, 1 << 7)
    assert rd(t, 0xC) & 0xC0 == 0x80
    wr(t, 0x0, 0x12_3456)
    assert rd(t, 0x0) == 0
    wr(t, 0xC, 0)
    wr(t, 0x40, 0x8080_8010)             # alarm A: ss = 10
    wr(t, 0x18, 1 << 8 | 1 << 12)        # ALRAE, ALRAIE
    vclock[0] = 5 * S
    assert rd(t, 0x0) == 0 and deadline(t) is None
    assert not rd(t, 0xC) & 0x20         # no shadow copy either
    # LSE 32768 Hz from 5 s: the calendar counts from there
    feed(32768)
    assert t.rtcclk_hz == 32768 and deadline(t) == 15 * S
    vclock[0] = 7 * S
    assert rd(t, 0x0) == 0x02 and rd(t, 0xC) & 0x20
    # LSI 32 kHz at 7 s: 8 * 32768 cycles left to 00:00:10
    feed(32000)
    assert deadline(t) == 7 * S + 8_192_000_000
    # gated at 9 s (RTCCKEN=0): nothing advances, nothing is armed
    vclock[0] = 9 * S
    feed(0)
    assert deadline(t) is None
    vclock[0] = 20 * S
    assert rd(t, 0x0) == 0x03            # 2 * 32768 + 2 * 32000 cycles
    ssr = rd(t, 0x8)
    vclock[0] = 21 * S
    assert rd(t, 0x0) == 0x03 and rd(t, 0x8) == ssr
    # HSE / 64 = 375 kHz at 21 s: 198144 cycles left to the alarm
    feed(375_000)
    at = 21 * S + 528_384_000
    assert deadline(t) == at
    vclock[0] = at - 1
    assert rd(t, 0x50) == 0
    vclock[0] = at
    t.timer_expired()
    assert rd(t, 0x50) & 1 and irqs(t)[0] is True
    assert rd(t, 0x0) == 0x10
    # wakeup RTCCLK/16, WUT 9 (160 cycles), re-derived mid-period
    wr(t, 0x5C, 1)                       # clear ALRAF
    wr(t, 0x18, 0)
    v = vclock[0] = 30 * S
    wr(t, 0x14, 9)
    wr(t, 0x18, 1 << 10 | 1 << 14)       # WUCKSEL 0, WUTE, WUTIE
    assert deadline(t) == v + 426_667    # ceil(160e9 / 375000)
    vclock[0] = v + 200_000              # 75 cycles done
    feed(32768)                          # 85 cycles left
    assert deadline(t) == v + 200_000 + 2_593_995
    vclock[0] = v + 200_000 + 2_593_995
    t.timer_expired()
    assert rd(t, 0x50) == 4
    # INIT with a clock: INITF follows, TR writable
    wr(t, 0xC, 1 << 7)
    assert rd(t, 0xC) & 0xC0 == 0xC0
    wr(t, 0x0, 0x12_3456)
    assert rd(t, 0x0) == 0x12_3456
    wr(t, 0xC, 0)
    # a reset takes the input's current value (the extension refreshed
    # it without a callback); another clock name is ignored
    cin[0] = 0
    t.reset(None)
    assert t.rtcclk_hz == 0
    t.clock_changed('other', 1000)
    assert t.rtcclk_hz == 0
    # a fixed rtcclk_hz ignores the input
    f = bind(mp.Rtc(''))
    f.clock_changed('rtc_ck', 0)
    assert f.rtcclk_hz == 32768


def test_rtc_shadow_bypshad():
    """U391: two-RTCCLK RSF/SSR shadow, BYPSHAD and software clear."""
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock            # pylint: disable=protected-access
    vclock[0] = 61035                    # ceil(2e9 / 32768) - 1
    assert not rd(t, 0xC) & 0x20
    assert rd(t, 0x8) == 0               # SSR shadow still reset
    vclock[0] = 61036
    assert rd(t, 0xC) & 0x20             # RSF set after two cycles
    assert rd(t, 0x8) == 0xFF            # SSR shadow copied
    # software write 0 clears RSF and restarts the two-cycle wait
    wr(t, 0xC, 0)
    assert not rd(t, 0xC) & 0x20
    vclock[0] += 61035
    assert not rd(t, 0xC) & 0x20
    vclock[0] += 1
    assert rd(t, 0xC) & 0x20
    # BYPSHAD clears RSF; leaving it restarts synchronisation
    unlock(t)
    wr(t, 0x18, 1 << 5)
    assert not rd(t, 0xC) & 0x20
    assert rd(t, 0x8) == 0xFF            # direct counter
    vclock[0] += 61036
    assert not rd(t, 0xC) & 0x20         # RSF stays 0 in bypass
    wr(t, 0x18, 0)
    assert not rd(t, 0xC) & 0x20
    assert rd(t, 0x8) == 0               # shadow invalid until copy
    vclock[0] += 61035
    assert not rd(t, 0xC) & 0x20
    vclock[0] += 1
    assert rd(t, 0xC) & 0x20
    assert rd(t, 0x8) != 0


def test_rtc_ssr_shadow():
    """U391: SSR shadow flag, year-2000 calendar and system reset."""
    now = [0]
    t = bind(mp.Rtc('', clock=lambda: now[0]))
    unlock(t)
    wr(t, 0xC, 1 << 7)
    wr(t, 0x0, 0)                        # 00:00:00
    wr(t, 0x4, 0xC101)                   # 2000-01-01 Sat (year BCD 00)
    wr(t, 0xC, 0)
    assert not rd(t, 0xC) & (1 << 4)     # INITS clear (year field 0)
    now[0] = 250_000_000
    assert rd(t, 0x8) == 191             # 255 - (8192 // 128)
    # system reset clears the SSR shadow when BYPSHAD=0 (RM0436 50.6.3)
    t.reset(None)
    assert rd(t, 0x8) == 0
    now[0] += 61036
    assert rd(t, 0x8) != 0               # shadow copied again
    # BYPSHAD=1: SSR reads the direct counter and a reset keeps it
    wr(t, 0x18, 1 << 5)
    direct = rd(t, 0x8)
    assert direct != 0
    t.reset(None)
    assert rd(t, 0x8) == direct


def test_rtc_advance_clock():
    """U391: advance() leaves the clock-derived tick count unchanged."""
    S = 10**9
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock            # pylint: disable=protected-access
    set_calendar(t, 0x00_0000, 0x26_B225)
    wr(t, 0x40, 1 << 31 | 0x20)          # alarm A 00:00:20
    wr(t, 0x18, 1 << 8 | 1 << 12)
    assert deadline(t) == 20 * S
    t.advance(10)
    assert rd(t, 0x0) == 0x00_0010
    assert deadline(t) == 10 * S
    vclock[0] = 5 * S
    assert rd(t, 0x0) == 0x00_0015
    assert deadline(t) == 10 * S


def test_rtc_wakeup_prer():
    """U391: WUCKSEL choices with a non-default PRER ck_spre rate."""
    S = 10**9
    now = [1_000_000_000]
    t = bind(mp.Rtc('', clock=lambda: now[0]))
    unlock(t)
    wr(t, 0xC, 1 << 7)
    wr(t, 0x10, 0x0000_00FF)             # PREDIV_A=0, S=0xFF: 128 Hz
    wr(t, 0xC, 0)
    p = 7_812_500                        # 256 ck_apre @ 32768 Hz
    wr(t, 0x14, 0)
    wr(t, 0x18, 4 | 1 << 10)             # 10x: one ck_spre period
    assert t.next_event_ns() == now[0] + p
    wr(t, 0x18, 0)
    wr(t, 0x14, 0)
    wr(t, 0x18, 6 | 1 << 10)             # 11x: 2^16 added to WUT
    assert t.next_event_ns() == now[0] + 65537 * p
    wr(t, 0x18, 0)
    wr(t, 0x14, 0)
    wr(t, 0x18, 5 | 1 << 10)             # 101: ck_spre, no 2^16
    assert t.next_event_ns() == now[0] + p
    # 0xx: (WUT+1) cycles of RTCCLK/16, /8, /4, /2
    for sel in range(4):
        wr(t, 0x18, 0)
        wr(t, 0x14, 1)
        wr(t, 0x18, sel | 1 << 10)
        cycles = 2 * (16 >> sel)
        want = now[0] + (cycles * S + 32767) // 32768
        assert t.next_event_ns() == want, (sel, want, t.next_event_ns())
    # RM0436 forbids WUT=0 with WUCKSEL=011; count one 2-cycle period
    wr(t, 0x18, 0)
    wr(t, 0x14, 0)
    wr(t, 0x18, 3 | 1 << 10)
    assert t.next_event_ns() == now[0] + (2 * S + 32767) // 32768
    # ck_spre wakeup period at 128 Hz sets WUTF at the derived time
    wr(t, 0x18, 0)
    wr(t, 0x14, 0)
    wr(t, 0x18, 4 | 1 << 10)
    anchor = now[0]
    now[0] = anchor + p - 1
    assert not rd(t, 0x50) & 4
    now[0] = anchor + p
    assert rd(t, 0x50) & 4


def test_rtc_prer_timer():
    """U391: the virtual timer follows a non-default PRER rate."""
    S = 10**9
    t = bind(mp.Rtc(''))
    vclock = t.handle._vclock            # pylint: disable=protected-access
    timer = t.handle._timer              # pylint: disable=protected-access
    unlock(t)
    wr(t, 0xC, 1 << 7)
    wr(t, 0x10, 0x7F00_7F)               # 2 Hz ck_spre: 0.5 s period
    wr(t, 0x0, 0x23_5958)
    wr(t, 0x4, 0x26_B225)
    wr(t, 0xC, 0)
    # alarm A 00:00:00 from 23:59:58: 2 ck_spre ticks = 1 s
    wr(t, 0x40, 1 << 31)
    wr(t, 0x18, 1 << 8 | 1 << 12)
    assert deadline(t) == S
    timer[0] = False
    vclock[0], timer[1] = S, None
    t.timer_expired()
    assert t._sr & 1 and irqs(t) == [True, False, False, False]
    wr(t, 0x5C, 1)
    # wakeup on ck_spre, WUT=0: 0.5 s period from the enable
    wr(t, 0x18, 0)
    wr(t, 0x14, 0)
    wr(t, 0x18, 4 | 1 << 10 | 1 << 14)
    assert deadline(t) == S + S // 2
    timer[0] = False
    vclock[0], timer[1] = S + S // 2, None
    t.timer_expired()
    assert rd(t, 0x50) & 4 and irqs(t)[0]
    wr(t, 0x5C, 4)
    assert deadline(t) == 2 * S
    # INIT pauses the ck_spre wakeup; leaving it restarts at 0.5 s
    wr(t, 0xC, 1 << 7)
    assert deadline(t) is None
    vclock[0] += 10 * S
    assert not rd(t, 0x50) & 4
    wr(t, 0xC, 0)
    assert deadline(t) == vclock[0] + S // 2


def test_tamp():
    """TAMP: backup registers kept over reset, SMCR, zones, tamper pin."""
    p = bind(mp.Tamp(''))
    assert rd(p, 0x0) == 0xFFFF_0000 and rd(p, 0x20) == 0x8000_0000
    # backup-domain reset: everything open to both worlds but SMCR
    wr(p, 0x110, 0xCA7F_ACE1)                            # BKP4 magic
    wr(p, 0x114, 0x2FFC_2500)                            # BKP5 entry
    wr(p, 0x2C, 0x1)
    assert rd(p, 0x2C) == 1
    p.reset(None)
    assert rd(p, 0x110) == 0xCA7F_ACE1 and rd(p, 0x114) == 0x2FFC_2500
    # SMCR: secure only; zone 1 = BKP0-4, zone 2 = BKP5-7, TAMPDPROT=0
    wr(p, 0x20, 0x0008_0005)
    assert rd(p, 0x20) == 0x8000_0000
    wr(p, 0x20, 0x0008_0005, SEC)
    assert rd(p, 0x20) == 0x0008_0005
    assert rd(p, 0x110) == 0 and rd(p, 0x110, SEC) == 0xCA7F_ACE1
    wr(p, 0x110, 1)
    wr(p, 0x114, 2)
    wr(p, 0x120, 3)
    assert rd(p, 0x110, SEC) == 0xCA7F_ACE1
    assert rd(p, 0x114) == 0x2FFC_2500 and rd(p, 0x120) == 3
    # TAMPDPROT=0: the configuration is secure-write, the IRQ secure
    wr(p, 0x0, 0x1)
    assert rd(p, 0x0) == 0xFFFF_0000
    wr(p, 0x0, 0xFFFF_0001, SEC)
    # tamper pin 0, rising edge: flag, secure IRQ, backup erase
    p.gpio_input(0, True)
    assert rd(p, 0x30) == 1 and rd(p, 0x38) == 1 and rd(p, 0x34) == 0
    assert irqs(p) == [False, True]
    assert rd(p, 0x110, SEC) == 0 and rd(p, 0x120) == 0
    # the pending level survives a reset (driven by reset, U388)
    p.reset(None)
    assert irqs(p) == [False, True]
    assert rd(p, 0x30) == 1 and irqs(p) == [False, True]
    wr(p, 0x3C, 1)                                       # NS: ignored
    assert rd(p, 0x30) == 1
    wr(p, 0x3C, 1, SEC)
    assert rd(p, 0x30) == 0 and irqs(p) == [False, False]
    # TAMPDPROT=1 again: the interrupt is the non-secure one; NOER keeps
    # the backup registers; a falling edge does not trigger
    wr(p, 0x20, 0x8008_0005, SEC)
    wr(p, 0x4, 0x1)                                      # TAMP1NOER
    wr(p, 0x120, 7)
    p.gpio_input(0, False)
    assert rd(p, 0x30) == 0
    p.gpio_input(0, True)
    assert rd(p, 0x34) == 1 and irqs(p) == [True, False]
    assert rd(p, 0x120) == 7
    p.gpio_input(1, True)                                # not enabled
    assert rd(p, 0x30) == 1
    p.backup_reset()
    assert rd(p, 0x120) == 0 and rd(p, 0x20) == 0x8000_0000
    assert irqs(p) == [False, False]


# --- TIM (U472) -------------------------------------------------------------

#: the DK2 TF-A's timg2_ck (test_stm32mp157c_dk2)
TIM15_HZ = 208_877_929


def tim(clock, tisel='7:0:400,8:1:80'):
    """A TIM15 over the default register layout, clocked like the DK2."""
    t = mp.Tim(regs='', tisel=tisel, clock=clock)
    t.clock_changed('ker_ck', TIM15_HZ)
    t.clock_changed('ti_src0', 64_000_000)
    t.clock_changed('ti_src1', 4_000_000)
    return t


def optee_start(t, sel):
    """OP-TEE's stm32_tim_counter_start (pinned 4.8 ELF): CC1 input
    capture of TI1, reset slave mode on TI1FP1, TISEL, CEN."""
    for off, value in ((0x0, 0), (0x4, 0), (0x10, 0), (0xC, 2), (0x18, 1),
                       (0x20, 1), (0x24, 0), (0x8, 0x54), (0x68, sel),
                       (0x0, 1)):
        wr(t, off, value)


def optee_get_value(t, now, step=1000, limit=10_000):
    """OP-TEE's stm32_tim_counter_get_value: wait for two equal
    consecutive captures; (value, polls)."""
    old, polls = rd(t, 0x34), 0
    while True:
        wr(t, 0x10, rd(t, 0x10) & ~2)
        while not rd(t, 0x10) & 2:
            now[0] += step
            polls += 1
            assert polls < limit, 'no capture'
        value = rd(t, 0x34)
        if value == old:
            return value, polls
        old = value


def test_tim_calibration():
    """U472: OP-TEE's HSI/CSI measurement through TIM15 reads the
    oscillators (HSI/1024 at TISEL 7, CSI/128 at TISEL 8)."""
    now = [0]
    t = tim(lambda: now[0])
    for sel, shift, osc in ((7, 10, 64_000_000), (8, 7, 4_000_000)):
        optee_start(t, sel)
        value, polls = optee_get_value(t, now)
        # floor(ker_ck x DIV / osc) clocks per TI1 period
        assert value == TIM15_HZ * (1 << shift) // osc, (sel, value)
        # clk_stm32_get_frequency: (rate / value) << shift, within 0.1 %
        assert abs(((TIM15_HZ // value) << shift) - osc) < osc // 1000
        # one TI1 period (16 us / 32 us) per capture, 1 us polls
        assert polls == 2 * ((1 << shift) * 10 ** 9 // osc) // 1000
    # the CCR1 read cleared CC1IF; the next edge sets it, no overcapture
    assert value == 6684 and rd(t, 0x10) & 0x202 == 0
    now[0] += 32_000
    assert rd(t, 0x10) & 0x202 == 2
    rd(t, 0x34)
    assert rd(t, 0x10) & 2 == 0


def test_tim_capture_rules():
    """U472: flags, overcapture, prescaler, free-running counter,
    configuration changes, reset."""
    now = [0]
    t = tim(lambda: now[0])
    # stopped: no capture, the counter holds
    wr(t, 0x68, 7)
    wr(t, 0x18, 1)
    wr(t, 0x20, 1)
    now[0] = 100_000
    assert rd(t, 0x10) == 0 and rd(t, 0x24) == 0
    # running, free (no slave mode), PSC 1: CNT counts ker_ck / 2
    wr(t, 0x28, 1)
    wr(t, 0x0, 1)
    now[0] += 10_000
    assert rd(t, 0x24) == 10_000 * TIM15_HZ // 2 // 10 ** 9
    assert rd(t, 0x10) == 0                     # no edge yet (16 us)
    now[0] += 6_000
    assert rd(t, 0x10) == 2                     # the first capture
    assert rd(t, 0x34) == 16_000 * TIM15_HZ // 2 // 10 ** 9
    # the CCR1 read cleared CC1IF; two edges before the next look: the
    # second one overcaptures
    assert rd(t, 0x10) == 0
    now[0] += 32_000
    assert rd(t, 0x10) == 0x202
    wr(t, 0x10, ~0x200 & 0xFFFF)                # rc_w0: CC1OF only
    assert rd(t, 0x10) == 2
    wr(t, 0x10, 0)
    # IC1PSC /4: a capture every 4 edges (64 us)
    wr(t, 0x18, 1 | 2 << 2)
    now[0] += 63_000
    assert rd(t, 0x10) == 0
    now[0] += 1_000
    assert rd(t, 0x10) == 2
    # ARR wraps the counter (208 clocks in 1 us, ARR 99)
    wr(t, 0x2C, 99)
    wr(t, 0x28, 0)
    wr(t, 0x24, 0)
    now[0] += 1_000
    assert rd(t, 0x24) == 1_000 * TIM15_HZ // 10 ** 9 % 100 == 8
    # CCR1 is read-only in input mode, writable in output mode
    before = rd(t, 0x34)
    wr(t, 0x34, 0x1234)
    assert rd(t, 0x34) == before
    wr(t, 0x18, 0)
    wr(t, 0x34, 0x1234)
    assert rd(t, 0x34) == 0x1234
    # EGR.CC1G captures now (CC1E), EGR.UG restarts the counter, UIF
    wr(t, 0x18, 1)
    wr(t, 0x10, 0)
    wr(t, 0x14, 2)
    assert rd(t, 0x10) & 2 == 2
    wr(t, 0x14, 1)
    assert rd(t, 0x24) == 0 and rd(t, 0x10) & 1 == 1
    # an unselected TI1 (TISEL 0, the GPIO) or a stopped source: no edge
    wr(t, 0x10, 0)
    wr(t, 0x68, 0)
    now[0] += 1_000_000
    assert rd(t, 0x10) == 0
    wr(t, 0x68, 8)
    t.clock_changed('ti_src1', 0)
    now[0] += 1_000_000
    assert rd(t, 0x10) == 0
    t.clock_changed('ti_src1', 4_000_000)
    now[0] += 32_000
    assert rd(t, 0x10) == 2
    # the kernel clock stopped: the counter holds
    t.clock_changed('ker_ck', 0)
    held = rd(t, 0x24)
    now[0] += 1_000_000
    assert rd(t, 0x24) == held
    # reset: the SVD/RM reset values
    t.reset(None)
    assert [rd(t, o) for o in (0x0, 0x10, 0x18, 0x24, 0x2C, 0x34, 0x68)] \
        == [0, 0, 0, 0, 0xFFFF, 0, 0]
    for bad in ('0:0:400', '7:4:400', '7:0:0', '7:0:400,7:1:80', '10:0:1',
                '7:0'):
        try:
            mp.Tim(regs='', tisel=bad)
        except ValueError:
            continue
        raise AssertionError(f'tisel={bad!r} accepted')


def test_tim_exact():
    """
    U472 review: a capture is one floor of the exact rational count (a
    3 MHz timer measuring a 3 MHz clock reads 1, not 0 from a period
    floored to 333 ns first); the DIER fallback mask is RM0436's 0x67E7.
    """
    now = [0]
    t = mp.Tim(regs='', tisel='1:0:1', clock=lambda: now[0])
    t.clock_changed('ker_ck', 3_000_000)
    t.clock_changed('ti_src0', 3_000_000)
    optee_start(t, 1)
    value, _polls = optee_get_value(t, now, step=100)
    assert value == 1, value
    # the counter since the last edge, exact too: 222 ns after edge 9
    # (3000 ns) is 0.67 of a clock, so 0
    now[0] = 3_222
    rd(t, 0x10)
    assert rd(t, 0x24) == 0
    wr(t, 0x0C, 0xFFFF)
    assert rd(t, 0x0C) == 0x67E7


def test_tim_svd():
    """U472: the ST SVD's TIM15 (16-bit registers) is the DK2's Python
    TIM15, clocked by the RCC's tim15_k/hsi_ck/csi_ck outputs."""
    s = svd()
    devs, _links = check_nodes(s)
    d = devs['tim15']
    # behind its DECPROT gate (the gate maps 0x44006000), no IRQ
    assert (d.mmio[0].container, d.mmio[0].base) == ('tim15-bus', 0)
    assert devs['tim15-gate'].mmio[0].base == 0x4400_6000
    assert not d.irq_out
    assert {k: (v.device, v.output) for k, v in d.clock_in.items()} == {
        'ker_ck': ('rcc', 'tim15_k'), 'ti_src0': ('rcc', 'hsi_ck'),
        'ti_src1': ('rcc', 'csi_ck')}
    assert d.python.init['tisel'] == soc.TIM15_TISEL == '7:0:400,8:1:80'
    now = [0]
    t = mp.Tim(**d.python.init, clock=lambda: now[0])
    for name, hz in (('ker_ck', TIM15_HZ), ('ti_src0', 64_000_000)):
        t.clock_changed(name, hz)
    # TIM15_AF1 reset 1 (SVD), ARR 0xFFFF; a 16-bit register's upper
    # half reads 0 and is not writable
    assert rd(t, 0x60) == 1 and rd(t, 0x2C) == 0xFFFF
    wr(t, 0x28, 0xFFFF_FFFF)
    assert rd(t, 0x28) == 0xFFFF
    wr(t, 0x28, 0)                  # OP-TEE leaves PSC at its reset 0
    optee_start(t, 7)
    assert optee_get_value(t, now)[0] == 3342


test_tim_svd.svd = True


# --- LPTIM (U481) -----------------------------------------------------------

LSE = 32_768


def lptim(hz=LSE):
    """A bound LPTIM over the default register layout, its kernel clock
    at hz (the DK2's LSE); the handle's virtual clock is settable."""
    t = bind(mp.Lptim(''))
    # pylint: disable=protected-access
    t.handle._clock_in[0] = hz
    t.clock_changed('ker_ck', hz)
    return t, t.handle._vclock


def lp_set_event(t, evt, periodic=False):
    """Linux's stm32_clkevent_lp_set_timer on an MP15 LPTIM (VERR 0x14,
    not the MP25 path): disable, IER ARRMIE, enable, ARR, start."""
    wr(t, 0x10, 0)
    wr(t, 0x08, 2)
    wr(t, 0x10, 1)
    wr(t, 0x18, evt)
    wr(t, 0x10, 5 if periodic else 3)


def lp_ticks(n, hz=LSE, psc=0):
    """The virtual ns of n counter clocks (exact ceiling)."""
    return -(-n * 10**9 * (1 << psc) // hz)


def test_lptim_clockevent():
    """
    U481: the DK2 Linux broadcast clockevent (LPTIM4, stm32-lp): a
    one-shot event raises ARRM and the IRQ at ARR counter clocks with no
    guest access (the timer is armed for it), ICR clears it, the next
    event re-arms; a periodic event repeats every ARR + 1 clocks.  The
    pre-U481 SVD stub never set ARRM: a CPU waiting for its broadcast
    tick waited forever (the CPU1 rcu_preempt stall).
    """
    t, vclock = lptim()
    # probe: stm32_clkevent_lp_set_prescaler, 32768 Hz < 32000 * HZ
    wr(t, 0x0C, 0)
    v0 = vclock[0] = 1_000_000
    lp_set_event(t, 328)                             # ~10 ms
    assert rd(t, 0x00) == 0x10                       # ARROK only
    assert deadline(t) == v0 + lp_ticks(328)
    assert irqs(t) == [False]
    # just before: nothing; the expiry (the extension sets vtime)
    vclock[0] = deadline(t) - 1
    t.timer_expired()
    assert rd(t, 0x00) & 2 == 0 and irqs(t) == [False]
    assert rd(t, 0x1C) == 327
    vclock[0] += 1
    t.handle._timer[1] = None      # pylint: disable=protected-access
    t.timer_expired()
    assert rd(t, 0x00) & 2 == 2 and irqs(t) == [True]
    # the one-shot count stopped: no further event, CNT 0
    assert deadline(t) is None and rd(t, 0x1C) == 0
    # the handler: ICR ARRMCF drops the line, then the next event
    wr(t, 0x04, 2)
    assert irqs(t) == [False] and rd(t, 0x00) & 2 == 0
    v1 = vclock[0] = vclock[0] + 5_000
    lp_set_event(t, 1)
    assert deadline(t) == v1 + lp_ticks(1)
    # periodic: ARR 9 gives an event every 10 clocks; CMP 0 matches too
    v2 = vclock[0] = v1 + 1_000_000
    wr(t, 0x04, 0x7F)
    lp_set_event(t, 9, periodic=True)
    assert deadline(t) == v2 + lp_ticks(9)
    vclock[0] = v2 + lp_ticks(9)
    t.timer_expired()
    assert irqs(t) == [True] and rd(t, 0x1C) == 9
    wr(t, 0x04, 2)
    # CMPM was set at 0 (position 10) not yet; the next is CMPM at 10
    assert deadline(t) == v2 + lp_ticks(10)
    vclock[0] = v2 + lp_ticks(25)
    assert rd(t, 0x00) & 3 == 3 and rd(t, 0x1C) == 5
    # shutdown: CR 0, IER 0, ICR ARRMCF: stopped, line low, no timer
    wr(t, 0x10, 0)
    wr(t, 0x08, 0)
    wr(t, 0x04, 0x7F)
    assert irqs(t) == [False] and deadline(t) is None
    assert rd(t, 0x1C) == 0


def test_lptim_rules():
    """U481: RM0436 write rules (IER/CFGR only disabled, CMP/ARR only
    enabled, start bits only once enabled and reading 0), the prescaler,
    a kernel clock change, no clock, CMPM, reset."""
    t, vclock = lptim()
    # CMP/ARR need ENABLE; IER/CFGR need it clear
    wr(t, 0x18, 50)
    assert rd(t, 0x18) == 1 and rd(t, 0x00) == 0     # SVD reset ARR 1
    wr(t, 0x10, 1)
    wr(t, 0x08, 3)
    wr(t, 0x0C, 7 << 9)
    assert rd(t, 0x08) == 0 and rd(t, 0x0C) == 0
    wr(t, 0x18, 50)
    wr(t, 0x14, 20)
    assert (rd(t, 0x18), rd(t, 0x14), rd(t, 0x00)) == (50, 20, 0x18)
    # a start together with the enable does nothing (enable first)
    wr(t, 0x10, 0)
    assert rd(t, 0x1C) == 0
    wr(t, 0x0C, 2 << 9)                              # PRESC /4
    wr(t, 0x08, 1)                                   # CMPMIE
    wr(t, 0x10, 3)
    assert deadline(t) is None and rd(t, 0x10) == 1
    # started: CR reads ENABLE only; CMPM at 20 clocks of LSE / 4
    v = vclock[0]
    wr(t, 0x10, 3)
    assert rd(t, 0x10) == 1
    assert deadline(t) == v + lp_ticks(20, psc=2)
    vclock[0] = v + lp_ticks(20, psc=2)
    t.timer_expired()
    assert rd(t, 0x00) & 3 == 1 and irqs(t) == [True]  # CMPM, its IE
    assert deadline(t) == v + lp_ticks(50, psc=2)    # ARRM next
    # the kernel clock halves at 30 clocks: the counter keeps 30 and
    # counts the last 20 at the new rate
    vclock[0] = v + lp_ticks(30, psc=2)
    t.clock_changed('ker_ck', LSE // 2)
    assert rd(t, 0x1C) == 30
    assert deadline(t) == vclock[0] + lp_ticks(20, LSE // 2, 2)
    # a stopped clock holds the counter and arms nothing
    t.clock_changed('ker_ck', 0)
    vclock[0] += 10**9
    assert rd(t, 0x1C) == 30 and deadline(t) is None
    t.clock_changed('ker_ck', LSE)
    # COUNTRST restarts the count at 0
    wr(t, 0x10, 1 | 8)
    assert rd(t, 0x1C) == 0 and rd(t, 0x10) == 1
    # CR keeps its bits 4:0 only (the SVD leaves 31:5 writable)
    wr(t, 0x10, 0xFFFF_FFE1)
    assert rd(t, 0x10) == 1
    wr(t, 0x10, 0x8000_0000)                         # ENABLE clear
    assert rd(t, 0x10) == 0
    wr(t, 0x10, 1)
    # ISR and CNT are read-only, ICR reads 0
    wr(t, 0x00, 0)
    wr(t, 0x1C, 5)
    assert rd(t, 0x00) & 1 == 1 and rd(t, 0x04) == 0
    # reset: SVD/RM reset values, stopped, line low
    t.reset(None)
    assert [rd(t, o) for o in (0x0, 0x8, 0xC, 0x10, 0x14, 0x18, 0x1C)] \
        == [0, 0, 0, 0, 0, 1, 0]
    assert irqs(t) == [False] and deadline(t) is None


def test_lptim_svd():
    """U481: the ST SVD's LPTIM1-5 are the DK2's Python LPTIMs with their
    SVD GIC SPIs and the RCC's lptim<n>_k kernel clocks; LPTIM4 (the DK2
    Linux broadcast timer, timer@50023000) is SPI 140."""
    s = svd()
    devs, links = check_nodes(s)
    for n, spi in ((1, 93), (2, 138), (3, 139), (4, 140), (5, 141)):
        d = devs[f'lptim{n}']
        assert d.python.class_ref == f'{mp.__name__}:Lptim'
        assert [(o.name, o.line) for o in d.irq_out] == [('lptim', 0)]
        assert (f'lptim{n}', spi) in links
        ref = d.clock_in['ker_ck']
        assert (ref.device, ref.output) == ('rcc', f'lptim{n}_k'), ref
        assert d.python.init.keys() == {'regs'}
    t = bind(mp.Lptim(**devs['lptim4'].python.init))
    # SVD reset values: ARR 1, VERR 0x14 (the stm32-lp MP15 path), SIDR
    assert rd(t, 0x18) == 1 and rd(t, 0x3F4) == 0x14
    assert rd(t, 0x3FC) == 0xA3C5_DD01
    # the SVD leaves the reserved bits of CR/IER/CFGR/ARR writable; the
    # model keeps the RM0436 bits only
    wr(t, 0x08, 0xFFFF_FFFF)
    wr(t, 0x0C, 0xFFFF_FFFF)
    wr(t, 0x10, 0xFFFF_FFE1)
    wr(t, 0x18, 0xFFFF_FFFF)
    assert (rd(t, 0x08), rd(t, 0x0C), rd(t, 0x10), rd(t, 0x18)) == \
        (0x7F, 0x01FE_EEDF, 1, 0xFFFF)


test_lptim_svd.svd = True


def test_layout_checked():
    """An SVD register at another offset than the model's is refused."""
    block = RegisterBlock('hsem-block', 'hsem', 'little', 32, registers=(
        Register('HSEM_CR', 0x150, 32, Access.WO, 0, 0xffff_ffff),))
    s = synth.svd()
    periph = s.peripheral('TAMP')
    try:
        mp.python_node('hsem', type(periph)(
            name='HSEM', base=0x4C00_0000, registers=block,
            interrupts=(), provenance=periph.provenance),
            block, (), 'gic', 224)
    except SchemaError as e:
        assert 'HSEM_CR' in str(e), e
    else:
        raise AssertionError('a contradicting layout accepted')


def check_nodes(s, *, strict_gates=True):
    """The DK2 IR's Python nodes and GIC links over SVD import ``s``."""
    plan = dk2.prepare_machine(s, strict_gates=strict_gates)
    assert not plan.diagnostics, plan.diagnostics
    m = plan.machine
    devs = {d.id: d for d in m.devices}
    present = {p.name for p in s.peripherals}
    for name, (cls, _lines) in mp.PERIPHERALS.items():
        if name not in present:
            continue
        d = devs[name.lower()]
        assert d.impl == 'python', d
        assert d.python.class_ref == f'{mp.__name__}:{cls}'
    # the U373 devices' GIC links only (U380 adds the TZC's)
    ours = {n.lower() for n in mp.PERIPHERALS}
    links = {(x.source.device, x.target.line) for x in m.irq_links
             if x.target.device == 'gic' and x.source.device in ours}
    return devs, links


def test_ir_synthetic():
    """The synthetic SVD's BSEC and TAMP become Python peripherals."""
    devs, links = check_nodes(synth.svd(), strict_gates=False)
    assert devs['bsec'].impl == devs['tamp'].impl == 'python'
    assert not links                    # no SVD interrupts there
    b = mp.Bsec(**devs['bsec'].python.init)
    assert b.peek(0x200 + 4 * 16) == 0x1000_0000


def test_ir_svd():
    """The ST SVD: nodes, SVD-derived init and the A7 GIC SPIs."""
    s = svd()
    devs, links = check_nodes(s)
    # RM0436 interrupt list, A7 GIC SPIs: HSEM_IT1 125 (the SVD's
    # HSEM_IT2 number), IPCC RX0/TX0/RX1/TX1, RNG1/2, RTC (non-secure and
    # secure), TAMP (non-secure and secure); U481: LPTIM1-5 (93,
    # 138-141)
    assert links == {('hsem', 125), ('ipcc', 100), ('ipcc', 101),
                     ('ipcc', 103), ('ipcc', 104), ('rng1', 133),
                     ('rng2', 134), ('rtc', 3), ('rtc', 41), ('rtc', 198),
                     ('rtc', 199), ('tamp', 2), ('tamp', 197),
                     ('lptim1', 93), ('lptim2', 138), ('lptim3', 139),
                     ('lptim4', 140), ('lptim5', 141)}, links
    assert [(o.name, o.line) for o in devs['hsem'].irq_out] == \
        [('hsem_it1', 0)]
    assert [o.line for o in devs['rtc'].irq_out] == [0, 1, 2, 3]
    assert not devs['bsec'].irq_out
    assert devs['hsem'].mmio[0].base == 0x4C00_0000
    assert set(devs['rng1'].python.init) == {'regs'}
    # SVD reset values: SWLOCK0 bit 0 (OTP0 shadow locked), HSEM_HWCFGR2
    b = bind(mp.Bsec(**devs['bsec'].python.init))
    wr(b, 0x200, 0x55, SEC)
    assert rd(b, 0x200) == 5 and rd(b, 0x7C) == 1
    assert rd(b, 0xFFC) == 0xA3C5_DD04
    h = bind(mp.Hsem(**devs['hsem'].python.init))
    assert rd(h, 0x3EC) == 0x21 and rd(h, 0x3F0) == 0x220
    c = bind(mp.Ipcc(**devs['ipcc'].python.init))
    assert rd(c, 0x3F0) == 6 and rd(c, 0x14) == 0xffff_ffff
    t = bind(mp.Rtc(**devs['rtc'].python.init))
    assert rd(t, 0x10) == 0x7F_00FF and rd(t, 0x20) == 0xE00F
    p = bind(mp.Tamp(**devs['tamp'].python.init))
    assert rd(p, 0x3F0) == 0x009D_1320 and rd(p, 0x14) == 0


test_ir_svd.svd = True


# --- the machine, built -----------------------------------------------------

CHILD = r"""
import json, sys
from pyqemu.board import Machine
from pyqemu.construct import IRBuilder
from pyqemu.machines import stm32mp157c_dk2 as dk2
from pyqemu.peripheral import Attrs

if sys.argv[1] == 'synthetic':
    import stm32mp157_synth
    svd = stm32mp157_synth.svd()
    strict = False
else:
    svd = dk2.load_svd(local=sys.argv[1] or None)
    strict = True
names = {p.name for p in svd.peripherals}
b = IRBuilder(dk2.machine_ir(svd, strict_gates=strict), warn=None)
SEC, MCU = Attrs(secure=True), Attrs(requester_id=2)
out = {}


def rd(v, a, attrs=None):
    try:
        return int.from_bytes(v.read(a, 4, attrs), 'little')
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__


def wr(v, a, x, attrs=None):
    try:
        v.write(a, x.to_bytes(4, 'little'), attrs)
        return 'ok'
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__


with Machine.local('arm', b, **b.local_options()) as m:
    c = b.result
    s, ns = c.views['secure'], c.views['nonsecure']
    out['otp16'] = rd(ns, 0x5C005240)
    # BSEC TrustZone: a non-secure write and upper-OTP read fail (SLVERR)
    out['bsec_ns'] = [wr(ns, 0x5C005000, 0xF), rd(ns, 0x5C0052EC),
                      rd(s, 0x5C0052EC, SEC)]
    wr(s, 0x5C005000, 0xF, SEC)
    out['bsec_pwron'] = rd(ns, 0x5C00500C)
    # TAMP: open to both worlds at its backup-domain reset
    wr(ns, 0x5C00A128, 0x1234)
    out['bkp_open'] = rd(ns, 0x5C00A128)
    wr(s, 0x5C00A110, 0xCA7FACE1, SEC)
    wr(s, 0x5C00A114, 0xC0100000, SEC)
    wr(s, 0x5C00A020, 0x80000008, SEC)          # zone 1: BKP0-7
    out['bkp_ns'] = rd(ns, 0x5C00A110)
    if 'HSEM' in names:
        out['hsem'] = [rd(ns, 0x4C000080), rd(ns, 0x4C000084, MCU),
                       rd(ns, 0x4C000080, MCU)]
        wr(ns, 0x4C000100, 1)                   # C1IER
        wr(ns, 0x4C000000, 0x100)               # free semaphore 0
        out['hsem_isr'] = rd(ns, 0x4C000108)
    # the IRQ outputs' GIC inputs (the GIC distributor cannot be read
    # from this thread: it needs a current CPU)
    out['wires'] = {d: [c.devices[d].props[f'sysbus-irq[{n}]']
                        for n in range(k)]
                    for d, k in (('hsem', 1), ('ipcc', 4), ('rtc', 4),
                                 ('tamp', 2), ('rng1', 1))
                    if d in c.devices}
    if 'IPCC' in names:
        # raise IPCC RX0: the level reaches the GIC input
        wr(ns, 0x4C001000, 1)                   # C1CR.RXOIE
        wr(ns, 0x4C001004, 0)                   # C1MR: unmask
        wr(ns, 0x4C001018, 1 << 16)             # C2 sets channel 0
        out['ipcc'] = [rd(ns, 0x4C00101C), rd(ns, 0x4C0013F0)]
    if 'RNG1' in names:
        # secure: the ETZPC makes RNG1 secure at reset (U380 gate)
        wr(s, 0x54003000, 4, SEC)
        out['rng'] = [rd(s, 0x54003004, SEC), rd(s, 0x54003008, SEC),
                      rd(s, 0x54003008, SEC)]
    if 'RTC' in names:
        wr(ns, 0x5C004024, 0xCA)
        wr(ns, 0x5C004024, 0x53)
        wr(ns, 0x5C00400C, 0x80)
        # U393: RCC_BDCR at reset: no RTCCLK, so INITF stays 0
        out['rtc_gated'] = rd(ns, 0x5C00400C)
        # LSEON, then RTCSRC=LSE and RTCCKEN: INITF follows INIT
        wr(ns, 0x50000140, 0x21)
        wr(ns, 0x50000140, 0x21 | 1 << 16 | 1 << 20)
        out['rtc'] = rd(ns, 0x5C00400C)
    m.reset()
    out['after'] = {
        'bkp': [rd(s, 0x5C00A110, SEC), rd(s, 0x5C00A114, SEC)],
        'bsec_pwron': rd(ns, 0x5C00500C),
        'otp16': rd(ns, 0x5C005240),
    }
    if 'HSEM' in names:
        out['after']['hsem'] = [rd(ns, 0x4C000004), rd(ns, 0x4C000108)]
    if 'IPCC' in names:
        out['after']['ipcc'] = rd(ns, 0x4C00101C)
    if 'RTC' in names:
        out['after']['rtc'] = rd(ns, 0x5C00400C)
print(json.dumps(out))
"""


def _skip_machine():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if MODULE.split('_qemu_', 1)[-1] != 'arm':
        return 'the scenario uses the arm target'
    return None


def run_build(source):
    """The built-machine checks; ``source`` is 'synthetic' or a path."""
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, source],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    assert 'Traceback' not in proc.stderr, proc.stderr
    return json.loads(proc.stdout.splitlines()[-1])


def check_common(out):
    # BSEC: the DK2 OTP profile and power status (an svd_stub reads 0)
    assert out['otp16'] == 0x1000_0000, out
    assert out['bsec_pwron'] == (1 << 5) | 1, out       # PWRON, SECURE
    assert out['bsec_ns'] == ['MemoryAccessError', 'MemoryAccessError',
                              0x1272_2301], out
    assert out['bkp_open'] == 0x1234, out
    # TAMP: zone 1 hides BKP4 from the non-secure world; the backup
    # registers survive the machine reset, the BSEC power does not
    assert out['bkp_ns'] == 0, out
    after = out['after']
    assert after['bkp'] == [0xCA7F_ACE1, 0xC010_0000], out
    assert after['bsec_pwron'] == 1 and after['otp16'] == 0x1000_0000, out


def test_machine_synthetic():
    """BSEC and TAMP in the DK2 machine over the synthetic SVD."""
    check_common(run_build('synthetic'))


test_machine_synthetic.machine = True


def test_machine_svd():
    """All six models in the DK2 machine over the ST SVD."""
    out = run_build(os.environ.get(SVD_ENV, ''))
    check_common(out)
    # HSEM: the A7's one-step lock (core 1), an MCU-requester lock (core
    # 2) and its failed try; freeing raises the C1 status; reset frees
    assert out['hsem'] == [LOCK | 0x100, LOCK | 0x200, LOCK | 0x100], out
    assert out['hsem_isr'] == 1, out
    assert out['after']['hsem'] == [0, 0], out
    # IPCC: channel 0 occupied, 6 channels; the A7 lines' GIC inputs
    assert out['ipcc'] == [1, 6], out
    gic = '/machine/gic/unnamed-gpio-in[{}]'.format
    assert out['wires'] == {'hsem': [gic(125)],
                            'ipcc': [gic(100), gic(101), gic(103),
                                     gic(104)],
                            'rtc': [gic(3), gic(41), gic(198), gic(199)],
                            'tamp': [gic(2), gic(197)],
                            'rng1': [gic(133)]}, out['wires']
    assert out['after']['ipcc'] == 0, out
    # RNG1: DRDY, host data (non-zero, two reads differ)
    assert out['rng'][0] == 1 and all(
        isinstance(v, int) and v for v in out['rng'][1:]), out['rng']
    assert out['rng'][1] != out['rng'][2], out['rng']
    # RTC: INIT/INITF after the WPR keys; a system reset clears
    # INIT/INITF/RSF (RM0436 50.6.4)
    assert out['rtc_gated'] & 0xC0 == 0x80, out
    assert out['rtc'] & 0xC0 == 0xC0, out
    assert out['after']['rtc'] & 0xE0 == 0, out


test_machine_svd.machine = True
test_machine_svd.svd = True


# --- U388: a pending RTC/TAMP interrupt survives a system reset -------------

# One A15 and an a15mpcore_priv (one CPU: its GIC distributor is read
# from the main thread); RTC_WKUP_ALARM (output 0) and RTC_WKUP_ALARM_S
# (output 2) on SPI 0 and 1, TAMP's non-secure tamp (output 0) on SPI 2;
# a PinDriver output drives TAMP tamper pin 0.  The RTC runs on an
# injected clock (no QEMU time needed): alarm A at second 3 and the
# secure ck_spre wakeup (WUT 0).  After the flags are pending, a machine
# reset: the GIC forgets its input levels in its own reset; the RTC and
# TAMP keep the flags (backup domain) and their outputs, and the
# extension drives them again after the hold phase, so the three SPIs
# are pending again with no RTC or TAMP access after the reset.
RESET_CHILD = r"""
import json
from pyqemu.board import AccessSize, Device, Machine, MMIORegion, Peripheral
from pyqemu.machines.stm32mp1_peripherals import Rtc, Tamp
from pyqemu.peripheral import Attrs

GIC, RTC, TAMP, PIN = 0x4800_0000, 0x4002_0000, 0x4003_0000, 0x4004_0000
SEC = Attrs(secure=True)
S = 10**9
now = [0]


class PinDriver(Peripheral):
    REGIONS = (MMIORegion('pin', 0x4, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    IRQ_OUTPUTS = 1

    def __init__(self):
        self.level = 0

    def reset(self, kind):
        self.handle.set_irq(0, bool(self.level))

    def read(self, region, offset, size, attrs):
        return self.level

    def write(self, region, offset, value, size, attrs):
        self.level = value & 1
        self.handle.set_irq(0, bool(self.level))


def build(m):
    m.add_cpu('cortex-a15-arm-cpu')
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, (0xeafffffe).to_bytes(4, 'little'))
    mpcore = Device('a15mpcore_priv', **{'num-irq': 64})
    m.attach(mpcore, name='mpcore')
    mpcore.mmio[0].map(GIC)
    rtc = m.add_peripheral(Rtc('', clock=lambda: now[0]), base=RTC)
    tamp = m.add_peripheral(Tamp(''), base=TAMP)
    pin = m.add_peripheral(PinDriver(), base=PIN)
    rtc.irq_out[0].connect(mpcore.gpio_in(0))
    rtc.irq_out[2].connect(mpcore.gpio_in(1))
    tamp.irq_out[0].connect(mpcore.gpio_in(2))
    pin.irq_out[0].connect(tamp.gpio_in(0))


def rd(m, a, attrs=SEC):
    return int.from_bytes(m.memory.read(a, 4, attrs), 'little')


def wr(m, a, x, attrs=SEC):
    m.memory.write(a, x.to_bytes(4, 'little'), attrs)


def spis(m):
    # GICD_ISPENDR1: SPI n is bit n (interrupt 32 + n)
    return rd(m, GIC + 0x1000 + 0x204) & 7


out = {}
with Machine.local('arm', build) as m:
    out['idle'] = spis(m)
    for off, value in ((0x20, 0xE00B),             # SMCR: WUTDPROT=0
                       (0x24, 0xCA), (0x24, 0x53),  # WPR
                       (0x40, 0x80_80_80_03),       # ALRMAR: ss = 03
                       (0x14, 0),                   # WUTR: WUT = 0
                       # CR: WUCKSEL ck_spre, ALRAE, WUTE, ALRAIE, WUTIE
                       (0x18, 4 | 1 << 8 | 1 << 10 | 1 << 12 | 1 << 14)):
        wr(m, RTC + off, value)
    wr(m, TAMP + 0x0, 0xFFFF_0001)                  # CR1: TAMP1E
    wr(m, TAMP + 0x2C, 1)                           # IER: TAMP1IE
    now[0] = 4 * S
    out['rtc_sr'] = rd(m, RTC + 0x50)
    wr(m, PIN, 1)
    out['tamp_sr'] = rd(m, TAMP + 0x30)
    out['before'] = spis(m)
    m.reset()
    # no RTC or TAMP access before this read
    out['after'] = spis(m)
    out['after_sr'] = [rd(m, RTC + 0x50), rd(m, TAMP + 0x30)]
    # a second reset of the same state is as good
    m.reset()
    out['again'] = spis(m)
    # the flags cleared: the lines drop, a reset keeps them low
    wr(m, RTC + 0x5C, 0x7F)                         # RTC_SCR
    wr(m, TAMP + 0x3C, 1)                           # TAMP_SCR
    out['cleared'] = spis(m)
    m.reset()
    out['cleared_reset'] = spis(m)
print(json.dumps(out))
"""


def test_reset_irq_redrive():
    """U388: RTC/TAMP IRQs pending across a machine reset reach the GIC
    again (the extension re-drives every output after the hold phase)."""
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', RESET_CHILD],
                          env=env, cwd=PKGDIR, check=False, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=300)
    assert proc.returncode == 0, proc.stderr
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    assert 'Traceback' not in proc.stderr, proc.stderr
    assert 'raised' not in proc.stderr, proc.stderr
    out = json.loads(proc.stdout.splitlines()[-1])
    assert out['idle'] == 0, out
    assert out['rtc_sr'] & 5 == 5 and out['tamp_sr'] == 1, out
    assert out['before'] == 7, out
    assert out['after'] == 7, out
    assert out['after_sr'][0] & 5 == 5 and out['after_sr'][1] == 1, out
    assert out['again'] == 7, out
    assert out['cleared'] == 0 and out['cleared_reset'] == 0, out


test_reset_irq_redrive.machine = True


# --- the virtual clock in callbacks, a running child ------------------------

def test_vclock_running():
    """handle.vtime_ns and the RTC calendar follow the running VM."""
    import pyqemu.board  # pylint: disable=C0415
    p = pyqemu.board.Machine.spawn(
        MODULE.split('_qemu_', 1)[-1], 'stm32mp1_periph_build:clock',
        pythonpath=[PKGDIR, TESTS], launch_timeout=120,
        shutdown_timeout=120)
    try:
        def vtime():
            return xp(p, pb.VPROBE) | xp(p, pb.VPROBE + 4) << 32

        def seconds():
            tr = xp(p, pb.RTC_BASE)
            return (tr >> 4 & 7) * 10 + (tr & 0xF) + \
                ((tr >> 12 & 7) * 10 + (tr >> 8 & 0xF)) * 60

        v0, s0 = vtime(), seconds()
        wait_for(lambda: seconds() >= s0 + 2, 60, 'the RTC to advance')
        v1, s1 = vtime(), seconds()
        assert v1 > v0 and v1 // 10**9 >= s1 - 1, (v0, v1, s0, s1)
        # stopped, virtual time and the calendar stand still
        p.qmp('stop')
        v2, s2 = vtime(), seconds()
        time.sleep(1.5)
        assert vtime() == v2 and seconds() == s2
        p.qmp('cont')
        p.close()
        assert p.exitcode == 0, (p.exitcode, p.output)
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
        assert 'raised' not in (p.output or ''), p.output
    finally:
        p.kill()


test_vclock_running.machine = True


# --- U386: RTC alarm and wakeup outputs, an idle guest ----------------------

def _rtc_events(icount):
    import pyqemu.board  # pylint: disable=C0415
    opts = {'icount': 'shift=0,sleep=off'} if icount else {}
    p = pyqemu.board.Machine.spawn(
        MODULE.split('_qemu_', 1)[-1], 'stm32mp1_periph_build:rtc_events',
        pythonpath=[PKGDIR, TESTS], launch_timeout=120,
        shutdown_timeout=120, **opts)
    S = 10**9
    try:
        def first(probe):
            return xp(p, probe + 8) | xp(p, probe + 12) << 32

        wait_for(lambda: xp(p, pb.PROBE_A + 4) >= 1, 60, 'the alarm')
        wait_for(lambda: xp(p, pb.PROBE_W + 4) >= 1, 60, 'the wakeup')
        # no RTC access since the build: the timer raised both lines
        assert xp(p, pb.PROBE_A + 0x10) == 0
        a, w = first(pb.PROBE_A), first(pb.PROBE_W)
        assert xp(p, pb.PROBE_A) == 1 and xp(p, pb.PROBE_W) == 1
        assert xp(p, pb.PROBE_A + 4) == 1 and xp(p, pb.PROBE_W + 4) == 1
        if icount:
            assert (w, a) == (S, 3 * S), (w, a)
        else:
            assert S <= w < 3 * S <= a, (w, a)
        # an access now: SR has WUTF and ALRAF, routed per SMCR
        assert xp(p, pb.RTC_BASE + 0x50) & 5 == 5
        assert xp(p, pb.RTC_BASE + 0x54) == 1               # MISR: ALRAF
        assert xp(p, pb.RTC_BASE + 0x58) == 4               # SMISR: WUTF
        p.close()
        assert p.exitcode == 0, (p.exitcode, p.output)
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
        assert 'raised' not in (p.output or ''), p.output
    finally:
        p.kill()


def test_rtc_events_idle():
    """The alarm and the secure wakeup rise with the guest idle."""
    _rtc_events(False)


test_rtc_events_idle.machine = True


def test_rtc_events_icount():
    """The same under icount: at exactly 1 s and 3 s of virtual time."""
    _rtc_events(True)


test_rtc_events_icount.machine = True


def test_rtc_prer_events_icount():
    """U391: a non-default PRER makes the idle alarm/wakeup rise at
    1 s and 0.5 s of virtual time under icount."""
    import pyqemu.board  # pylint: disable=C0415
    p = pyqemu.board.Machine.spawn(
        MODULE.split('_qemu_', 1)[-1], 'stm32mp1_periph_build:rtc_prer_events',
        pythonpath=[PKGDIR, TESTS], launch_timeout=120,
        shutdown_timeout=120, icount='shift=0,sleep=off')
    S = 10**9
    try:
        def first(probe):
            return xp(p, probe + 8) | xp(p, probe + 12) << 32

        wait_for(lambda: xp(p, pb.PROBE_A + 4) >= 1, 60, 'the alarm')
        wait_for(lambda: xp(p, pb.PROBE_W + 4) >= 1, 60, 'the wakeup')
        assert xp(p, pb.PROBE_A + 0x10) == 0
        a, w = first(pb.PROBE_A), first(pb.PROBE_W)
        assert (w, a) == (S // 2, S), (w, a)
        assert xp(p, pb.RTC_BASE + 0x50) & 5 == 5
        assert xp(p, pb.RTC_BASE + 0x54) == 1
        assert xp(p, pb.RTC_BASE + 0x58) == 4
        p.close()
        assert p.exitcode == 0, (p.exitcode, p.output)
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
        assert 'raised' not in (p.output or ''), p.output
    finally:
        p.kill()


test_rtc_prer_events_icount.machine = True


def test_rtc_rcc_events_icount():
    """U393: the RCC's rtc_ck clock drives the RTC in a built machine:
    HSE/64 with PRER 124/2999 is 1 Hz; gated (RTCCKEN=0, then the
    system reset's HSEON=0) the calendar and wakeup stand still; the
    guest's RCC writes at ~0.5 s restart it, and the alarm/wakeup timer
    is re-armed from that instant, under icount."""
    import pyqemu.board  # pylint: disable=C0415
    p = pyqemu.board.Machine.spawn(
        MODULE.split('_qemu_', 1)[-1], 'stm32mp1_periph_build:rtc_rcc_events',
        pythonpath=[PKGDIR, TESTS], launch_timeout=120,
        shutdown_timeout=120, icount='shift=0,sleep=off')
    S = 10**9
    try:
        def first(probe):
            return xp(p, probe + 8) | xp(p, probe + 12) << 32

        wait_for(lambda: xp(p, pb.PROBE_A + 4) >= 1, 120, 'the alarm')
        wait_for(lambda: xp(p, pb.PROBE_W + 4) >= 1, 60, 'the wakeup')
        assert xp(p, pb.PROBE_A + 0x10) == 0          # no RTC access
        a, w = first(pb.PROBE_A), first(pb.PROBE_W)
        on = xp(p, pb.STAMP) | xp(p, pb.STAMP + 4) << 32
        # the clock came back at the BDCR write, a few ns before STAMP
        assert S // 2 <= on < S, on
        assert on - 16 <= w - S <= on, (on, w)
        assert a - w == S, (on, w, a)
        # RCC_BDCR kept its selection; the RTC counts on 375 kHz
        assert xp(p, pb.RCC_BASE + 0x140) >> 16 & 0x13 == 0x13
        assert xp(p, pb.RCC_BASE + 0x44) == 0x3F
        assert xp(p, pb.RTC_BASE + 0x50) & 5 == 5
        assert xp(p, pb.RTC_BASE + 0x54) == 1
        assert xp(p, pb.RTC_BASE + 0x58) == 4
        p.close()
        assert p.exitcode == 0, (p.exitcode, p.output)
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
        assert 'raised' not in (p.output or ''), p.output
    finally:
        p.kill()


test_rtc_rcc_events_icount.machine = True


def test_lptim_events_icount():
    """
    U481: in a built machine the Lptim's one-shot autoreload match
    (16384 clocks of a 32768 Hz kernel clock: 0.5 s) raises its output
    through the extension's virtual timer while the guest idles in WFI
    and never polls the LPTIM (the DK2 Linux broadcast clockevent's
    case: the CPUs wait in idle for this interrupt), under icount.
    """
    import pyqemu.board  # pylint: disable=C0415
    p = pyqemu.board.Machine.spawn(
        MODULE.split('_qemu_', 1)[-1], 'stm32mp1_periph_build:lptim_events',
        pythonpath=[PKGDIR, TESTS], launch_timeout=120,
        shutdown_timeout=120, icount='shift=0,sleep=off')
    S = 10**9
    try:
        wait_for(lambda: xp(p, pb.PROBE_A + 4) >= 1, 60, 'the ARRM line')
        first = xp(p, pb.PROBE_A + 8) | xp(p, pb.PROBE_A + 12) << 32
        start = xp(p, pb.STAMP) | xp(p, pb.STAMP + 4) << 32
        # the start write is one instruction group before STAMP
        assert 0 < start < S // 100, start
        assert start - 64 <= first - S // 2 <= start, (start, first)
        # the guest's five writes only: the expiry was no access
        assert xp(p, pb.PROBE_A + 0x10) == 5
        assert xp(p, pb.PROBE_A) == 1 and xp(p, pb.PROBE_A + 4) == 1
        # an access now: ISR has ARRM (and ARROK), the one-shot stopped
        assert xp(p, pb.LPTIM_BASE) & 0x12 == 0x12
        assert xp(p, pb.LPTIM_BASE + 0x1C) == 0
        p.close()
        assert p.exitcode == 0, (p.exitcode, p.output)
        assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
            p.output
        assert 'raised' not in (p.output or ''), p.output
    finally:
        p.kill()


test_lptim_events_icount.machine = True


# --- the HSEM synchronous path, two children over the link ------------------

def _link_reason():
    reason = _skip_machine()
    if reason:
        return reason
    try:
        import google.protobuf  # noqa: F401  pylint: disable=W0611,C0415
    except ImportError as exc:
        # D33: not installed by the test; "meson compile
        # pyvenv_pyqemu_group" puts it in the build's pyvenv
        return (f'no protobuf runtime: {exc}; install it into the '
                f'build pyvenv with "meson compile pyvenv_pyqemu_group" '
                f'(pythondeps.toml [pyqemu])')
    if not GENDIR:
        return 'PYQEMU_LINK_GENDIR (or --gendir) is not set'
    import pyqemu.link as link_mod  # pylint: disable=C0415
    try:
        link_mod.load_schema(GENDIR)
    except link_mod.SchemaUnavailable as exc:
        return f'no schema: {exc}'
    return None


def xp(p, addr):
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1wx {addr:#x}'})
    m = re.search(r':\s*(0x[0-9a-f]+)', out)
    assert m, out
    return int(m.group(1), 16)


def wait_for(pred, timeout=120, what='condition'):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError(f'timeout waiting for {what}')
        time.sleep(0.02)


def test_hsem_sync_path():
    """The M4 side's proxy accesses run on the owner's HSEM (D71)."""
    import pyqemu.board  # pylint: disable=C0415
    import pyqemu.link as link  # pylint: disable=C0415
    coord = link.Coordinator()
    coord.connect('mcu', 'hsem.hsem', 'owner', 'hsem.mcu')
    coord.connect('owner', 'hsem.mcu_irq', 'mcu', 'hsem.irq')
    procs = []

    def spawn(peer, build):
        p = pyqemu.board.Machine.spawn(
            MODULE.split('_qemu_', 1)[-1], f'stm32mp1_periph_build:{build}',
            link=coord, peer_id=peer, pythonpath=[PKGDIR, TESTS],
            launch_timeout=120, shutdown_timeout=120)
        procs.append(p)
        coord.wait_peer(peer, 10)
        return p

    try:
        owner = spawn('owner', 'owner')
        mcu = spawn('mcu', 'mcu')
        wait_for(lambda: xp(mcu, pb.RESULT) == pb.MAGIC, what='the guest')
        assert xp(mcu, pb.RESULT + 4) == LOCK | 0x200      # one-step lock
        assert xp(mcu, pb.RESULT + 8) == 0                 # freed
        assert xp(mcu, pb.RESULT + 12) == LOCK | 0x205     # two-step lock
        base = pb.BASE
        assert xp(owner, base + 0x10) == LOCK | 0x205
        assert xp(owner, base + 0xC) == 0
        assert xp(owner, base + 0x118) == 1 << 3           # C2ISR
        assert xp(owner, base + 0x11C) == 1 << 3           # C2MISR
        # the owner's HSEM_IT2 reached the proxy's IRQ output 0 over the
        # mcu_irq port (D71 event-mirrored line)
        wait_for(lambda: xp(mcu, pb.PROBE) == 1, 30, 'the mirrored IRQ')
        assert xp(mcu, pb.PROBE + 4) == 1
        # the owner's own one-step lock is core 1; the proxy sees it
        assert xp(owner, base + 0x8C) == LOCK | 0x100
        assert xp(mcu, base + 0xC) == LOCK | 0x100
        for p in (mcu, owner):
            p.close()
            assert p.exitcode == 0, (p.exitcode, p.output)
            assert not any(r in (p.output or '')
                           for r in SANITIZER_REPORTS), p.output
            assert 'raised' not in (p.output or ''), p.output
    finally:
        for p in procs:
            p.kill()
        coord.close()


test_hsem_sync_path.link = True


def main():
    global PKGDIR, GENDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--gendir', default=GENDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None,
                        help='run only the tests whose name has this')
    parser.add_argument('-x', dest='exclude', default=None,
                        help='skip the tests whose name has this')
    args = parser.parse_args()
    PKGDIR, GENDIR, MODULE = args.pkgdir, args.gendir, args.module
    failed = ran = skipped = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if args.only is not None and args.only not in name:
            continue
        if args.exclude is not None and args.exclude in name:
            continue
        reason = None
        if getattr(fn, 'link', False):
            reason = _link_reason()
        elif getattr(fn, 'machine', False):
            reason = _skip_machine()
        if reason is None and getattr(fn, 'svd', False) and svd() is None:
            reason = 'the pinned STM32MP157 SVD is not available locally'
        if reason:
            skipped += 1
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
        sys.stdout.flush()
    if failed:
        return 1
    return 0 if ran else 77


if __name__ == '__main__':
    sys.exit(main())
