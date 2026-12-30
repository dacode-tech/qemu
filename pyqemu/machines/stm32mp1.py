# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp1: STM32MP15x pieces of the L3 machine files
(E11 W4, U368; D62, D74, G7).

Behaviour follows RM0436 and the user's private STM32MP1 models (D62);
no third-party code is copied.  Pure Python: importing this module
imports no extension and no QEMU code, and it has no module level
mutable state (D1): every table here is immutable, and run-time state
lives in an `Rcc` instance or in a register hook's own ``ctx.state``.

Register hook (``svd_stub`` blocks, OC6-B, ``qemu:U266``)
---------------------------------------------------------

`mirror_ready` is a runtime ``after`` hook on one register whose ready
bits follow enable bits of the same register (PWR ``CR2``/``CR3``, the
TZC-400 ``GATE_KEEPER``): its ``config["pairs"]`` is
``"ON:RDY[,ON:RDY...]"`` (bit numbers); after every access the RDY bit
equals the ON bit, so a written value is stored with its ready bits and
a read returns them.  It touches only its arguments.

RCC (``impl="python"``, user decision 2026-12-25)
-------------------------------------------------

U266 hooks cannot express RCC: a hook has its own state only and cannot
read or write another register, while the RCC set/clear register pairs
read one state, and an oscillator's ready bit (``RCC_OCRDYR``) follows
its enable bit in another register (``RCC_OCENSETR``).  `Rcc` is
therefore a Python peripheral (one 4 KiB region, 8- to 32-bit
accesses, little-endian) whose register table comes from the SVD at
construction (`rcc_init`, D3 SVD reset values) and whose rules are:

- every register of the table stores its SVD reset value at reset and
  keeps its read-only bits (the SVD field access) on a write;
- a set/clear pair (``xxxSETR`` with an ``xxxCLRR`` of the same name,
  e.g. ``RCC_MP_APB1ENSETR``/``RCC_MP_APB1ENCLRR``) is one state: a
  write of 1s to the set register sets those bits, to the clear
  register clears them, 0s change nothing, and both read the state;
- a reset-status register ``*_RSTSCLRR`` without a set partner is
  write-1-to-clear (with one, ``RCC_MP_RSTSSETR``, it is a pair);
- a ready bit follows its enable bit (`RCC_READY`): HSI/CSI/HSE in
  ``RCC_OCRDYR`` follow ``RCC_OCENSETR``, PLL1-4 ``PLLxRDY`` their
  ``PLLON``, LSE and LSI their ``ON`` bit; `RCC_ALWAYS_READY` bits
  (HSI divider, MPU and AXI clock switch) read 1; the bit-31 ready bits
  of the clock-switch and divider registers are read-only with SVD
  reset value 1, so they read 1 without a rule;
- an offset outside the table reads 0 and ignores the write (D3
  warn-not-fault; a callback cannot log through QEMU).

The peripheral is not migratable (D4, as every Python peripheral) and
drives no IRQ.  A write to ``RCC_MP_GRSTCSETR`` (MPU system reset) is
stored, not acted on.

The RTC clock (``qemu:U393``, user decision 2026-12-25)
-------------------------------------------------------

`Rcc` drives the RTC kernel clock ``rtc_ck`` (RM0436 "RTC clock",
``RCC_BDCR``/``RCC_RTCDIVR``) on its clock output ``rtc_ck``
(``CLOCK_OUTPUTS``, a qdev clock, `pyqemu.peripheral` U393), which the
machine connects to the RTC's ``rtc_ck`` clock input: the RTC consumes
a frequency (0 Hz: gated), it never reads RCC state.  The frequency
follows every write and reset:

- ``RCC_BDCR.RTCCKEN`` (bit 20) 0, or ``VSWRST`` (bit 31) 1: 0 Hz;
- ``RTCSRC[1:0]`` (bits 17:16): 0 no clock (0 Hz), 1 LSE (``lse_hz``,
  32768 Hz on the DK2) while ``RCC_BDCR.LSEON``, 2 LSI (``lsi_hz``,
  32 kHz typical) while ``RCC_RDLSICR.LSION``, 3 HSE (``hse_hz``,
  24 MHz on the DK2) divided by ``RCC_RTCDIVR.RTCDIV + 1`` (1 to 64)
  while ``RCC_OCENSETR.HSEON``; a source whose oscillator is off
  gives 0 Hz.  The rate is whole Hz (an HSE division that is not
  whole is truncated, below 1 Hz).

``RTCSRC`` is write-once in RM0436 ("once the RTC clock source has been
selected, it cannot be changed anymore unless the VSW domain is reset"),
while ST's SVD v1.7 marks it read-only.  The SVD is kept as it is (D76
provenance): the `RCC_WRITE_ONCE` rule of this model, not an SVD
override, makes it writable while it reads 0 (no source selected yet)
and keeps a non-zero selection until a VSW domain reset; a write of the
same register that keeps it 0 (e.g. TF-A setting ``LSEON`` first) does
not consume the selection.  The LSE failure path (``LSECSSD``) that also
allows a change is not modelled (``LSECSSD`` stays 0).

