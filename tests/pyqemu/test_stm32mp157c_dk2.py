#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The STM32MP157C-DK2 L3 machine file (E11 W4, U368):
# pyqemu.machines.stm32mp1 (the mirror_ready register hook and the RCC
# Python peripheral) on synthetic register blocks, then the machine
# definition pyqemu.machines.stm32mp157c_dk2: machine IR, ready values
# and hooks, the permanent secure map (G11: the ROM only; SYSRAM and
# every DECPROT peripheral and memory are gated at run time by the
# ETZPC, qemu:U380/U383, whose own tests are test_stm32mp157c_secure.py)
# and
# pyqemu.construct's prepare, all pure Python; and, with a build tree,
# the machine built in a fresh child process (views, DDR aliases, ready
# values, RCC, and the TZC-400 tzcint on GIC SPI 4, U384).  Each runs
# over a small hand-written SVD
# (stm32mp157_synth.py), and again over the pinned ST SVD (catalogue
# entry stm32mp157-svd, D76) when it is available.
#
# The ST SVD is never vendored (D22): those tests read it from
# PYQEMU_STM32MP157_SVD (a local copy outside the QEMU tree) or from
# the per-user input cache (<state>/qemu/inputs/sha256/<sha256>/
# STM32MP157x.svd), and are skipped when neither has it.  Run:
#
#   tests/pyqemu/test_stm32mp157c_dk2.py
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_stm32mp157c_dk2.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped.

import argparse
import collections
import json
import os
import re
import struct
import subprocess
import sys
import time
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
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
from pyqemu.construct import IRBuilder  # noqa: E402
from pyqemu.ir import (  # noqa: E402
    Access, DeviceNode, Field, Hook, IRQRef, MachineIR, ProvenanceError,
    Register, RegisterBlock, SchemaError,
)
from pyqemu.machines import stm32mp157c_dk2 as dk2  # noqa: E402
from pyqemu.machines.stm32mp1 import (  # noqa: E402
    CSI_HZ, HSE_HZ, HSI_HZ, LSE_HZ, LSI_HZ, RCC_KERNEL_GATES, RCC_READY,
    Rcc,
    mirror_ready, rcc_init,
)
from pyqemu.machines.stm32mp1_peripherals import PERIPHERALS  # noqa: E402
from pyqemu.overrides import RegisterDispatcher  # noqa: E402
from pyqemu.peripheral import Attrs  # noqa: E402
import stm32mp157_synth as synth  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
RO, RW = Access.RO, Access.RW
_SVD = []

# Deliberate pins (U383 review, U396, U395): the number of DECPROT gates
# over the synthetic test SVD (stm32mp157_synth.py) and over the pinned
# ST SVD (D22, D76).  Update them together with the fixture/SVD pin.  The
# synthetic count includes TT_FDCAN: its gate is kept over the FDCAN
# message RAM alone, a memory node of the machine file (U402).  The six
# memories with a DECPROT index of their own (BKPSRAM, SRAM1..4, RETRAM)
# sit behind IOMMU ports since U395 (PORT_COUNT), not gates.  D90
# removed the false GPIOZ gate (DECPROT 6 is reserved in RM0436).
SYNTH_GATE_COUNT = 13
ST_GATE_COUNT = 74
PORT_COUNT = 6


def svd():
    """The imported SVD, or None when it is not available locally."""
    if not _SVD:
        local = os.environ.get(SVD_ENV) or None
        try:
            _SVD.append(dk2.load_svd(
                InputCache.user(allow_fetch=False), local=local))
        except ProvenanceError as e:
            _SVD.append(None)
            print(f'note: no STM32MP157 SVD ({e}); set {SVD_ENV} or seed '
                  'the user input cache')
    return _SVD[0]


def reg(name, offset, reset=0, access=RW, fields=()):
    return Register(name, offset, 32, access, reset, 0xffff_ffff,
                    fields=tuple(fields))


def fld(name, lsb, access=RW, width=1):
    return Field(name, lsb, width, access)


# The register hook

def test_mirror_ready():
    """mirror_ready keeps RDY bits equal to their ON bits (OC6-B)."""
    block = RegisterBlock('pwr-block', 'pwr', 'little', 32, registers=(
        reg('CR3', 0, 0xF000_0000,
            fields=(fld('EN1', 28), fld('RDY1', 29, RO),
                    fld('EN2', 30), fld('RDY2', 31, RO))),
        reg('OTHER', 4)))
    hook = Hook('rdy', 'runtime', 'pwr.CR3',
                'pyqemu.machines.stm32mp1:mirror_ready', 'after',
                {'pairs': '28:29,30:31'})
    m = MachineIR('t', 'arm', devices=(DeviceNode(
        'pwr', impl='svd_stub', registers=block, hooks=(hook,)),))
    d = RegisterDispatcher(m, 'pwr')
    assert d.read(0, 4).value == 0xF000_0000
    d.write(0, 0x1000_0000, 4)            # EN1 only
    assert d.peek('CR3') == 0x3000_0000, hex(d.peek('CR3'))
    assert d.read(0, 4).value == 0x3000_0000
    d.write(0, 0x4000_0000, 4)            # EN2 only; RDY1 drops
    assert d.read(0, 4).value == 0xC000_0000
    d.write(4, 0x1234, 4)
    assert d.read(4, 4).value == 0x1234
    for bad in ('', '28', '28:40', 'a:b', None):
        ctx = collections.namedtuple('C', 'value config register hook_id')(
            0, {'pairs': bad} if bad is not None else {}, block.registers[0],
            'rdy')
        try:
            mirror_ready(ctx)
        except ValueError:
            continue
        raise AssertionError(f'pairs {bad!r} accepted')


# The RCC Python peripheral

def rcc_block():
    """A synthetic RCC with the registers the rules need."""
    on = (fld('HSION', 0), fld('CSION', 4), fld('HSEON', 8))
    return RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=(
        reg('RCC_OCENSETR', 0x0C, 0x1, fields=on),
        reg('RCC_OCENCLRR', 0x10, 0x1, fields=on),
        reg('RCC_MPCKSELR', 0x20, 0x8000_0000,
            fields=(fld('MPUSRC', 0, width=2), fld('MPUSRCRDY', 31, RO))),
        *(reg(f'RCC_PLL{i}CR', 0x80 + 0x20 * i, 0,
              fields=(fld('PLLON', 0), fld(f'PLL{i}RDY', 1, RO)))
          for i in range(1, 5)),
        reg('RCC_RTCDIVR', 0x44, 0, fields=(fld('RTCDIV', 0, width=6),)),
        # RTCSRC read-only as in ST's SVD v1.7 (U393: RCC_WRITE_ONCE)
        reg('RCC_BDCR', 0x140, 0x20,
            fields=(fld('LSEON', 0), fld('LSERDY', 2, RO),
                    fld('RTCSRC', 16, RO, 2), fld('RTCCKEN', 20),
                    fld('VSWRST', 31))),
        reg('RCC_RDLSICR', 0x144, 0,
            fields=(fld('LSION', 0), fld('LSIRDY', 1, RO))),
        reg('RCC_BR_RSTSCLRR', 0x400, 0x15),
        reg('RCC_MP_RSTSSETR', 0x404, 0),
        reg('RCC_MP_RSTSCLRR', 0x408, 0),
        reg('RCC_OCRDYR', 0x808, 0, RO,
            fields=(fld('HSIRDY', 0, RO), fld('HSIDIVRDY', 2, RO),
                    fld('CSIRDY', 4, RO), fld('HSERDY', 8, RO),
                    fld('MPUCKRDY', 23, RO), fld('AXICKRDY', 24, RO))),
        reg('RCC_MP_APB1ENSETR', 0xA00, 0),
        reg('RCC_MP_APB1ENCLRR', 0xA04, 0),
    ))


def rd(p, off, size=4):
    return p.read(0, off, size, None)


def wr(p, off, value, size=4):
    p.write(0, off, value, size, None)


def test_rcc_rules():
    """Rcc: set/clear pairs, w1c, ON->RDY, RO bits, lanes, reset."""
    init = rcc_init(rcc_block())
    assert init['setclr'] == 'c:10,404:408,a00:a04', init['setclr']
    assert init['w1c'] == '400', init['w1c']
    assert len(init['ready'].split(',')) == len(RCC_READY)
    p = Rcc(**init)
    # HSI is on at reset and ready; the divider/MPU/AXI bits read 1
    assert rd(p, 0x808) == (1 << 0) | (1 << 2) | (1 << 23) | (1 << 24)
    wr(p, 0x0C, 1 << 8)                       # HSEON set
    assert rd(p, 0x0C) == rd(p, 0x10) == 0x101
    assert rd(p, 0x808) & (1 << 8)
    wr(p, 0x10, 1 << 0)                       # HSION clear
    assert rd(p, 0x0C) == 0x100 and not rd(p, 0x808) & 1
    wr(p, 0x0C, 0)                            # zeros change nothing
    assert rd(p, 0x0C) == 0x100
    # same-register PLL ready; RDY is read-only
    wr(p, 0xA0, 0x2)
    assert rd(p, 0xA0) == 0
    wr(p, 0xA0, 0x1)
    assert rd(p, 0xA0) == 0x3
    wr(p, 0x140, 0x21)                       # LSEON, keep bit 5
    assert rd(p, 0x140) == 0x25
    wr(p, 0x144, 1)
    assert rd(p, 0x144) == 0x3
    # bit-31 ready bits keep their reset value
    wr(p, 0x20, 0x2)
    assert rd(p, 0x20) == 0x8000_0002
    # write-1-to-clear reset status, and the MP set/clear pair
    wr(p, 0x400, 0x4)
    assert rd(p, 0x400) == 0x11
    wr(p, 0x404, 0x6)
    wr(p, 0x408, 0x2)
    assert rd(p, 0x404) == rd(p, 0x408) == 0x4
    # byte lanes, and the set/clear pair's sub-word write
    wr(p, 0xA00, 0x80, 1)
    wr(p, 0xA01, 0x01, 1)
    assert rd(p, 0xA00) == 0x180 and rd(p, 0xA01, 1) == 0x01
    wr(p, 0xA04, 0x80, 1)
    assert rd(p, 0xA04) == 0x100
    wr(p, 0x24, 0x8000, 2)
    assert rd(p, 0x24) == rd(p, 0x24, 2) == 0
    # an offset outside the table reads 0, a write is ignored
    wr(p, 0xFFC, 0xFFFF_FFFF)
    assert rd(p, 0xFFC) == 0
    p.reset(None)
    assert rd(p, 0x0C) == 0x1 and rd(p, 0xA00) == 0 and \
        rd(p, 0xA0) == 0 and rd(p, 0x400) == 0x15
    # RCC_BDCR is in the VSW domain: the system reset kept LSEON
    assert rd(p, 0x140) == 0x25
    p.backup_reset()
    assert rd(p, 0x140) == 0x20


class FakeHandle:
    """The clock and reset side of a PeripheralHandle, for a pure Rcc."""

    def __init__(self):
        self.clocks = {}
        self.resets = 0

    def set_clock(self, name, hz):
        self.clocks[name] = hz

    def request_system_reset(self):
        self.resets += 1


#: every Rcc clock output stopped (the synthetic block has no tree)
ZERO_CLOCKS = {'rtc_ck': 0, 'sdmmc1_k': 0, 'sdmmc2_k': 0, 'hsi_ck': 0,
               'csi_ck': 0, 'tim15_k': 0,
               **{f'lptim{n}_k': 0 for n in range(1, 6)}}


def test_rcc_rtc_clock():
    """U393: RCC_BDCR/RCC_RTCDIVR select and gate rtc_ck (RM0436)."""
    init = rcc_init(rcc_block())
    assert init['once'] == '140:30000' and init['backup'] == '140'
    assert init['rtc'] == '140:44:c:144'
    assert (init['hse_hz'], init['lse_hz'], init['lsi_hz']) == \
        (HSE_HZ, LSE_HZ, LSI_HZ) == (24_000_000, 32_768, 32_000)
    p = Rcc(**init)
    h = p.handle = FakeHandle()
    p.reset(None)
    # reset 0x20: RTCSRC=0, RTCCKEN=0: no RTC clock
    assert rd(p, 0x140) == 0x20 and p.rtc_hz == 0
    assert h.clocks == ZERO_CLOCKS
    # RTCCKEN without a source: still none; LSE selected but LSE off:
    # none; LSEON: 32768 Hz
    wr(p, 0x140, 0x20 | 1 << 20)
    assert p.rtc_hz == 0
    wr(p, 0x140, 0x20 | 1 << 16 | 1 << 20)
    assert rd(p, 0x140) >> 16 & 3 == 1 and p.rtc_hz == 0
    wr(p, 0x140, 0x21 | 1 << 16 | 1 << 20)
    assert p.rtc_hz == 32_768 and h.clocks['rtc_ck'] == 32_768
    # RTCCKEN gates it off and on
    wr(p, 0x140, 0x21 | 1 << 16)
    assert p.rtc_hz == 0 and h.clocks['rtc_ck'] == 0
    wr(p, 0x140, 0x21 | 1 << 16 | 1 << 20)
    assert h.clocks['rtc_ck'] == 32_768
    # RTCSRC is write-once: HSE (3) and none (0) are ignored now
    for src in (3, 0, 2):
        wr(p, 0x140, 0x21 | src << 16 | 1 << 20)
        assert rd(p, 0x140) >> 16 & 3 == 1 and p.rtc_hz == 32_768
    # a byte write of the other lanes keeps it too
    wr(p, 0x142, 0x13, 1)
    assert rd(p, 0x140) >> 16 & 3 == 1
    # a system reset keeps the VSW domain: the RTC keeps its clock
    p.reset(None)
    assert rd(p, 0x140) == 0x25 | 1 << 16 | 1 << 20
    assert h.clocks['rtc_ck'] == 32_768
    # VSWRST holds the domain in reset (clock off, selection cleared);
    # writes while it is set change nothing else
    wr(p, 0x140, 1 << 31 | 0x21 | 3 << 16 | 1 << 20)
    assert rd(p, 0x140) == 0x8000_0020 and h.clocks['rtc_ck'] == 0
    wr(p, 0x140, 0x20)
    assert rd(p, 0x140) == 0x20
    # the selection is free again: LSI, gated by LSION
    wr(p, 0x140, 0x20 | 2 << 16 | 1 << 20)
    assert rd(p, 0x140) >> 16 & 3 == 2 and p.rtc_hz == 0
    wr(p, 0x144, 1)
    assert p.rtc_hz == 32_000 and h.clocks['rtc_ck'] == 32_000
    wr(p, 0x144, 0)
    assert h.clocks['rtc_ck'] == 0
    # HSE / (RTCDIV + 1), gated by HSEON (OCENSETR/OCENCLRR pair)
    p.backup_reset()
    assert h.clocks['rtc_ck'] == 0
    wr(p, 0x140, 0x20 | 3 << 16 | 1 << 20)
    assert p.rtc_hz == 0                             # HSE off
    wr(p, 0x0C, 1 << 8)
    assert p.rtc_hz == 24_000_000
    for div, hz in ((0, 24_000_000), (1, 12_000_000), (63, 375_000),
                    (6, 3_428_571), (0x7F, 375_000)):
        wr(p, 0x44, div)
        # only RTCDIV[5:0] divides (a stored bit above it does not)
        assert p.rtc_hz == hz == h.clocks['rtc_ck'], (div, hz)
    wr(p, 0x10, 1 << 8)                              # HSEON clear
    assert h.clocks['rtc_ck'] == 0
    # a system reset clears HSEON and RTCDIV (not VSW domain), so the
    # HSE-clocked RTC stops until the firmware starts the HSE again
    wr(p, 0x0C, 1 << 8)
    assert h.clocks['rtc_ck'] == 375_000
    p.reset(None)
    assert rd(p, 0x140) >> 16 & 3 == 3 and h.clocks['rtc_ck'] == 0
    wr(p, 0x0C, 1 << 8)
    assert h.clocks['rtc_ck'] == 24_000_000
    # without the rtc record the output stays stopped
    q = Rcc(**{**init, 'rtc': ''})
    q.handle = FakeHandle()
    wr(q, 0x140, 0x21 | 1 << 16 | 1 << 20)
    assert q.rtc_hz == 0 and q.handle.clocks == ZERO_CLOCKS


def test_rcc_kernel_gates():
    """U454: RCC_MP_AHB6ENSETR/CLRR SDMMC1EN/SDMMC2EN gate sdmmc1_k and
    sdmmc2_k at the HSI (RM0436, SVD RCC block offsets 0x218/0x21C)."""
    assert [g[0] for g in RCC_KERNEL_GATES] == ['sdmmc1_k', 'sdmmc2_k']
    assert Rcc.CLOCK_OUTPUTS == ('rtc_ck', 'sdmmc1_k', 'sdmmc2_k',
                                 'hsi_ck', 'csi_ck', 'tim15_k',
                                 *(f'lptim{n}_k' for n in range(1, 6)))
    en = (fld('SDMMC1EN', 16), fld('SDMMC2EN', 17))
    blk = rcc_block()
    blk = RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=(
        *blk.registers,
        reg('RCC_MP_AHB6ENSETR', 0x218, 0, fields=en),
        reg('RCC_MP_AHB6ENCLRR', 0x21C, 0, fields=en)))
    init = rcc_init(blk)
    assert init['gates'] == '0:218:10,1:218:11', init['gates']
    assert init['hsi_hz'] == HSI_HZ == 64_000_000
    # the synthetic block without the AHB6 registers has no gate
    assert rcc_init(rcc_block())['gates'] == ''
    p = Rcc(**init)
    h = p.handle = FakeHandle()
    p.reset(None)
    assert h.clocks == ZERO_CLOCKS
    wr(p, 0x218, 1 << 16)
    assert (h.clocks['sdmmc1_k'], h.clocks['sdmmc2_k']) == (64_000_000, 0)
    wr(p, 0x218, 1 << 17)
    assert p.kernel_hz('sdmmc2_k') == 64_000_000
    wr(p, 0x21C, 1 << 16)
    assert (h.clocks['sdmmc1_k'], h.clocks['sdmmc2_k']) == (0, 64_000_000)
    # a byte write of the third lane sets SDMMC1EN again
    wr(p, 0x21A, 0x01, 1)
    assert h.clocks['sdmmc1_k'] == 64_000_000
    # a system reset closes the gates (not VSW domain)
    p.reset(None)
    assert (h.clocks['sdmmc1_k'], h.clocks['sdmmc2_k']) == (0, 0)
    q = Rcc(**{**init, 'hsi_hz': 1000})
    wr(q, 0x218, 1 << 16)
    assert q.kernel_hz('sdmmc1_k') == 1000
    try:
        q.kernel_hz('rtc_ck')
    except KeyError:
        pass
    else:
        raise AssertionError('rtc_ck is no kernel clock gate')
    # a gate field elsewhere than RM0436 places it is refused
    moved = RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=tuple(
        Register(r.name, r.offset, 32, r.access, r.reset, r.reset_mask,
                 fields=tuple(Field(f.name, 18, 1, f.access)
                              if f.name == 'SDMMC1EN' else f
                              for f in r.fields))
        for r in blk.registers))
    try:
        rcc_init(moved)
    except SchemaError as e:
        assert 'SDMMC1EN' in str(e), e
    else:
        raise AssertionError('a moved SDMMC1EN accepted')