``RCC_BDCR`` is in the VSW (backup) domain (`RCC_BACKUP`): a system
reset (`Rcc.reset`) keeps it, so a running RTC keeps its clock over a
reset as the RTC keeps its calendar; `Rcc.backup_reset` (and the guest
setting ``VSWRST``, which holds the register at its reset value until
cleared) restores its reset value 0x20 (``RTCSRC=0``, ``RTCCKEN=0``:
the RTC clock is off until the firmware programs ``RCC_BDCR``).  A
board without that firmware passes the value as `Rcc` ``preset`` (the
DK2 direct boot's construction hook): it is the register's value at
construction, kept by system resets like a firmware write.  The
other registers, ``RCC_RTCDIVR``, ``RCC_RDLSICR`` and ``RCC_OCENSETR``
included, take their SVD reset values at a system reset.  Not
modelled: the PWR ``DBP`` write protection of ``RCC_BDCR``, the RCC
TrustZone (``RCC_TZCR``) and the VSW domain reset of the RTC and TAMP
themselves by ``VSWRST`` (their `backup_reset` is separate).

Kernel clock gates (``qemu:U454``, 2026-12-29)
----------------------------------------------

`Rcc` drives the kernel clocks of `RCC_KERNEL_GATES` on clock outputs of
the same names (``CLOCK_OUTPUTS``): ``sdmmc1_k`` and ``sdmmc2_k``, which
the SoC connects to the C SDMMC hosts' ``kclk`` input.  Each is a pure
enable gate (RM0436 "RCC", ST SVD v1.7 RCC block): ``RCC_MP_AHB6ENSETR``
(0x218, set/clear pair with ``RCC_MP_AHB6ENCLRR`` 0x21C) ``SDMMC1EN``
bit 16 / ``SDMMC2EN`` bit 17 set gives ``hsi_hz`` (the HSI, 64 MHz),
clear gives 0 Hz.  The rate is the reset source selection
(``RCC_SDMMC12CKSELR.SDMMC12SRC`` = 3, ``hsi_ker_ck``, SVD reset value
0x3; ``HSIDIV`` at its reset /1): the host model needs a running/stopped
clock, not its rate, so a later ``SDMMC12SRC``, ``HSIDIV`` or PLL write is
not followed.  The MCU's enables (``RCC_MC_AHB6ENSETR``) are not part of
the gate (the machine models the Cortex-A7 side), nor are the
low-power (``LPEN``) enables.  RM0436 ``SDMMCxEN`` gates both the
host's bus (AHB) clock and its kernel clock; only the kernel clock is
modelled, so a write to a gated host's registers still lands (only its
command and data path wait).  The UART and FDCAN kernel clocks are not
RCC outputs: the SoC keeps them fixed sources (``qemu:U457``).  SDMMC3
(``RCC_MP_AHB2ENSETR`` bit 16, ``SDMMC3SRC`` reset 0, ``hclk2``) has no
gate here.

Oscillator and timer clocks (``qemu:U472``, D88 1A)
---------------------------------------------------

`Rcc` drives three more clock outputs from its registers (RM0436 "RCC",
the field places checked against the SVD by `rcc_init`, `RCC_TREE`), so
that a timer can measure the internal oscillators as OP-TEE's HSI/CSI
calibration does (TIM15 input capture, `pyqemu.machines.
stm32mp1_peripherals.Tim`):

- ``hsi_ck``: ``hsi_hz`` (64 MHz) divided by 2^``RCC_HSICFGR.HSIDIV``
  while ``RCC_OCENSETR.HSION``; ``csi_ck``: ``csi_hz`` (4 MHz) while
  ``CSION``; 0 Hz while off.  ``HSITRIM``/``CSITRIM`` do not move the
  modelled oscillators (they run at their nominal rate).
- ``tim15_k``: the APB2 timer-group clock ``timg2_ck`` gated by
  ``RCC_MP_APB2ENSETR.TIM15EN`` (bit 2, `RCC_TIMER_GATES`).  ``timg2_ck``
  derives from the MCU subsystem clock: ``RCC_MSSCKSELR.MCUSSRC`` picks
  ``hsi_ck``, ``hse_ck`` (``hse_hz`` while ``HSEON``), ``csi_ck`` or
  PLL3's P output; ``mlahb_ck`` is that divided by 2^``RCC_MCUDIVR.
  MCUDIV`` (at most 512), ``pclk2`` ``mlahb_ck`` divided by 2^``RCC_
  APB2DIVR.APB2DIV`` (at most 16); with ``RCC_TIMG2PRER.TIMG2PRE`` 0
  ``timg2_ck`` is ``mlahb_ck`` while ``APB2DIV`` divides by 1 or 2, else
  2 x ``pclk2``; with 1, ``mlahb_ck`` up to a division by 4, else
  4 x ``pclk2`` (RM0436 ``RCC_TIMG2PRER``).  PLL3 runs while
  ``RCC_PLL3CR.PLLON``, its P output while ``DIVPEN``: VCO = ref x
  (``DIVN`` + 1 + ``FRACV``/8192, the fraction while ``RCC_PLL3FRACR.
  FRACLE``) / (``DIVM3`` + 1), ref ``hsi_ck``/``hse_ck``/``csi_ck`` per
  ``RCC_RCK3SELR.PLL3SRC`` (3: none), P = VCO / (``DIVP`` + 1), in whole
  Hz with OP-TEE's integer order (``stm32mp1_read_pll_freq``).  The
  DK2's TF-A programs PLL3 to 417.76 MHz, P /2, ``MCUDIV`` /1, ``APB2DIV``
  /2: ``tim15_k`` is 208.88 MHz.

A block without the `RCC_TREE` registers (a synthetic subset) leaves the
three outputs stopped.

Low-power timer clocks (``qemu:U481``)
--------------------------------------

`Rcc` drives the LPTIM kernel clocks of `RCC_LPTIM_GATES` on clock
outputs ``lptim1_k`` .. ``lptim5_k``, which the SoC connects to the
`pyqemu.machines.stm32mp1_peripherals.Lptim` ``ker_ck`` inputs.  Each is
its enable bit (``RCC_MP_APB1ENSETR.LPTIM1EN`` bit 9,
``RCC_MP_APB3ENSETR.LPTIM2EN``..``LPTIM5EN`` bits 0-3; set/clear
pairs) gating the source its selection field picks
(``RCC_LPTIM1CKSELR.LPTIM1SRC``, ``RCC_LPTIM23CKSELR.LPTIM23SRC``,
``RCC_LPTIM45CKSELR.LPTIM45SRC``, bits 2:0): 3 the LSE (``lse_hz``)
while ``RCC_BDCR.LSEON``, 4 the LSI (``lsi_hz``) while
``RCC_RDLSICR.LSION`` (RM0436; the same values in the three fields).
The bus-clock, PLL and ``ck_per`` sources (0-2, 5) are not modelled
and give 0 Hz (a stopped LPTIM), as does a block without the ``rtc``
record.  The MCU's enables and the low-power (``LPEN``) enables are not
part of the gate.

Guest system reset (``qemu:U472``, D88 2A)
------------------------------------------