def tree_block():
    """The synthetic RCC plus the U472 clock-tree, timer-gate and system
    reset registers at their ST SVD v1.7 offsets."""
    on = (fld('HSION', 0), fld('CSION', 4), fld('HSEON', 8))
    rdy = fld('RDY', 31, RO)
    regs = tuple(r for r in rcc_block().registers
                 if r.name not in ('RCC_OCENSETR', 'RCC_OCENCLRR',
                                   'RCC_MP_RSTSSETR', 'RCC_MP_RSTSCLRR'))
    return RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=(
        *regs,
        reg('RCC_OCENSETR', 0x0C, 0x1, fields=on),
        reg('RCC_OCENCLRR', 0x10, 0x1, fields=on),
        reg('RCC_HSICFGR', 0x18, 0, fields=(fld('HSIDIV', 0, width=2),)),
        reg('RCC_MSSCKSELR', 0x48, 0x8000_0000,
            fields=(fld('MCUSSRC', 0, width=2), rdy)),
        reg('RCC_MP_GRSTCSETR', 0x404, 0,
            fields=(fld('MPSYSRST', 0), fld('MCURST', 1),
                    fld('MPUP0RST', 4), fld('MPUP1RST', 5))),
        reg('RCC_MP_RSTSCLRR', 0x408, 0, fields=(fld('MPSYSRSTF', 6),)),
        reg('RCC_MP_RSTSSETR', 0x420, 0, fields=(fld('MPSYSRSTF', 6),)),
        reg('RCC_RCK3SELR', 0x820, 0x8000_0000,
            fields=(fld('PLL3SRC', 0, width=2), rdy)),
        reg('RCC_TIMG2PRER', 0x82C, 0x8000_0000,
            fields=(fld('TIMG2PRE', 0), rdy)),
        reg('RCC_MCUDIVR', 0x830, 0x8000_0000,
            fields=(fld('MCUDIV', 0, width=4), rdy)),
        reg('RCC_APB2DIVR', 0x838, 0x8000_0000,
            fields=(fld('APB2DIV', 0, width=3), rdy)),
        reg('RCC_PLL3CR', 0x880, 0,
            fields=(fld('PLLON', 0), fld('PLL3RDY', 1, RO),
                    fld('DIVPEN', 4))),
        reg('RCC_PLL3CFGR1', 0x884, 0x0001_0031,
            fields=(fld('DIVN', 0, width=9), fld('DIVM3', 16, width=6))),
        reg('RCC_PLL3CFGR2', 0x888, 0x0001_0101,
            fields=(fld('DIVP', 0, width=7),)),
        reg('RCC_PLL3FRACR', 0x88C, 0,
            fields=(fld('FRACV', 3, width=13), fld('FRACLE', 16))),
        reg('RCC_MP_APB2ENSETR', 0xA08, 0, fields=(fld('TIM15EN', 2),)),
        reg('RCC_MP_APB2ENCLRR', 0xA0C, 0, fields=(fld('TIM15EN', 2),)),
    ))


def test_rcc_osc_timer_clocks():
    """U472: hsi_ck, csi_ck and tim15_k from the RCC registers (RM0436;
    the DK2 TF-A's PLL3/MCU/APB2 programming gives 208.88 MHz)."""
    init = rcc_init(tree_block())
    assert init['tree'] == 'c:18:48:820:880:884:888:88c:830:838:82c', init
    assert init['timers'] == '0:a08:2' and init['csi_hz'] == CSI_HZ
    p = Rcc(**init)
    h = p.handle = FakeHandle()
    p.reset(None)
    # HSI on at reset (64 MHz, MCUSS = HSI), CSI and the gate off
    assert h.clocks == {**ZERO_CLOCKS, 'hsi_ck': 64_000_000}
    assert p.timg2_hz() == 64_000_000 and p.timer_hz('tim15_k') == 0
    wr(p, 0x0C, 1 << 4)                              # CSION
    assert h.clocks['csi_ck'] == 4_000_000
    wr(p, 0x18, 2)                                   # HSIDIV /4
    assert h.clocks['hsi_ck'] == 16_000_000
    wr(p, 0x18, 0)
    wr(p, 0xA08, 1 << 2)                             # TIM15EN
    assert h.clocks['tim15_k'] == 64_000_000
    # the DK2 TF-A: HSE on, PLL3 from HSE, M 1, N 0x21, FRACV 0x1a04
    # latched, P 1, MCUSS PLL3, MCUDIV /1, APB2DIV /2
    wr(p, 0x0C, 1 << 8)
    wr(p, 0x820, 1)
    wr(p, 0x884, 1 << 16 | 0x21)
    wr(p, 0x88C, 0x1A04 << 3 | 1 << 16)
    wr(p, 0x888, 0x24_10_01)
    assert p.pll3_p_hz() == 0                        # PLL3 off
    wr(p, 0x880, 1)
    assert p.pll3_p_hz() == 0                        # DIVPEN off
    wr(p, 0x880, 1 | 1 << 4)
    assert p.pll3_p_hz() == 208_877_929
    wr(p, 0x48, 3)
    wr(p, 0x838, 1)
    assert h.clocks['tim15_k'] == 208_877_929 == p.timg2_hz()
    # the timer clock rules: TIMG2PRE 0 doubles pclk2 past /2, 1 past /4
    for apb2, pre, hz in ((0, 0, 208_877_929), (2, 0, 104_438_964),
                          (4, 0, 26_109_740), (2, 1, 208_877_929),
                          (3, 1, 104_438_964), (7, 1, 52_219_480)):
        wr(p, 0x838, apb2)
        wr(p, 0x82C, pre)
        assert p.timg2_hz() == hz, (apb2, pre, p.timg2_hz())
    wr(p, 0x82C, 0)
    wr(p, 0x838, 1)
    wr(p, 0x830, 1)                                  # MCUDIV /2
    assert h.clocks['tim15_k'] == 104_438_964
    wr(p, 0x88C, 0x1A04 << 3)                        # FRACLE 0: integer
    assert p.pll3_p_hz() == 24_000_000 * 34 // 2 // 2
    wr(p, 0xA0C, 1 << 2)                             # TIM15EN clear
    assert h.clocks['tim15_k'] == 0
    for src, hz in ((0, 64_000_000), (1, 24_000_000), (2, 4_000_000)):
        wr(p, 0x48, src)
        wr(p, 0x830, 0)
        assert p.timg2_hz() == hz, src
    wr(p, 0x820, 3)                                  # PLL3: no source
    wr(p, 0x48, 3)
    assert p.timg2_hz() == 0
    # a system reset restores the reset tree: HSI, gate closed
    p.reset(None)
    assert h.clocks == {**ZERO_CLOCKS, 'hsi_ck': 64_000_000}
    try:
        p.osc_hz('lse_ck')
    except KeyError:
        pass
    else:
        raise AssertionError('lse_ck is no oscillator output')
    # without the tree record the outputs stay stopped
    q = Rcc(**{**init, 'tree': ''})
    q.handle = FakeHandle()
    q.reset(None)
    wr(q, 0xA08, 1 << 2)
    assert q.handle.clocks == ZERO_CLOCKS
    assert rcc_init(rcc_block())['tree'] == ''


def test_rcc_lptim_clocks():
    """U481: lptim1_k..lptim5_k: LPTIMnEN gating the LSE (source 3,
    while LSEON) or the LSI (4, while LSION) of LPTIM1SRC/LPTIM23SRC/
    LPTIM45SRC (ST SVD v1.7 offsets); other sources are not modelled."""
    sel = lambda n: (fld(n, 0, width=3),)            # noqa: E731
    apb3 = tuple(fld(f'LPTIM{n}EN', n - 2) for n in range(2, 6))
    regs = tuple(r for r in rcc_block().registers
                 if not r.name.startswith('RCC_MP_APB1EN'))
    blk = RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=(
        *regs,
        reg('RCC_LPTIM45CKSELR', 0x92C, 0, fields=sel('LPTIM45SRC')),
        reg('RCC_LPTIM23CKSELR', 0x930, 0, fields=sel('LPTIM23SRC')),
        reg('RCC_LPTIM1CKSELR', 0x934, 0, fields=sel('LPTIM1SRC')),
        reg('RCC_MP_APB1ENSETR', 0xA00, 0, fields=(fld('LPTIM1EN', 9),)),
        reg('RCC_MP_APB1ENCLRR', 0xA04, 0, fields=(fld('LPTIM1EN', 9),)),
        reg('RCC_MP_APB3ENSETR', 0xA10, 0, fields=apb3),
        reg('RCC_MP_APB3ENCLRR', 0xA14, 0, fields=apb3)))
    init = rcc_init(blk)
    assert init['lptims'] == ('0:a00:9:934,1:a10:0:930,2:a10:1:930,'
                              '3:a10:2:92c,4:a10:3:92c'), init['lptims']
    assert rcc_init(rcc_block())['lptims'] == ''
    p = Rcc(**init)
    h = p.handle = FakeHandle()
    p.reset(None)
    assert h.clocks == ZERO_CLOCKS
    # the DK2 Linux broadcast timer LPTIM4: LSE selected, LSE on, gate
    wr(p, 0x92C, 3)
    assert h.clocks['lptim4_k'] == 0                 # gated, LSE off
    wr(p, 0xA10, 1 << 2)
    assert h.clocks['lptim4_k'] == 0                 # LSE off
    wr(p, 0x140, 1)                                  # LSEON
    assert h.clocks['lptim4_k'] == LSE_HZ == 32_768
    assert h.clocks['lptim5_k'] == 0                 # its gate closed
    wr(p, 0xA10, 1 << 3)
    assert h.clocks['lptim5_k'] == LSE_HZ
    wr(p, 0x92C, 4)                                  # LSI, off
    assert h.clocks['lptim4_k'] == 0
    wr(p, 0x144, 1)                                  # LSION
    assert h.clocks['lptim4_k'] == LSI_HZ == p.lptim_hz('lptim5_k')
    for src in (0, 1, 2, 5, 7):                      # not modelled
        wr(p, 0x92C, src)
        assert h.clocks['lptim4_k'] == 0, src
    wr(p, 0x92C, 3)
    wr(p, 0xA14, 1 << 2)                             # LPTIM4EN clear
    assert h.clocks['lptim4_k'] == 0 and h.clocks['lptim5_k'] == LSE_HZ
    # LPTIM1 and LPTIM2/3 have their own source fields and gates
    wr(p, 0x934, 3)
    wr(p, 0xA00, 1 << 9)
    wr(p, 0x930, 4)
    wr(p, 0xA10, 1 << 1)
    assert (h.clocks['lptim1_k'], h.clocks['lptim2_k'],
            h.clocks['lptim3_k']) == (LSE_HZ, 0, LSI_HZ)
    try:
        p.lptim_hz('tim15_k')
    except KeyError:
        pass
    else:
        raise AssertionError('tim15_k is no LPTIM clock')
    # a system reset: the sources and gates to reset, LSEON (backup
    # domain) kept, every LPTIM clock stopped
    p.reset(None)
    assert all(h.clocks[f'lptim{n}_k'] == 0 for n in range(1, 6))
    for bad in ('5:a10:0:92c', '0:a10:0:92c,0:a10:1:92c', '0:a10:0:1234',
                '0:a10:20:92c'):
        try:
            Rcc(**{**init, 'lptims': bad})
        except ValueError:
            continue
        raise AssertionError(f'lptims={bad!r} accepted')


def test_rcc_system_reset():
    """U472: RCC_MP_GRSTCSETR.MPSYSRST requests a machine reset; the
    reset keeps the reset flags and sets MPSYSRSTF; nothing else."""
    init = rcc_init(tree_block())
    assert init['sysrst'] == '404:420', init['sysrst']
    p = Rcc(**init)
    h = p.handle = FakeHandle()
    p.reset(None)
    wr(p, 0x420, 1 << 0)                             # a PORRSTF flag
    wr(p, 0x0C, 1 << 8)                              # HSEON
    wr(p, 0x140, 0x21)                               # LSEON (VSW)
    # 0s and the unmodelled MCU/core resets: no request, nothing stored
    for value in (0, 1 << 1, 1 << 4, 1 << 5):
        wr(p, 0x404, value)
        assert h.resets == 0 and rd(p, 0x404) == 0, value
    wr(p, 0x404, 1)
    assert h.resets == 1 and rd(p, 0x404) == 0
    # a byte write of lane 0 requests too
    wr(p, 0x404, 1, 1)
    assert h.resets == 2
    # the machine reset that follows: flags kept + MPSYSRSTF, the other
    # registers back to reset values, the VSW domain kept
    p.reset(None)
    assert rd(p, 0x420) == rd(p, 0x408) == 1 | 1 << 6
    assert rd(p, 0x0C) == 0x1 and rd(p, 0x140) == 0x25
    # the firmware clears the flags (RSTSCLRR, the pair's clear side)
    wr(p, 0x408, 1 << 6)
    assert rd(p, 0x420) == 1
    # any other reset (power-on, host) restores the flags' reset value
    p.reset(None)
    assert rd(p, 0x420) == 0 and h.resets == 2
    # without a handle the request is only the flag for the next reset
    q = Rcc(**init)
    wr(q, 0x404, 1)
    q.reset(None)
    assert rd(q, 0x420) == 1 << 6
    # without the sysrst record it is an ordinary register
    r = Rcc(**{**init, 'sysrst': ''})
    r.handle = FakeHandle()
    wr(r, 0x404, 1)
    assert r.handle.resets == 0 and rd(r, 0x404) == 1
    assert rcc_init(rcc_block())['sysrst'] == ''
    for bad in ('404', '420:404', '404:999', '404:420,404:420',
                '408:420'):
        try:
            Rcc(**{**init, 'sysrst': bad})
        except ValueError:
            continue
        raise AssertionError(f'sysrst={bad!r} accepted')


def test_rcc_init_errors():
    """Malformed init strings and SVD blocks fail before QEMU."""
    good = rcc_init(rcc_block())
    for key, bad in (('regs', 'c:1'), ('regs', 'zz:0:0'), ('regs', '3:0:0'),
                     ('setclr', 'c:999'), ('w1c', 'c'),
                     ('ready', '1000:0:808:0'), ('ready', 'c:40:808:0'),
                     # unsigned bare hex only (no sign, prefix, separator)
                     ('regs', '-4:0:0'), ('regs', 'c:-1:0'),
                     ('regs', '0xc:0:0'), ('regs', '1_0:0:0'),
                     ('regs', 'c:100000000:0'), ('regs', ' c:0:0'),
                     ('w1c', '-400'), ('setclr', 'c:-10'),
                     ('ready', 'c:-1:808:0'), ('ready', 'c:0:808:-1'),
                     # U393: once (contiguous field), backup, rtc
                     ('once', '140:0'), ('once', '140:50000'),
                     ('once', '999:1'), ('once', 'c:1'),
                     ('backup', '999'), ('backup', '10'),
                     ('rtc', '140:44:c'), ('rtc', '140:44:c:999'),
                     ('rtc', '140:44:c:144,140:44:c:144'),
                     ('hse_hz', -1), ('lse_hz', 1 << 32),
                     ('lsi_hz', True),
                     # U454: gates (index, register, bit), hsi_hz
                     ('gates', '2:c:0'), ('gates', '0:999:0'),
                     ('gates', '0:c:20'), ('gates', '0:c:0,0:c:1'),
                     ('gates', '0:c'), ('hsi_hz', -1),
                     # U472: tree (11 offsets), timers, csi_hz
                     ('tree', 'c'), ('tree', 'c:18:48:820:880:884:888:88c:'
                                             '830:838:999'),
                     ('timers', '1:a00:2'), ('timers', '0:999:2'),
                     ('timers', '0:a00:20'), ('csi_hz', -1)):
        try:
            Rcc(**{**good, key: bad})
        except ValueError:
            continue
        raise AssertionError(f'{key}={bad!r} accepted')
    try:
        Rcc(regs=1)
    except TypeError:
        pass
    else:
        raise AssertionError('a non-str regs accepted')
    blk = rcc_block()
    no_lsi = RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=tuple(
        r for r in blk.registers if r.name != 'RCC_RDLSICR'))
    try:
        rcc_init(no_lsi)
    except SchemaError as e:
        assert 'RCC_RDLSICR.LSION' in str(e), e
    else:
        raise AssertionError('a missing ready register accepted')
    # U393: the RTC clock fields where RM0436 has them
    for drop, name in (('RCC_RTCDIVR', 'RCC_RTCDIVR.RTCDIV'),
                       ('RTCSRC', 'RCC_BDCR.RTCSRC')):
        regs = []
        for r in blk.registers:
            if r.name == drop:
                continue
            if r.name == 'RCC_BDCR':
                r = Register(r.name, r.offset, 32, r.access, r.reset,
                             r.reset_mask, fields=tuple(
                                 f for f in r.fields if f.name != drop))
            regs.append(r)
        try:
            rcc_init(RegisterBlock('rcc-block', 'rcc', 'little', 32,
                                   registers=tuple(regs)))
        except SchemaError as e:
            assert name in str(e), e
        else:
            raise AssertionError(f'{name} missing accepted')
    moved = RegisterBlock('rcc-block', 'rcc', 'little', 32, registers=tuple(
        Register(r.name, r.offset, 32, r.access, r.reset, r.reset_mask,
                 fields=tuple(Field(f.name, 21, 1, f.access)
                              if f.name == 'RTCCKEN' else f
                              for f in r.fields))
        for r in blk.registers))
    try:
        rcc_init(moved)
    except SchemaError as e:
        assert 'RTCCKEN' in str(e), e
    else:
        raise AssertionError('a moved RTCCKEN accepted')