A write of 1 to ``RCC_MP_GRSTCSETR.MPSYSRST`` (bit 0) requests a reset
of the whole machine (`pyqemu.peripheral.PeripheralHandle.
request_system_reset`, ``qemu_system_reset_request`` with the guest
cause); writing 0 has no effect and the register reads 0 (RM0436:
the bits generate resets, they hold no state).  The machine reset then
resets every device; the reset that follows the request keeps
``RCC_MP_RSTSSETR``/``RCC_MP_RSTSCLRR`` (the reset flags are not
cleared by a system reset) and sets ``MPSYSRSTF`` (bit 6), so the
firmware sees why it restarted; any other reset (power-on, a host
reset) restores the flags' reset value.  ``MCURST`` (the Cortex-M4)
and ``MPUP0RST``/``MPUP1RST`` (one Cortex-A7 core) are not modelled:
writing them has no effect.
"""

import re
from collections.abc import Mapping

from ..ir import Access, Register, RegisterBlock, SchemaError
from ..peripheral import AccessSize, MMIORegion, Peripheral

__all__ = ('mirror_ready', 'Rcc', 'RCC_SIZE', 'RCC_READY',
           'RCC_ALWAYS_READY', 'RCC_WRITE_ONCE', 'RCC_BACKUP', 'RCC_RTC',
           'RCC_KERNEL_GATES', 'RCC_TREE', 'RCC_TIMER_GATES', 'RCC_SYSRST',
           'RCC_OSC_CLOCKS', 'RCC_LPTIM_GATES', 'RCC_LPTIM_LSE',
           'RCC_LPTIM_LSI', 'HSE_HZ', 'HSI_HZ', 'CSI_HZ', 'LSE_HZ',
           'LSI_HZ', 'rcc_init')

RCC_SIZE = 0x1000
_U32 = 0xffff_ffff

#: (enable register, enable field, ready register, ready field)
RCC_READY = (
    ('RCC_OCENSETR', 'HSION', 'RCC_OCRDYR', 'HSIRDY'),
    ('RCC_OCENSETR', 'CSION', 'RCC_OCRDYR', 'CSIRDY'),
    ('RCC_OCENSETR', 'HSEON', 'RCC_OCRDYR', 'HSERDY'),
    ('RCC_PLL1CR', 'PLLON', 'RCC_PLL1CR', 'PLL1RDY'),
    ('RCC_PLL2CR', 'PLLON', 'RCC_PLL2CR', 'PLL2RDY'),
    ('RCC_PLL3CR', 'PLLON', 'RCC_PLL3CR', 'PLL3RDY'),
    ('RCC_PLL4CR', 'PLLON', 'RCC_PLL4CR', 'PLL4RDY'),
    ('RCC_BDCR', 'LSEON', 'RCC_BDCR', 'LSERDY'),
    ('RCC_RDLSICR', 'LSION', 'RCC_RDLSICR', 'LSIRDY'),
)

#: (register, fields that always read 1)
RCC_ALWAYS_READY = (
    ('RCC_OCRDYR', ('HSIDIVRDY', 'MPUCKRDY', 'AXICKRDY')),
)

#: (register, field) written once per VSW domain reset (RM0436; the SVD
#: v1.7 says read-only): writable while the field reads 0 (module doc)
RCC_WRITE_ONCE = (
    ('RCC_BDCR', 'RTCSRC'),
)

#: registers of the VSW (backup) domain, kept by a system reset
RCC_BACKUP = ('RCC_BDCR',)

#: the fields of the rtc_ck rule (module doc): (name, register, field,
#: lsb, width) as RM0436 places them; `rcc_init` checks them against
#: the SVD block
RCC_RTC = (
    ('lseon', 'RCC_BDCR', 'LSEON', 0, 1),
    ('rtcsrc', 'RCC_BDCR', 'RTCSRC', 16, 2),
    ('rtccken', 'RCC_BDCR', 'RTCCKEN', 20, 1),
    ('vswrst', 'RCC_BDCR', 'VSWRST', 31, 1),
    ('rtcdiv', 'RCC_RTCDIVR', 'RTCDIV', 0, 6),
    ('hseon', 'RCC_OCENSETR', 'HSEON', 8, 1),
    ('lsion', 'RCC_RDLSICR', 'LSION', 0, 1),
)

#: the kernel clock gates (module doc, U454): (clock output name,
#: enable register, enable field, lsb) as RM0436 places them; each
#: output runs at ``hsi_hz`` while its bit is set; `rcc_init` checks them
#: against the SVD block and leaves out those it lacks
RCC_KERNEL_GATES = (
    ('sdmmc1_k', 'RCC_MP_AHB6ENSETR', 'SDMMC1EN', 16),
    ('sdmmc2_k', 'RCC_MP_AHB6ENSETR', 'SDMMC2EN', 17),
)

#: the registers and fields of the oscillator and timer clocks (module
#: doc, U472): (register, ((field, lsb, width), ...)) as RM0436 places
#: them, in the order of the ``tree`` init record; `rcc_init` checks
#: them against the SVD block
RCC_TREE = (
    ('RCC_OCENSETR', (('HSION', 0, 1), ('CSION', 4, 1), ('HSEON', 8, 1))),
    ('RCC_HSICFGR', (('HSIDIV', 0, 2),)),
    ('RCC_MSSCKSELR', (('MCUSSRC', 0, 2),)),
    ('RCC_RCK3SELR', (('PLL3SRC', 0, 2),)),
    ('RCC_PLL3CR', (('PLLON', 0, 1), ('DIVPEN', 4, 1))),
    ('RCC_PLL3CFGR1', (('DIVN', 0, 9), ('DIVM3', 16, 6))),
    ('RCC_PLL3CFGR2', (('DIVP', 0, 7),)),
    ('RCC_PLL3FRACR', (('FRACV', 3, 13), ('FRACLE', 16, 1))),
    ('RCC_MCUDIVR', (('MCUDIV', 0, 4),)),
    ('RCC_APB2DIVR', (('APB2DIV', 0, 3),)),
    ('RCC_TIMG2PRER', (('TIMG2PRE', 0, 1),)),
)

#: the oscillator clock outputs (module doc, U472)
RCC_OSC_CLOCKS = ('hsi_ck', 'csi_ck')

#: the timer kernel clock gates (module doc, U472): (clock output name,
#: enable register, enable field, lsb); each output runs at timg2_ck
#: while its bit is set
RCC_TIMER_GATES = (
    ('tim15_k', 'RCC_MP_APB2ENSETR', 'TIM15EN', 2),
)

#: the low-power timer kernel clocks (module doc, U481): (clock output
#: name, enable register, enable field, lsb, source register, source
#: field); each source field is bits 2:0 of its register
RCC_LPTIM_GATES = (
    ('lptim1_k', 'RCC_MP_APB1ENSETR', 'LPTIM1EN', 9, 'RCC_LPTIM1CKSELR',
     'LPTIM1SRC'),
    ('lptim2_k', 'RCC_MP_APB3ENSETR', 'LPTIM2EN', 0, 'RCC_LPTIM23CKSELR',
     'LPTIM23SRC'),
    ('lptim3_k', 'RCC_MP_APB3ENSETR', 'LPTIM3EN', 1, 'RCC_LPTIM23CKSELR',
     'LPTIM23SRC'),
    ('lptim4_k', 'RCC_MP_APB3ENSETR', 'LPTIM4EN', 2, 'RCC_LPTIM45CKSELR',
     'LPTIM45SRC'),
    ('lptim5_k', 'RCC_MP_APB3ENSETR', 'LPTIM5EN', 3, 'RCC_LPTIM45CKSELR',
     'LPTIM45SRC'),
)
#: the source field values selecting the LSE and the LSI (the same in
#: the three LPTIM source registers, RM0436)
RCC_LPTIM_LSE, RCC_LPTIM_LSI = 3, 4

#: the guest system reset (module doc, U472): (register, field, lsb) of
#: the request bit and of the reset flag it leaves
RCC_SYSRST = (
    ('RCC_MP_GRSTCSETR', 'MPSYSRST', 0),
    ('RCC_MP_RSTSSETR', 'MPSYSRSTF', 6),
)

#: the STM32MP157C-DK2 oscillators: HSE 24 MHz crystal, LSE 32.768 kHz
#: crystal; LSI 32 kHz typical (RM0436/datasheet)
HSE_HZ = 24_000_000
#: the internal HSI oscillator, 64 MHz (RM0436)
HSI_HZ = 64_000_000
LSE_HZ = 32_768
LSI_HZ = 32_000
#: the internal CSI oscillator, 4 MHz (RM0436)
CSI_HZ = 4_000_000

_PAIRS = re.compile(r'[0-9]+:[0-9]+(,[0-9]+:[0-9]+)*\Z')


def _pairs(text: object, width: int, what: str) -> tuple:
    if not isinstance(text, str) or not _PAIRS.match(text):
        raise ValueError(f'{what}: expected "ON:RDY[,ON:RDY...]", got '
                         f'{text!r}')
    out = tuple(tuple(int(x) for x in p.split(':'))
                for p in text.split(','))
    if any(b >= width for p in out for b in p):
        raise ValueError(f'{what}: a bit beyond {width} bits in {text!r}')
    return out


def mirror_ready(ctx) -> int:
    """
    Runtime ``after`` hook: ``ctx.value`` with each RDY bit of
    ``ctx.config["pairs"]`` set to its ON bit (module doc).
    """
    value = ctx.value
    for on, rdy in _pairs(ctx.config.get('pairs'), ctx.register.width,
                          ctx.hook_id):
        if (value >> on) & 1:
            value |= 1 << rdy
        else:
            value &= ~(1 << rdy)
    return value


# The Rcc init strings: comma-separated records of unsigned hex numbers
# (digits only: no sign, prefix or separator; at most 8 digits) ("regs":
# OFF:RESET:WMASK, "setclr": SET:CLR, "w1c": OFF, "ready":
# SRC:SBIT:DST:DBIT, "once": OFF:MASK, "backup": OFF, "rtc":
# BDCR:RTCDIVR:OCENSETR:RDLSICR, the RCC_RTC registers' offsets;
# "preset": OFF:VALUE; "gates": I:OFF:BIT, I the RCC_KERNEL_GATES
# index; "tree": the 11 RCC_TREE register offsets in order; "timers":
# I:OFF:BIT, I the RCC_TIMER_GATES index; "sysrst": GRSTCSETR:RSTSSETR,
# the RCC_SYSRST register offsets).

_HEX = re.compile(r'[0-9a-f]{1,8}\Z')

def _records(text: object, arity: int, what: str) -> list:
    if not isinstance(text, str):
        raise TypeError(f'Rcc {what}: expected a str, got '
                        f'{type(text).__name__}')
    if not text:
        return []
    out = []
    for rec in text.split(','):
        parts = rec.split(':')
        if len(parts) != arity or \
                not all(_HEX.match(p) for p in parts):
            raise ValueError(f'Rcc {what}: bad record {rec!r}')
        out.append(tuple(int(p, 16) for p in parts))
    return out


class Rcc(Peripheral):
    """
    The STM32MP15x RCC as a Python peripheral (module doc).  ``regs``,
    ``setclr``, ``w1c``, ``ready``, ``once``, ``backup``, ``rtc`` and
    ``gates`` are the `rcc_init` strings; ``hse_hz``, ``lse_hz``,
    ``lsi_hz``, ``hsi_hz`` and ``csi_hz`` the oscillators of the board.
    Without ``rtc`` the ``rtc_ck`` output stays stopped, and a kernel
    clock output without its ``gates`` record too; without ``tree``
    the ``hsi_ck``, ``csi_ck`` and timer outputs, and a timer output
    without its ``timers`` record; without ``sysrst`` a write of
    ``RCC_MP_GRSTCSETR`` is an ordinary register write (U472); without
    an ``lptims`` record (``I:ENOFF:BIT:SELOFF``, I the
    `RCC_LPTIM_GATES` index) an LPTIM clock output stays stopped
    (U481).  ``preset``
    (``"off:value[,...]"``, hex, `RCC_BACKUP` registers of ``backup``
    only, writable and write-once bits only, not bit 31 ``VSWRST``; else
    ValueError) gives a VSW-domain register the value a firmware would
    have written before this machine starts: a system reset keeps it, a
    VSW domain reset (`backup_reset`, ``VSWRST``)
    restores the SVD reset value (module doc; the DK2 direct boot).
    """

    REGIONS = (MMIORegion('rcc', RCC_SIZE, valid=AccessSize(1, 4),
                          impl=AccessSize(1, 4)),)
    CLOCK_OUTPUTS = ('rtc_ck',) + tuple(g[0] for g in RCC_KERNEL_GATES) \
        + RCC_OSC_CLOCKS + tuple(g[0] for g in RCC_TIMER_GATES) \
        + tuple(g[0] for g in RCC_LPTIM_GATES)

    def __init__(self, regs: str, setclr: str = '', w1c: str = '',
                 ready: str = '', once: str = '', backup: str = '',
                 rtc: str = '', hse_hz: int = HSE_HZ, lse_hz: int = LSE_HZ,
                 lsi_hz: int = LSI_HZ, preset: str = '', gates: str = '',
                 hsi_hz: int = HSI_HZ, tree: str = '', timers: str = '',
                 sysrst: str = '', csi_hz: int = CSI_HZ,
                 lptims: str = ''):
        reset, wmask = {}, {}
        for off, value, mask in _records(regs, 3, 'regs'):
            if off % 4 or off >= RCC_SIZE or off in reset or \
                    value > _U32 or mask > _U32:
                raise ValueError(f'Rcc regs: bad register {off:#x}')
            reset[off], wmask[off] = value, mask
        store, setr, clrr = {}, set(), set()
        for s, c in _records(setclr, 2, 'setclr'):
            if s not in reset or c not in reset or s in store or c in store:
                raise ValueError(f'Rcc setclr: bad pair {s:#x}:{c:#x}')
            store[s] = store[c] = s
            setr.add(s)
            clrr.add(c)
        w1c_set = set()
        for (off,) in _records(w1c, 1, 'w1c'):
            if off not in reset or off in store:
                raise ValueError(f'Rcc w1c: bad register {off:#x}')
            w1c_set.add(off)
        rules = {}
        for src, sbit, dst, dbit in _records(ready, 4, 'ready'):
            if src not in reset or dst not in reset or sbit > 31 or \
                    dbit > 31:
                raise ValueError(f'Rcc ready: bad rule {src:#x}:{sbit}:'
                                 f'{dst:#x}:{dbit}')
            rules.setdefault(dst, []).append((store.get(src, src), sbit,
                                              dbit))
        self._reset = reset
        self._wmask = wmask
        self._store = store
        self._set = frozenset(setr)
        self._clr = frozenset(clrr)
        self._w1c = frozenset(w1c_set)
        once_m = {}
        for off, mask in _records(once, 2, 'once'):
            run = mask // (mask & -mask) if mask else 0
            if off not in reset or off in store or not mask or \
                    mask > _U32 or run & (run + 1):
                raise ValueError(f'Rcc once: bad field {off:#x}:{mask:#x}')
            once_m.setdefault(off, []).append(mask)
        backup_s = set()
        for (off,) in _records(backup, 1, 'backup'):
            if off not in reset or off in store:
                raise ValueError(f'Rcc backup: bad register {off:#x}')
            backup_s.add(off)
        rtc_regs = _records(rtc, 4, 'rtc')
        if len(rtc_regs) > 1 or any(o not in reset
                                    for o in (rtc_regs or [()])[0]):
            raise ValueError(f'Rcc rtc: bad record {rtc!r}')
        for what, hz in (('hse_hz', hse_hz), ('lse_hz', lse_hz),
                         ('lsi_hz', lsi_hz), ('hsi_hz', hsi_hz),
                         ('csi_hz', csi_hz)):
            if isinstance(hz, bool) or not isinstance(hz, int) or \
                    not 0 <= hz <= _U32:
                raise ValueError(f'Rcc {what}: expected an int in '
                                 f'[0, {_U32:#x}]')
        self._ready = {k: tuple(v) for k, v in rules.items()}
        self._once = {k: tuple(v) for k, v in once_m.items()}
        self._backup = frozenset(backup_s)
        self._rtc = rtc_regs[0] if rtc_regs else None
        self._osc = (hse_hz, lse_hz, lsi_hz)
        self._hsi_hz = hsi_hz
        gate_m = {}
        for idx, off, bit in _records(gates, 3, 'gates'):
            if idx >= len(RCC_KERNEL_GATES) or off not in reset or \
                    bit > 31 or idx in gate_m:
                raise ValueError(f'Rcc gates: bad gate {idx}:{off:#x}:'
                                 f'{bit}')
            gate_m[idx] = (store.get(off, off), bit)
        self._gates = tuple((RCC_KERNEL_GATES[i][0], off, bit)
                            for i, (off, bit) in sorted(gate_m.items()))
        tree_r = _records(tree, len(RCC_TREE), 'tree')
        if len(tree_r) > 1 or any(o not in reset
                                  for o in (tree_r or [()])[0]):
            raise ValueError(f'Rcc tree: bad record {tree!r}')
        # each register's state key (a set/clear pair reads one state)
        self._tree = tuple(store.get(o, o) for o in tree_r[0]) \
            if tree_r else None
        self._csi_hz = csi_hz
        timer_m = {}
        for idx, off, bit in _records(timers, 3, 'timers'):
            if idx >= len(RCC_TIMER_GATES) or off not in reset or \
                    bit > 31 or idx in timer_m:
                raise ValueError(f'Rcc timers: bad gate {idx}:{off:#x}:'
                                 f'{bit}')
            timer_m[idx] = (store.get(off, off), bit)
        self._timers = tuple((RCC_TIMER_GATES[i][0], off, bit)
                             for i, (off, bit) in sorted(timer_m.items()))
        lptim_m = {}
        for idx, off, bit, sel in _records(lptims, 4, 'lptims'):
            if idx >= len(RCC_LPTIM_GATES) or off not in reset or \
                    sel not in reset or sel in store or bit > 31 or \
                    idx in lptim_m:
                raise ValueError(f'Rcc lptims: bad gate {idx}:{off:#x}:'
                                 f'{bit}:{sel:#x}')
            lptim_m[idx] = (store.get(off, off), bit, sel)
        self._lptims = tuple((RCC_LPTIM_GATES[i][0], *v)
                             for i, v in sorted(lptim_m.items()))
        rst = _records(sysrst, 2, 'sysrst')
        if len(rst) > 1 or any(o not in reset for o in (rst or [()])[0]) \
                or (rst and (rst[0][0] in store or rst[0][1] not in store)):
            raise ValueError(f'Rcc sysrst: bad record {sysrst!r}')
        self._sysrst = (rst[0][0], store[rst[0][1]]) if rst else None
        # a guest MPSYSRST request waiting for its machine reset
        self._sysrst_pending = False
        self._values = dict(reset)
        seen = set()
        for off, value in _records(preset, 2, 'preset'):
            if off not in backup_s or off in seen:
                raise ValueError(f'Rcc preset: bad register {off:#x}: a '
                                 'VSW-domain (backup) register, once')
            # what a firmware can write: the writable and write-once
            # bits, never bit 31 (VSWRST, a domain reset, not a value)
            mask = wmask[off]
            for m in once_m.get(off, ()):
                mask |= m
            mask &= ~(1 << 31)
            if value & ~mask:
                raise ValueError(f'Rcc preset: {off:#x}: bits '
                                 f'{value & ~mask:#x} are not writable '
                                 '(read-only, or VSWRST)')
            seen.add(off)
            self._values[off] = value

    def reset(self, kind) -> None:
        """A system reset: every register but the VSW domain's
        (`RCC_BACKUP`) to its reset value; after a guest ``MPSYSRST``
        request the reset flags are kept and ``MPSYSRSTF`` set (module
        doc, U472); publish every clock output."""
        kept = {off: self._values[off] for off in self._backup}
        if self._sysrst_pending and self._sysrst is not None:
            flags = self._sysrst[1]
            kept[flags] = self._values[flags] | 1 << RCC_SYSRST[1][2]
        self._sysrst_pending = False
        self._values = dict(self._reset)
        self._values.update(kept)
        self._publish()

    def backup_reset(self) -> None:
        """A VSW (backup) domain reset: the `RCC_BACKUP` registers to
        their reset values; publish ``rtc_ck`` and the kernel clock
        gates (`RCC_KERNEL_GATES`; unchanged by this reset)."""
        for off in self._backup:
            self._values[off] = self._reset[off]
        self._publish()

    @property
    def rtc_hz(self) -> int:
        """The ``rtc_ck`` frequency in Hz the registers select (module
        doc); 0: no RTC clock."""
        if self._rtc is None:
            return 0
        bdcr_off, div_off, ocen_off, lsi_off = self._rtc
        bdcr = self._values[bdcr_off]
        if bdcr >> 31 & 1 or not bdcr >> 20 & 1:
            return 0
        hse, lse, lsi = self._osc
        src = bdcr >> 16 & 3
        if src == 1:
            return lse if bdcr & 1 else 0
        if src == 2:
            return lsi if self._values[lsi_off] & 1 else 0
        if src == 3:
            if not self._values[self._store.get(ocen_off, ocen_off)] >> 8 & 1:
                return 0
            return hse // ((self._values[div_off] & 0x3F) + 1)
        return 0

    def kernel_hz(self, name: str) -> int:
        """The frequency in Hz of the kernel clock output ``name``
        (`RCC_KERNEL_GATES`, module doc); 0: gated, or no gate record.
        KeyError for a name that is not a kernel clock output."""
        if name not in (g[0] for g in RCC_KERNEL_GATES):
            raise KeyError(name)
        for gname, off, bit in self._gates:
            if gname == name:
                return self._hsi_hz if self._values[off] >> bit & 1 else 0
        return 0

    def _tree_field(self, reg: int, field: int) -> int:
        """Field ``field`` of `RCC_TREE` register index ``reg``."""
        _name, lsb, width = RCC_TREE[reg][1][field]
        return self._values[self._tree[reg]] >> lsb & ((1 << width) - 1)

    def osc_hz(self, name: str) -> int:
        """
        U472: the frequency in Hz of the oscillator clock output
        ``name`` (``hsi_ck``, ``csi_ck``; module doc), or of
        ``hse_ck``; 0 while off or without the ``tree`` record.
        KeyError for another name.
        """
        if name not in RCC_OSC_CLOCKS + ('hse_ck',):
            raise KeyError(name)
        if self._tree is None:
            return 0
        if name == 'hsi_ck':
            if not self._tree_field(0, 0):
                return 0
            return self._hsi_hz >> self._tree_field(1, 0)
        if name == 'csi_ck':
            return self._csi_hz if self._tree_field(0, 1) else 0
        return self._osc[0] if self._tree_field(0, 2) else 0

    def pll3_p_hz(self) -> int:
        """U472: PLL3's P output in Hz (module doc); 0 when stopped."""
        if self._tree is None or not self._tree_field(4, 0) or \
                not self._tree_field(4, 1):
            return 0
        src = self._tree_field(3, 0)
        if src == 3:
            return 0
        ref = self.osc_hz(('hsi_ck', 'hse_ck', 'csi_ck')[src])
        divn, divm = self._tree_field(5, 0), self._tree_field(5, 1)
        frac = self._tree_field(7, 0) if self._tree_field(7, 1) else 0
        vco = ref * (((divn + 1) << 13) + frac) // ((divm + 1) << 13)
        return vco // (self._tree_field(6, 0) + 1)

    def timg2_hz(self) -> int:
        """U472: the APB2 timer-group clock ``timg2_ck`` in Hz (module
        doc); 0 without the ``tree`` record or a running source."""
        if self._tree is None:
            return 0
        src = self._tree_field(2, 0)
        mcuss = self.pll3_p_hz() if src == 3 else \
            self.osc_hz(('hsi_ck', 'hse_ck', 'csi_ck')[src])
        mlahb = mcuss >> min(self._tree_field(8, 0), 9)
        apb2 = min(self._tree_field(9, 0), 4)
        pclk2 = mlahb >> apb2
        if self._tree_field(10, 0):
            return mlahb if apb2 <= 2 else 4 * pclk2
        return mlahb if apb2 <= 1 else 2 * pclk2

    def timer_hz(self, name: str) -> int:
        """U472: the frequency in Hz of the timer kernel clock output
        ``name`` (`RCC_TIMER_GATES`); 0: gated, or no gate record.
        KeyError for a name that is not a timer clock output."""
        if name not in (g[0] for g in RCC_TIMER_GATES):
            raise KeyError(name)
        for gname, off, bit in self._timers:
            if gname == name:
                return self.timg2_hz() if self._values[off] >> bit & 1 \
                    else 0
        return 0

    def lptim_hz(self, name: str) -> int:
        """U481: the frequency in Hz of the low-power timer kernel
        clock output ``name`` (`RCC_LPTIM_GATES`, module doc); 0: gated,
        a source that is off or not modelled, no gate record or no
        ``rtc`` record.  KeyError for another name."""
        if name not in (g[0] for g in RCC_LPTIM_GATES):
            raise KeyError(name)
        if self._rtc is None:
            return 0
        for gname, off, bit, sel in self._lptims:
            if gname != name:
                continue
            if not self._values[off] >> bit & 1:
                return 0
            src = self._values[sel] & 0x7
            _hse, lse, lsi = self._osc
            bdcr_off, _div, _ocen, lsi_off = self._rtc
            if src == RCC_LPTIM_LSE:
                return lse if self._values[bdcr_off] & 1 else 0
            if src == RCC_LPTIM_LSI:
                return lsi if self._values[lsi_off] & 1 else 0
            return 0
        return 0

    def _publish(self) -> None:
        """Request ``rtc_ck`` at `rtc_hz`, each kernel clock at its
        `kernel_hz`, the oscillators at `osc_hz`, the timer clocks at
        `timer_hz` and the low-power timer clocks at `lptim_hz`
        (committed by the extension after the callback; nothing without
        a handle)."""
        if self.handle is not None:
            self.handle.set_clock('rtc_ck', self.rtc_hz)
            for name, _r, _f, _b in RCC_KERNEL_GATES:
                self.handle.set_clock(name, self.kernel_hz(name))
            for name in RCC_OSC_CLOCKS:
                self.handle.set_clock(name, self.osc_hz(name))
            for name, _r, _f, _b in RCC_TIMER_GATES:
                self.handle.set_clock(name, self.timer_hz(name))
            for gate in RCC_LPTIM_GATES:
                self.handle.set_clock(gate[0], self.lptim_hz(gate[0]))

    def _word(self, off: int) -> int:
        value = self._values[self._store.get(off, off)]
        for src, sbit, dbit in self._ready.get(off, ()):
            if (self._values[src] >> sbit) & 1:
                value |= 1 << dbit
            else:
                value &= ~(1 << dbit)
        return value

    def peek(self, offset: int) -> int:
        """The 32-bit register at ``offset`` as the guest reads it."""
        return self._word(offset)

    def read(self, region: int, offset: int, size: int, attrs) -> int:
        word, shift = offset & ~3, 8 * (offset & 3)
        if word not in self._reset:
            return 0
        return (self._word(word) >> shift) & ((1 << (8 * size)) - 1)

    def write(self, region: int, offset: int, value: int, size: int,
              attrs) -> None:
        word, shift = offset & ~3, 8 * (offset & 3)
        if word not in self._reset:
            return
        lane = (((1 << (8 * size)) - 1) << shift) & _U32
        bits = (value << shift) & lane & self._wmask[word]
        if self._sysrst is not None and word == self._sysrst[0]:
            # U472: the request bits hold no state (read 0); MPSYSRST
            # requests the machine reset, the others are not modelled
            if bits >> RCC_SYSRST[0][2] & 1:
                self._sysrst_pending = True
                if self.handle is not None:
                    self.handle.request_system_reset()
            return
        key = self._store.get(word, word)
        old = self._values[key]
        if word in self._set:
            new = old | bits
        elif word in self._clr:
            new = old & ~bits
        elif word in self._w1c:
            new = old & ~bits
        else:
            new = (old & ~(lane & self._wmask[word])) | bits
        for mask in self._once.get(key, ()):
            # writable while 0 (no selection yet), then kept
            if old & mask:
                new = (new & ~mask) | (old & mask)
            elif lane & mask:
                new = (new & ~mask) | ((value << shift) & lane & mask)
        if self._rtc is not None and key == self._rtc[0]:
            # VSWRST holds the VSW domain (the register) in reset
            if new >> 31 & 1:
                new = self._reset[key] | (1 << 31)
            elif old >> 31 & 1:
                new = self._reset[key]
        self._values[key] = new
        self._publish()