def test_ddr_size_checked():
    """machine_ir refuses a DDR size outside [64 MiB, 1 GiB] or not 2**n."""
    for bad in (0, 1, 4096, dk2.DDR_MIN_SIZE // 2, 3 << 20, 96 << 20,
                2 << 30, -(512 << 20), True, 512.0 * (1 << 20)):
        try:
            dk2.machine_ir(None, ddr_size=bad)
        except ValueError:
            continue
        raise AssertionError(f'ddr_size {bad!r} accepted')
    mem = {n.id for n in dk2.machine_ir(
        synth.svd(), ddr_size=dk2.DDR_MIN_SIZE,
        strict_gates=False).memory}
    assert {f'ddr.alias{n}' for n in range(1, 16)} <= mem
    assert 'ddr.alias16' not in mem
    mem = {n.id for n in dk2.machine_ir(
        synth.svd(), ddr_size=dk2.DDR_WINDOW,
        strict_gates=False).memory}
    assert not any(i.startswith('ddr.alias') for i in mem)


# The machine definition, over the synthetic SVD (always) and the
# pinned ST SVD (when available)

def test_svd_import():
    """The pinned SVD imports whole, with one unresolved alternate."""
    s = svd()
    assert s.device.name == 'STM32MP157x' and s.device.version == '1.7'
    assert len(s.peripherals) == 123, len(s.peripherals)
    unres = [d for d in s.diagnostics
             if d.code == 'SVD-ALTERNATE-UNRESOLVED']
    assert len(unres) == 1 and 'ETH_DMAC0CARxDR' in unres[0].at, unres
    assert s.provenance.catalog_sha256 == \
        '141e7a4fdb0438bf4ea9fe41439d9f8e7a834021896c22d4ef22a11c8c9ed14f'
    assert {d.severity for d in s.diagnostics} == {'warning'}
    for name in dk2.NOT_MAPPED + ('RCC', 'TAMP', 'BSEC', 'DDRCTRL',
                                  'DDRPHYC', 'PWR', 'SYSCFG', 'TZC',
                                  'STGENC', 'STGENR'):
        s.peripheral(name)


test_svd_import.svd = True


def check_plan(s, *, strict_gates=True):
    """prepare_machine over SVD import ``s``, and the plan's checks."""
    plan = dk2.prepare_machine(s, strict_gates=strict_gates)
    m = plan.machine
    assert plan.cpus == 2
    assert not plan.diagnostics, plan.diagnostics
    devs = {d.id: d for d in m.devices}
    stubs = {i for i, d in devs.items() if d.impl == 'svd_stub'}
    svd_ids = {p.name.lower() for p in s.peripherals
               if p.name not in dk2.NOT_MAPPED}
    # U373: BSEC, HSEM, IPCC, RNG1/2, RTC, TAMP are Python peripherals;
    # U384: the C devices replacing SVD blocks come from SVD_DEVICES
    py_ids = {p.name.lower() for p in s.peripherals
              if p.name in PERIPHERALS} | {'rcc'}
    c_ids = {name.lower() for name in dk2.SVD_DEVICES}
    # U425: FDCAN1/FDCAN2 are the C stm32mp1-fdcan (test_can.py)
    c_ids |= {name.lower() for name, _tt in dk2.FDCAN} & svd_ids
    assert {i for i in c_ids if i.startswith('fdcan')} == \
        ({'fdcan1', 'fdcan2'} & svd_ids)
    assert all(devs[i].qom_type == dk2.FDCAN_TYPE
               for i in c_ids if i.startswith('fdcan'))
    # U443/U450: the console UART4 (SVD USART4) is the C stm32mp1-usart
    # (test_console.py)
    c_ids |= {dk2.CONSOLE_UART.lower()} & svd_ids
    assert all(devs[i].qom_type == dk2.UART_TYPE
               for i in c_ids if i.startswith('usart'))
    # U444: the microSD host SDMMC1 is the C stm32mp1-sdmmc, its slot
    # empty without sdcard= (test_media.py)
    c_ids |= {dk2.SDCARD_SDMMC.lower()} & svd_ids
    assert all(devs[i].qom_type == dk2.SDMMC_TYPE
               for i in c_ids if i.startswith('sdmmc'))
    assert 'sdcard' not in devs
    # U461 (D87 D8(a)): I2C4 (in both SVDs) is the C stm32-i2c-v2, its
    # 0x400 window at the SVD base moved behind its DECPROT 5 gate, its
    # one IRQ on GIC SPI 95 (I2C4_EVT; I2C4_ERR SPI 96 unwired, debt),
    # the STPMIC1 at 0x33 on its i2c-bus; the other I2Cs stay stubs
    assert 'i2c4' in svd_ids
    c_ids |= {'i2c4'}
    i2c4 = devs['i2c4']
    assert (i2c4.impl, i2c4.qom_type, i2c4.registers, dict(i2c4.props)) \
        == ('qom', dk2.I2C_TYPE, None, {}), i2c4
    assert [(x.region, x.base, x.size, x.container) for x in i2c4.mmio] \
        == [(0, 0, 0x400, 'i2c4-bus')], i2c4.mmio
    assert [(x.name, x.line) for x in i2c4.irq_out] == [('irq', 0)]
    assert (5, 'i2c4') in dk2.GATED and dk2.GATE_MEMBERS['i2c4'] == \
        ('i2c4',)
    i2c4_gate = devs['i2c4-gate']
    assert (i2c4_gate.qom_type, i2c4_gate.mmio[0].base,
            i2c4_gate.mmio[0].size, i2c4_gate.links['downstream'].view) == \
        (dk2.GATE_TYPE, 0x5C00_2000, 0x1000, 'i2c4-bus'), i2c4_gate
    i2c_svd = next(p for p in s.peripherals if p.name == 'I2C4')
    assert i2c_svd.base == 0x5C00_2000
    assert {i.name: i.value for i in i2c_svd.interrupts} == \
        {'I2C4_EVT': 95, 'I2C4_ERR': 96}
    (i2c_bus,) = m.buses
    assert (i2c_bus.id, i2c_bus.kind, i2c_bus.provider,
            i2c_bus.local_name) == \
        (dk2.PMIC_BUS, 'i2c-bus', 'i2c4', dk2.I2C_BUS) == \
        ('i2c4-i2c', 'i2c-bus', 'i2c4', 'i2c'), i2c_bus
    pmic = devs[dk2.PMIC_ID]
    assert (pmic.impl, pmic.qom_type, pmic.bus, pmic.bus_address,
            pmic.mmio, dict(pmic.props)) == \
        ('qom', 'stpmic1', 'i2c4-i2c', 0x33, (), {}), pmic
    assert [d.id for d in m.devices if d.bus is not None] == \
        [dk2.PMIC_ID]
    assert all(devs[i].impl == 'svd_stub' for i in svd_ids
               if i.startswith('i2c') and i != 'i2c4')
    # U455: the slot's card-detect switch PB7 (active low): GPIOB is the
    # C stm32mp1-gpio, SDMMC1's card-inserted output drives its pin 7
    # inverted; the other GPIO ports stay SVD stubs
    if {'sdmmc1', 'gpiob'} <= svd_ids:
        c_ids |= {'gpiob'}
        gpiob = devs['gpiob']
        assert (gpiob.impl, gpiob.qom_type) == ('qom', dk2.GPIO_TYPE)
        assert dict(gpiob.props) == {
            'name': 'GPIOB', 'mode-reset': 0xFFFF_FFFF,
            'ospeed-reset': 0, 'pupd-reset': 0}, gpiob.props
        assert [(x.region, x.base, x.size) for x in gpiob.mmio] == \
            [(0, 0x5000_3000, dk2.GPIO_MMIO_SIZE)], gpiob.mmio
        assert [(x.name, x.line) for x in gpiob.irq_in] == \
            [(f'pin{n}', n) for n in range(16)]
        assert ('card_inserted', 'card-inserted[0]') in \
            [(x.name, x.line) for x in devs['sdmmc1'].irq_out]
        (cd,) = [x for x in m.irq_links if x.id == 'sdmmc1_card_detect']
        assert (cd.source, cd.target, cd.invert) == (
            IRQRef('sdmmc1', 'card_inserted', 'gpio'),
            IRQRef('gpiob', 'pin7', 'gpio'), True), cd
    # U472 (D89): the USER button PA14 (active low): GPIOA is the C
    # stm32mp1-gpio, the board inputs device's 'user' output drives its
    # pin 14 (high: released); the other GPIO ports stay SVD stubs
    if 'gpioa' in svd_ids:
        c_ids |= {'gpioa'}
        assert (devs['gpioa'].impl, devs['gpioa'].qom_type) == \
            ('qom', dk2.GPIO_TYPE)
        inp = devs[dk2.INPUTS_ID]
        assert (inp.impl, inp.python.class_ref, inp.mmio) == \
            ('python', dk2.INPUTS_TYPE, ()), inp
        assert dict(inp.python.init) == {'inputs': 'user:1',
                                         'pressed': ''}, inp
        (btn,) = [x for x in m.irq_links if x.source.device == 'inputs']
        assert (btn.source, btn.target, btn.invert) == (
            IRQRef('inputs', 'user'), IRQRef('gpioa', 'pin14', 'gpio'),
            False), btn
    else:
        assert dk2.INPUTS_ID not in devs
    # D90: GPIOZ, TrustZone-aware by its SECCFGR, is the C GPIO where
    # its SVD block has one (the pinned SVD; not the synthetic stub)
    if devs.get('gpioz') is not None and devs['gpioz'].impl == 'qom':
        c_ids |= {'gpioz'}
        assert devs['gpioz'].qom_type == dk2.GPIO_TYPE
        assert devs['gpioz'].props['secure-pins'] == 0xFF
        assert 'gpioz-gate' not in devs
    assert all(devs[i].impl == 'svd_stub' for i in svd_ids
               if i.startswith('gpio') and i not in c_ids)
    assert stubs == (svd_ids - py_ids - c_ids) | {'dbgmcu'}, \
        stubs ^ svd_ids
    assert devs['etzpc'].qom_type == dk2.ETZPC_TYPE
    # the real TZC-400 (D74, U371) in front of the DDR window
    tzc = devs['tzc']
    assert (tzc.impl, tzc.qom_type, tzc.props['base-address'],
            tzc.links['downstream'].memory) == \
        ('qom', 'tzc400', 0xC000_0000, 'ddr-window'), tzc
    assert [(x.region, x.base, x.size) for x in tzc.mmio] == \
        [(0, 0x5C00_6000, 0x1000), (1, 0xC000_0000, 1 << 30)]
    assert set(plan.descriptors) == stubs
    assert {i for i, d in devs.items() if d.impl == 'python'} == \
        py_ids | ({dk2.INPUTS_ID} & set(devs))
    assert devs['gic'].qom_type == 'a15mpcore_priv'
    assert 'gicd' not in devs
    for cpu in ('cpu0', 'cpu1'):
        d = devs[cpu]
        assert d.qom_type == dk2.CPU_TYPE and d.props['cntfrq'] == 24_000_000
        assert (d.links['memory'].view, d.links['secure-memory'].view) == \
            ('nonsecure', 'secure')
    gates = [i for i in devs if i.endswith('-gate')]
    ports = [i for i in devs if i.endswith('-port')]
    # one firewall per DECPROT index the machine has a target of (U383):
    # all 80 over the ST SVD; over the synthetic SVD its 12 reset-secure
    # targets, USART2, the five SRAM1..4/RETRAM memories and TT_FDCAN
    # over the FDCAN message RAM (U402); a memory with an index of its
    # own has an IOMMU port, the others a gate (U395)
    mem_ids = {k for k, *_ in dk2.MEMORY}
    want = [i for _n, i in dk2.GATED if i in mem_ids or
            any(x in devs for x in dk2.GATE_MEMBERS.get(i, ())) or
            i in dk2.GATE_MEMORY]
    assert sorted(gates) == sorted(f'{i}-gate' for i in want
                                   if i not in dk2.PORT_MEMORY), gates
    assert sorted(ports) == sorted(f'{i}-port' for i in dk2.PORT_MEMORY)
    for i in ports:
        assert devs[i].qom_type == dk2.PORT_TYPE == 'pyqemu-attrs-iommu'
    want_gates = ST_GATE_COUNT if strict_gates else SYNTH_GATE_COUNT
    assert len(gates) == want_gates, \
        f'gate count pin: {len(gates)} != {want_gates} ({gates})'
    assert len(ports) == PORT_COUNT, ports
    # U373: the Python peripherals' GIC links come on top
    py_links = [x for x in m.irq_links if x.source.device in py_ids]
    # U425: and the FDCAN controllers' two lines each
    can_links = [x for x in m.irq_links
                 if x.source.device in ('fdcan1', 'fdcan2')]
    assert len(can_links) == 2 * len([i for i in c_ids
                                      if i.startswith('fdcan')])
    # U443: the console UART's GIC link (test_console.py)
    uart_links = [x for x in m.irq_links if x.source.device == 'usart4']
    assert len(uart_links) == len({'usart4'} & c_ids)
    # U444: and the SD/MMC host's, U455: with its card detect on GPIOB
    sdmmc_links = [x for x in m.irq_links if x.source.device == 'sdmmc1']
    assert len(sdmmc_links) == len({'sdmmc1'} & c_ids) + \
        len({'gpiob'} & c_ids)
    # U461: and I2C4's one, on I2C4_EVT (SPI 95) only
    i2c_links = [x for x in m.irq_links if x.source.device == 'i2c4']
    assert [(x.id, x.source, x.target, x.invert) for x in i2c_links] == \
        [('i2c4_irq', IRQRef('i2c4', 'irq'), IRQRef('gic', 95), False)], \
        i2c_links
    assert not [x for x in m.irq_links if x.target == IRQRef('gic', 96)]
    assert sorted(x.id for x in m.irq_links if x.target.device ==
                  'i2c4-gate') == ['etzpc_i2c4_ns_r', 'etzpc_i2c4_ns_w',
                                   'etzpc_i2c4_s']
    # U472: and the board inputs' USER button link
    in_links = [x for x in m.irq_links if x.source.device == 'inputs']
    assert len(in_links) == len({'gpioa'} & c_ids)
    assert len(m.irq_links) == 9 + 3 * (len(gates) + len(ports)) + \
        len(py_links) + len(can_links) + len(uart_links) + \
        len(sdmmc_links) + len(i2c_links) + len(in_links)
    tzcint = next(x for x in m.irq_links if x.id == 'tzc_tzcint')
    assert (tzcint.source.line, tzcint.target.device) == ('tzcint', 'gic')
    assert next(x.line for x in devs['gic'].irq_in
                if x.name == 'spi_tzc') == dk2.TZC_IRQ == 4
    # G11 (narrowed): only the boot ROM is permanently secure-only;
    # SYSRAM, BKPSRAM, SRAM1..4, RETRAM and USART2 are behind the ETZPC
    # (U380, U383); TAMP and BSEC,
    # without a DECPROT index, stay in the system memory (both views):
    # their own registers secure them (U373)
    mem = {n.id: n for n in m.memory}
    secure = {i for i, n in mem.items() if n.container == 'secure'}
    secure |= {i for i, d in devs.items()
               if any(x.container == 'secure' for x in d.mmio)}
    assert secure == {'rom'} == set(dk2.SECURE_ONLY), secure
    for i in ('sysram', 'bkpsram', 'sram1', 'retram'):
        assert mem[i].container == f'{i}-bus', mem[i]
    # U402: the FDCAN message RAM (pinned catalogue DTB member
    # stm32mp157c-dk2.dtb: shared base 0x44011000, boundary 0x2800,
    # bosch,mram-cfg slices 0x0/0x1400) is one RAM in the TT_FDCAN view,
    # at its offset from the gate base (0x4400E000 with the FDCAN1 block,
    # else the RAM's own base)
    fd = mem['fdcan_mram']
    assert (fd.kind, fd.size, fd.container) == \
        ('ram', 0x2800, 'tt_fdcan-bus'), fd
    gbase = devs['tt_fdcan-gate'].mmio[0].base
    assert gbase == (0x4400_E000 if 'fdcan1' in devs else 0x4401_1000)
    assert gbase + fd.base == 0x4401_1000, (gbase, fd)
    assert 'usart2-gate' in gates
    for i in ('bkpsram-port', 'sram1-port'):
        assert i in ports, i
    assert (devs['usart2'].mmio[0].base,
            devs['usart2'].mmio[0].container) == (0, 'usart2-bus')
    assert (devs['tamp'].mmio[0].base, devs['tamp'].mmio[0].container) \
        == (0x5C00A000, None)
    assert (devs['bsec'].mmio[0].base, devs['bsec'].mmio[0].container) \
        == (0x5C005000, None)
    # the DDR repeats over the 1 GiB window, behind the TZC only
    assert mem['ddr'].size == 512 << 20
    assert (mem['ddr'].container, mem['ddr'].base) == ('ddr-window', 0)
    assert (mem['ddr-window'].container, mem['ddr-window'].size) == \
        ('ddr-bus', 1 << 30)
    assert mem['ddr.alias1'].base == 0x2000_0000 and \
        mem['ddr.alias1'].alias_of == 'ddr' and \
        mem['ddr.alias1'].container == 'ddr-window'
    # every override is reported with its reason
    entries = [(e.op, e.path) for e in plan.report.entries]
    assert ('merge', 'ddrctrl.registers.DDRCTRL_STAT') in entries
    assert ('merge', 'memory.rom') in entries
    for path in ('memory.sysram', 'memory.bkpsram', 'memory.sram1',
                 'memory.fdcan_mram', 'usart2', 'i2c4'):
        assert ('merge', path) in entries, path
    for path in ('tamp', 'bsec'):
        assert ('merge', path) not in entries, path
    assert all(e.reason.startswith(('D74', 'G7', 'G11'))
               for e in plan.report.entries)

    def r(dev, name):
        return next(x for x in devs[dev].registers.registers
                    if x.name == name)

    assert (r('ddrctrl', 'DDRCTRL_STAT').reset,
            r('ddrctrl', 'DDRCTRL_DBGCAM').reset,
            r('ddrctrl', 'DDRCTRL_SWSTAT').reset,
            r('ddrphyc', 'DDRPHYC_PGSR').reset,
            r('ddrphyc', 'DDRPHYC_ZQ0SR0').reset,
            r('syscfg', 'SYSCFG_CMPCR').reset & 0x100) == \
        (1, 0x3600_0000, 1, 1, 0x8000_014A, 0x100)
    assert r('ddrctrl', 'DDRCTRL_STAT').access is Access.RO
    # the hooks bind and behave on the final IR
    assert {b.hook.id for b in plan.hooks} == \
        {'pwr_cr2_rdy', 'pwr_cr3_rdy'}
    pwr = RegisterDispatcher(m, 'pwr')
    cr3 = r('pwr', 'PWR_CR3').offset
    assert pwr.read(cr3, 4).value == 0xF000_0000
    pwr.write(cr3, 1 << 24, 4)
    assert pwr.read(cr3, 4).value == 0x0500_0000
    # RCC from the SVD table
    rcc = Rcc(**devs['rcc'].python.init)
    ocen = r('rcc', 'RCC_OCENSETR').offset
    ocrdy = r('rcc', 'RCC_OCRDYR').offset
    rcc.write(0, ocen, 1 << 8, 4, None)
    assert rcc.read(0, ocrdy, 4, None) & (1 << 8)
    assert rcc.read(0, r('rcc', 'RCC_MPCKSELR').offset, 4, None) >> 31
    # U393: the RCC rtc_ck output drives the RTC's rtc_ck input; the
    # RTC follows it (no fixed rtcclk_hz)
    # U454: and the SDMMC kernel clock gates the SVD has (none in the
    # synthetic SVD), sdmmc1_k driving SDMMC1's kclk
    gates = {'sdmmc1_k', 'sdmmc2_k'} if strict_gates else set()
    # U472: the oscillator and TIM15 clocks the SVD RCC block yields
    if strict_gates:
        gates |= {'hsi_ck', 'csi_ck', 'tim15_k'}
        # U481: the LPTIM kernel clocks
        gates |= {f'lptim{n}_k' for n in range(1, 6)}
    assert dict(devs['rcc'].clock_out) == {
        'rtc_ck': 'rtc_ck', **{g: g for g in gates}}, devs['rcc'].clock_out
    if 'sdmmc1' in devs:
        ref = devs['sdmmc1'].clock_in['kclk']
        assert (ref.device, ref.output) == ('rcc', 'sdmmc1_k'), ref
    if strict_gates:
        ahb6 = r('rcc', 'RCC_MP_AHB6ENSETR').offset
        assert ahb6 == 0x218, hex(ahb6)
        assert (rcc.kernel_hz('sdmmc1_k'), rcc.kernel_hz('sdmmc2_k')) == \
            (0, 0)
        rcc.write(0, ahb6, 1 << 16, 4, None)
        assert (rcc.kernel_hz('sdmmc1_k'), rcc.kernel_hz('sdmmc2_k')) == \
            (64_000_000, 0)
        rcc.write(0, r('rcc', 'RCC_MP_AHB6ENCLRR').offset, 1 << 16, 4, None)
        assert rcc.kernel_hz('sdmmc1_k') == 0
    if 'rtc' in devs:
        ref = devs['rtc'].clock_in['rtc_ck']
        assert (ref.device, ref.output, ref.clock) == \
            ('rcc', 'rtc_ck', None)
        assert devs['rtc'].python.init['rtcclk_hz'] is None
    bdcr = r('rcc', 'RCC_BDCR').offset
    rcc.write(0, bdcr, 0x21 | 1 << 16 | 1 << 20, 4, None)
    assert rcc.rtc_hz == 32_768
    assert devs['dbgmcu'].registers.registers[0].reset == dk2.DBGMCU_IDC
    # boot images are W5 placeholders: nothing is loaded yet
    assert [slot for slot, _what in dk2.BOOT_PLACEHOLDERS] == \
        ['rom_stub', 'fsbl', 'fip']
    assert m.boot is None and not m.firmware