def _wmask(reg: Register) -> int:
    """The bits a write changes: the fields' (or register's) access."""
    width = (1 << reg.width) - 1
    writable = (Access.RW, Access.WO, Access.WRITE_ONCE, Access.RW_ONCE)
    covered = mask = 0
    for f in reg.fields:
        m = ((1 << f.width) - 1) << f.lsb
        covered |= m
        if f.access in writable:
            mask |= m
    if reg.access in writable:
        mask |= width & ~covered
    return mask & width


def _field_bit(regs: Mapping, reg: str, fld: str) -> tuple:
    r = regs.get(reg)
    f = None if r is None else next(
        (x for x in r.fields if x.name == fld), None)
    if f is None or f.width != 1:
        raise SchemaError(f'RCC: no one-bit field {reg}.{fld} in the SVD '
                          'block', at=f'rcc.{reg}')
    return r.offset, f.lsb


def _field(regs: Mapping, reg: str, fld: str, lsb: int,
           width: int) -> tuple:
    r = regs.get(reg)
    f = None if r is None else next(
        (x for x in r.fields if x.name == fld), None)
    if f is None or (f.lsb, f.width) != (lsb, width):
        raise SchemaError(f'RCC: no field {reg}.{fld}[{lsb + width - 1}:'
                          f'{lsb}] (RM0436) in the SVD block',
                          at=f'rcc.{reg}')
    return r.offset, ((1 << width) - 1) << lsb