def test_machine_prepare_synthetic():
    """machine_ir prepares over the synthetic SVD (pure Python)."""
    check_plan(synth.svd(), strict_gates=False)


def test_machine_prepare():
    """machine_ir prepares over the pinned ST SVD (pure Python)."""
    check_plan(svd())


test_machine_prepare.svd = True


# The machine, built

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
b = IRBuilder(dk2.machine_ir(svd, strict_gates=strict), warn=None)
out = {}


S, NS = Attrs(secure=True), Attrs(secure=False)


def rd(v, a, attrs=None):
    try:
        return int.from_bytes(v.read(a, 4, attrs=attrs), 'little')
    except Exception as e:  # pylint: disable=broad-except
        return type(e).__name__


def wr(v, a, x, attrs=None):
    v.write(a, x.to_bytes(4, 'little'), attrs=attrs)


with Machine.local('arm', b, **b.local_options()) as m:
    c = b.result
    s, ns = c.views['secure'], c.views['nonsecure']
    out['cpus'] = [cpu.path for cpu in m.cpus]
    out['secure'] = {n: [rd(s, a, S), rd(ns, a, NS)] for n, a in (
        ('rom', 0), ('sysram', 0x2FFC0000), ('bkpsram', 0x54000000),
        ('tamp', 0x5C00A000), ('bsec', 0x5C005000),
        ('sram1', 0x30000000), ('usart2', 0x4000E000),
        ('fdcan_mram', 0x44011000))}
    # U402: the FDCAN message RAM behind the TT_FDCAN gate (DECPROT 62,
    # open at reset): written by the secure world, read by both, both
    # ends of the RAM (0x44011000, 0x440137FC); past its end, in the
    # gate's padding (0x44013800), nothing answers
    wr(s, 0x44011000, 0xCA11_0000, S)
    wr(s, 0x440137FC, 0xCA11_27FC, S)
    out['mram'] = [rd(ns, 0x44011000, NS), rd(ns, 0x440137FC, NS),
                   rd(s, 0x44013800, S)]
    # the DDR behind the TZC-400: gate keeper closed at reset (DECERR),
    # then the TF-A early setup: region 0 secure RW, filters open
    out['ddr_closed'] = [rd(s, 0xC0000000, S), rd(ns, 0xC0000000, NS)]
    out['tzc_ns_reg'] = rd(ns, 0x5C006008, NS)
    wr(s, 0x5C006110, 0xC0000003, S)
    wr(s, 0x5C006008, 3, S)
    out['tzc_gk'] = rd(s, 0x5C006008, S)
    wr(s, 0xC0000000, 0xCAFEF00D, S)
    # a refused access reads zero with OKAY (ACTION 0), then, with
    # TF-A's ACTION ERR, fails with a DECERR
    out['ddr_alias'] = [rd(s, 0xE0000000, S), rd(ns, 0xC0000000, NS)]
    wr(s, 0x5C006004, 1, S)
    out['ddr_alias'].append(rd(ns, 0xC0000000, NS))
    # DDRCTRL/DDRPHYC are secure at reset (ETZPC DECPROT, U380)
    out['ready'] = [rd(s, 0x5A003004, S), rd(s, 0x5A003308, S),
                    rd(s, 0x5A003324, S), rd(s, 0x5A00400C, S),
                    rd(s, 0x5A004188, S), rd(ns, dk2.DBGMCU_BASE)]
    wr(ns, 0x50000000 + 0xC, 1 << 8)
    out['hserdy'] = rd(ns, 0x50000808) >> 8 & 1
    wr(ns, 0x50000000 + 0x10, 1 << 8)
    out['hserdy_off'] = rd(ns, 0x50000808) >> 8 & 1
    # U393: RCC rtc_ck -> RTC rtc_ck, a qdev clock between the two
    rtc = c.devices.get('rtc')
    if rtc is not None:
        clk = rtc.clock_in('rtc_ck')
        out['rtc_ck'] = [clk.hz, rtc.peripheral.rtcclk_hz]
        wr(ns, 0x50000140, 0x21)
        wr(ns, 0x50000140, 0x21 | 1 << 16 | 1 << 20)
        out['rtc_ck'] += [clk.hz, rtc.peripheral.rtcclk_hz]
        m.reset()                           # VSW domain: kept
        out['rtc_ck'] += [clk.hz, rtc.peripheral.rtcclk_hz]
        wr(ns, 0x50000140, 0x21 | 1 << 16)  # RTCCKEN off
        out['rtc_ck'] += [clk.hz, rtc.peripheral.rtcclk_hz]
    # U461: the realized I2C4 controller, its 'i2c' bus and the STPMIC1
    # on it at 0x33
    i2c4, pmic = c.devices['i2c4'], c.devices[dk2.PMIC_ID]
    bus = i2c4.bus(dk2.I2C_BUS)
    out['i2c'] = [i2c4.type, i2c4.path, pmic.type, pmic.path,
                  pmic.props['address'], pmic.realized, bus.type,
                  [d.path for d in bus.devices]]
    # DECPROT 5 (I2C4) is secure at reset: a non-secure access is refused
    # by the I2C4 gate; then, in the secure world, the STPMIC1's
    # VERSION_SR (0x06) through the controller: a 1-byte write of the
    # register pointer, a repeated-start 1-byte read, STOP
    # (tests/qtest/stm32-i2c-test.c pmic_read_reg_repeated)
    I2C = 0x5C002000
    out['i2c_ns'] = rd(ns, I2C + 0x18, NS)

    def isr_wait(mask):
        for _ in range(1000):
            isr = rd(s, I2C + 0x18, S)
            if isr & mask:
                return isr & mask
        return isr

    wr(s, I2C + 0x0, 1, S)                     # CR1.PE
    wr(s, I2C + 0x1C, 0x338, S)                # ICR: clear the flags
    cr2 = 0x33 << 1 | 1 << 16                  # SADD 0x33, NBYTES 1
    wr(s, I2C + 0x4, cr2, S)
    wr(s, I2C + 0x4, cr2 | 1 << 13, S)         # START
    steps = [isr_wait(1 << 1)]                 # TXIS
    # TXDR: VERSION_SR, a byte write (the model takes TXDR/RXDR byte
    # accesses only, as TF-A and Linux make)
    s.write(I2C + 0x28, b'\x06', attrs=S)
    steps.append(isr_wait(1 << 6))             # TC
    wr(s, I2C + 0x4, cr2 | 1 << 10 | 1 << 13, S)  # RD_WRN, START
    steps.append(isr_wait(1 << 2))             # RXNE
    version = s.read(I2C + 0x24, 1, attrs=S)[0]  # RXDR, a byte read
    steps.append(isr_wait(1 << 6))             # TC
    wr(s, I2C + 0x4, rd(s, I2C + 0x4, S) | 1 << 14, S)  # STOP
    steps.append(isr_wait(1 << 5))             # STOPF
    wr(s, I2C + 0x1C, 1 << 5, S)
    nack = rd(s, I2C + 0x18, S) & 1 << 4
    out['pmic_version'] = [version, steps, nack]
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
    out = json.loads(proc.stdout.splitlines()[-1])
    assert out['cpus'] == ['/machine/cpu[0]', '/machine/cpu[1]'], out
    sec = out['secure']
    # G11 (narrowed): the ROM is secure-only; the non-secure world gets a
    # bus error, as from SYSRAM and BKPSRAM, secure at reset (U380)
    for name in ('rom', 'sysram', 'bkpsram'):
        assert isinstance(sec[name][0], int), sec
        assert sec[name][1] == 'MemoryAccessError', sec
    # TAMP, BSEC (no DECPROT index), SRAM1 and USART2 (behind ETZPC
    # gates open at reset, DECPROT 0b11, U383): both worlds
    for name in ('tamp', 'bsec', 'sram1', 'usart2', 'fdcan_mram'):
        assert all(isinstance(v, int) for v in sec[name]), (name, sec)
    assert out['mram'] == [0xCA11_0000, 0xCA11_27FC, 'MemoryAccessError'], \
        out['mram']
    assert sec['tamp'] == [0xFFFF_0000] * 2, sec   # TAMP_CR1 SVD reset
    # the DDR only through the TZC-400: DECERR while its gate keeper is
    # closed; its registers secure-only; region 0 secure only
    assert out['ddr_closed'] == ['MemoryAccessError'] * 2, out
    assert out['tzc_ns_reg'] == 'MemoryAccessError', out
    assert out['ddr_alias'] == [0xCAFEF00D, 0, 'MemoryAccessError'], out
    assert out['ready'] == [1, 0x3600_0000, 1, 1, 0x8000_014A,
                            dk2.DBGMCU_IDC], out
    assert (out['hserdy'], out['hserdy_off']) == (1, 0), out
    assert out['tzc_gk'] == 0x30003, out
    if source != 'synthetic':
        assert out['rtc_ck'] == [0, 0, 32768, 32768, 32768, 32768,
                                 0, 0], out
    # U461: the DK2 has the STPMIC1 on I2C4 at 0x33, and its VERSION_SR
    # reads 0x21 through the controller (secure; DECPROT 5 refuses the
    # non-secure world at reset)
    assert out['i2c'] == [
        'stm32-i2c-v2', '/machine/i2c4', 'stpmic1', '/machine/i2c4-stpmic1',
        0x33, True, 'i2c-bus', ['/machine/i2c4-stpmic1']], out['i2c']
    assert out['i2c_ns'] == 'MemoryAccessError', out['i2c_ns']
    assert out['pmic_version'] == [
        0x21, [1 << 1, 1 << 6, 1 << 2, 1 << 6, 1 << 5], 0], \
        out['pmic_version']


def test_machine_build_synthetic():
    """The DK2 IR over the synthetic SVD, lowered in a child."""
    run_build('synthetic')


test_machine_build_synthetic.machine = True


def test_machine_build():
    """The DK2 IR over the pinned ST SVD, lowered in a child."""
    run_build(os.environ.get(SVD_ENV, ''))


test_machine_build.machine = True
test_machine_build.svd = True


# U384: the TZC-400 illegal-access interrupt on the DK2 machine's GIC.
# A32 program at ROM address 0 (assembled for cortex-a7): CPU1 spins;
# CPU0 clears INT_STATUS, opens filter 0's gate keeper, selects
# ACTION INT, reads GICD_ISPENDR1 bit TZC_IRQ before the denied DDR
# read, after it (pending, INT_STATUS 1) and after INT_CLEAR; results
# [pending before, pending after, INT_STATUS, pending after clear,
# done] land in SYSRAM.  The parent polls the result over QMP/HMP and
# then quits the child.  GICD is read by the guest because the
# main-thread read of a 2-CPU GIC has no current_cpu (``qemu:U407``).
TZC_IRQ_RESULT = 0x2FFC_0100
TZC_IRQ_DONE = 0x600d
TZC_IRQ_PROGRAM = struct.pack(
    '<35I',
    0xee100fb0,  # mrc p15, 0, r0, c0, c0, 5 (MPIDR)
    0xe20010ff,  # and r1, r0, #0xff
    0xe3510000,  # cmp r1, #0
    0x1a00001d,  # bne hang (0x88)
    0xe3061000,  # movw r1, #0x6000
    0xe3451c00,  # movt r1, #0x5c00 (TZC_BASE)
    0xe3a03003,  # mov r3, #3
    0xe5813014,  # str r3, [r1, #0x14] (INT_CLEAR)
    0xe3a03001,  # mov r3, #1
    0xe5813008,  # str r3, [r1, #0x08] (GATE_KEEPER)
    0xe3a03002,  # mov r3, #2
    0xe5813004,  # str r3, [r1, #0x04] (ACTION INT)
    0xe3012204,  # movw r2, #0x1204
    0xe34a2002,  # movt r2, #0xa002 (GICD_ISPENDR1)
    0xe5923000,  # ldr r3, [r2]
    0xe2033010,  # and r3, r3, #0x10
    0xe3004100,  # movw r4, #0x0100
    0xe3424ffc,  # movt r4, #0x2ffc (SYSRAM + 0x100)
    0xe5843000,  # str r3, [r4]
    0xe3005000,  # movw r5, #0
    0xe34c5000,  # movt r5, #0xc000 (DDR_BASE)
    0xe5956000,  # ldr r6, [r5] (denied: RAZ + tzcint)
    0xe5923000,  # ldr r3, [r2]
    0xe2033010,  # and r3, r3, #0x10
    0xe5843004,  # str r3, [r4, #4]
    0xe5913010,  # ldr r3, [r1, #0x10] (INT_STATUS)
    0xe5843008,  # str r3, [r4, #8]
    0xe3a03001,  # mov r3, #1
    0xe5813014,  # str r3, [r1, #0x14]
    0xe5923000,  # ldr r3, [r2]
    0xe2033010,  # and r3, r3, #0x10
    0xe584300c,  # str r3, [r4, #12]
    0xe306300d,  # movw r3, #0x600d
    0xe5843010,  # str r3, [r4, #16]
    0xeafffffe)  # b .


def _tzc_irq_build(m, source='synthetic'):
    """Spawned child build: lower the DK2 IR, load the A32 program."""
    if source == 'synthetic':
        svd_imp = synth.svd()
        strict = False
    else:
        svd_imp = dk2.load_svd(local=source or None)
        strict = True
    b = IRBuilder(dk2.machine_ir(svd_imp, strict_gates=strict), warn=None)
    b(m)
    # the boot ROM is read-only to the guest; load it as boot_handoff
    # does, with a debug view write
    b.result.views['secure'].write(
        0, TZC_IRQ_PROGRAM, attrs=Attrs(secure=True, debug=True))


def _tzc_irq_child(source):
    # pylint: disable=import-outside-toplevel
    import pyqemu.board as board
    target = MODULE.split('_qemu_', 1)[-1]
    with board.Machine.spawn(
            target, 'test_stm32mp157c_dk2:_tzc_irq_build', cpus=2,
            pythonpath=[PKGDIR, SRCROOT, TESTS],
            build_args={'source': source}) as p:
        deadline = time.monotonic() + 60
        while True:
            out = p.qmp('human-monitor-command',
                        **{'command-line': f'xp /5wx {TZC_IRQ_RESULT:#x}'})
            words = [int(x, 16)
                     for x in re.findall(r'0x([0-9a-fA-F]+)', out)]
            assert len(words) == 5, out
            if words[4] == TZC_IRQ_DONE:
                break
            assert time.monotonic() < deadline, out
            time.sleep(0.05)
    assert p.exitcode == 0, p.output
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    return words


def test_machine_tzc_irq_synthetic():
    """U384: TZC ACTION INT -> tzcint -> GIC SPI 4 (synthetic SVD)."""
    words = _tzc_irq_child('synthetic')
    assert words == [0, 1 << dk2.TZC_IRQ, 1, 0, TZC_IRQ_DONE], words


test_machine_tzc_irq_synthetic.machine = True


def test_machine_tzc_irq():
    """U384: TZC ACTION INT -> tzcint -> GIC SPI 4 (pinned ST SVD)."""
    words = _tzc_irq_child(os.environ.get(SVD_ENV, ''))
    assert words == [0, 1 << dk2.TZC_IRQ, 1, 0, TZC_IRQ_DONE], words


test_machine_tzc_irq.machine = True
test_machine_tzc_irq.svd = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        reason = None
        if getattr(fn, 'machine', False):
            reason = _skip_machine()
        if reason is None and getattr(fn, 'svd', False) and svd() is None:
            reason = 'the pinned STM32MP157 SVD is not available locally'
        if reason:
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