def rcc_init(block: RegisterBlock, *, hse_hz: int = HSE_HZ,
             lse_hz: int = LSE_HZ, lsi_hz: int = LSI_HZ,
             hsi_hz: int = HSI_HZ, csi_hz: int = CSI_HZ) -> dict:
    """
    The `Rcc` init strings from the SVD RCC ``block``: every 32-bit
    register with its reset value (plus `RCC_ALWAYS_READY`) and write
    mask, the ``xxxSETR``/``xxxCLRR`` pairs, the ``*_RSTSCLRR``
    write-1-to-clear registers, the `RCC_READY` rules, the
    `RCC_WRITE_ONCE` fields, the `RCC_BACKUP` registers and the
    `RCC_RTC` registers, the `RCC_KERNEL_GATES` the block has (a gate
    whose register the block lacks is left out: its output stays
    stopped; one whose field is elsewhere than RM0436 places it is
    `SchemaError`), the `RCC_TREE` registers, the `RCC_TIMER_GATES`, the
    `RCC_LPTIM_GATES` (U481) and
    the `RCC_SYSRST` registers (U472; each left out, its outputs stopped
    or the reset request unmodelled, when the block lacks one of its
    registers, `SchemaError` when it places a field elsewhere than
    RM0436), plus the oscillator frequencies.  A rule naming a register
    or field the block lacks (or places elsewhere than RM0436) is
    `SchemaError`.
    """
    regs = {}
    for r in block.registers:
        if r.width != 32 or r.offset % 4 or r.offset >= RCC_SIZE or \
                r.cluster_path:
            raise SchemaError(f'RCC: register {r.name} is not a 32-bit '
                              'top-level register of the 4 KiB block',
                              at=f'rcc.{r.name}')
        regs[r.name] = r
    reset = {r.offset: r.reset for r in regs.values()}
    for name, fields in RCC_ALWAYS_READY:
        for fld in fields:
            off, bit = _field_bit(regs, name, fld)
            reset[off] |= 1 << bit
    table = ','.join(f'{r.offset:x}:{reset[r.offset]:x}:{_wmask(r):x}'
                     for r in sorted(regs.values(), key=lambda x: x.offset))
    pairs, paired = [], set()
    for name, r in sorted(regs.items(), key=lambda x: x[1].offset):
        if name.endswith('SETR') and name[:-4] + 'CLRR' in regs:
            pairs.append(f'{r.offset:x}:{regs[name[:-4] + "CLRR"].offset:x}')
            paired.add(name[:-4] + 'CLRR')
    w1c = [f'{r.offset:x}' for name, r in
           sorted(regs.items(), key=lambda x: x[1].offset)
           if name.endswith('RSTSCLRR') and name not in paired]
    ready = []
    for sreg, sfld, dreg, dfld in RCC_READY:
        src, sbit = _field_bit(regs, sreg, sfld)
        dst, dbit = _field_bit(regs, dreg, dfld)
        ready.append(f'{src:x}:{sbit:x}:{dst:x}:{dbit:x}')
    once = []
    for reg, fld in RCC_WRITE_ONCE:
        r = regs.get(reg)
        f = None if r is None else next(
            (x for x in r.fields if x.name == fld), None)
        if f is None:
            raise SchemaError(f'RCC: no field {reg}.{fld} in the SVD block',
                              at=f'rcc.{reg}')
        once.append(f'{r.offset:x}:{((1 << f.width) - 1) << f.lsb:x}')
    backup = []
    for reg in RCC_BACKUP:
        if reg not in regs:
            raise SchemaError(f'RCC: no register {reg} in the SVD block',
                              at=f'rcc.{reg}')
        backup.append(f'{regs[reg].offset:x}')
    for _n, reg, fld, lsb, width in RCC_RTC:
        _field(regs, reg, fld, lsb, width)
    rtc = ':'.join(f'{regs[r].offset:x}' for r in (
        'RCC_BDCR', 'RCC_RTCDIVR', 'RCC_OCENSETR', 'RCC_RDLSICR'))
    gates = []
    for i, (_name, reg, fld, lsb) in enumerate(RCC_KERNEL_GATES):
        if reg in regs:
            off, _m = _field(regs, reg, fld, lsb, 1)
            gates.append(f'{i:x}:{off:x}:{lsb:x}')
    tree = ''
    if all(reg in regs for reg, _f in RCC_TREE):
        for reg, fields in RCC_TREE:
            for fld, lsb, width in fields:
                _field(regs, reg, fld, lsb, width)
        tree = ':'.join(f'{regs[reg].offset:x}' for reg, _f in RCC_TREE)
    timers = []
    for i, (_name, reg, fld, lsb) in enumerate(RCC_TIMER_GATES):
        if reg in regs:
            off, _m = _field(regs, reg, fld, lsb, 1)
            timers.append(f'{i:x}:{off:x}:{lsb:x}')
    lptims = []
    for i, (_name, reg, fld, lsb, sreg, sfld) in enumerate(RCC_LPTIM_GATES):
        if reg in regs and sreg in regs:
            off, _m = _field(regs, reg, fld, lsb, 1)
            sel, _m = _field(regs, sreg, sfld, 0, 3)
            lptims.append(f'{i:x}:{off:x}:{lsb:x}:{sel:x}')
    sysrst = ''
    if all(reg in regs for reg, _f, _l in RCC_SYSRST):
        sysrst = ':'.join(f'{_field(regs, reg, fld, lsb, 1)[0]:x}'
                          for reg, fld, lsb in RCC_SYSRST)
    init = {'regs': table, 'setclr': ','.join(pairs), 'w1c': ','.join(w1c),
            'ready': ','.join(ready), 'once': ','.join(once),
            'backup': ','.join(backup), 'rtc': rtc, 'gates': ','.join(gates),
            'hse_hz': hse_hz, 'lse_hz': lse_hz, 'lsi_hz': lsi_hz,
            'hsi_hz': hsi_hz, 'tree': tree, 'timers': ','.join(timers),
            'sysrst': sysrst, 'csi_hz': csi_hz, 'lptims': ','.join(lptims)}
    try:
        Rcc(**init)
    except ValueError as e:
        raise SchemaError(f'RCC: {e}', at='rcc') from e
    return init
