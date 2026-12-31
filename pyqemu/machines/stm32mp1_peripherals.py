# SPDX-License-Identifier: GPL-2.0-or-later
"""
pyqemu.machines.stm32mp1_peripherals: the STM32MP15x BSEC, HSEM, IPCC,
RNG, RTC, TAMP, TIM15 and LPTIM as pyqemu Python peripherals (E11 W4,
U373; D62, D71, D74 G9; U472, U481).

Behaviour follows RM0436 (the STM32MP15x reference manual; RM0441 and
RM0442 carry the same IP chapters) and the public TF-A/OP-TEE/Linux
STM32MP1 drivers (register offsets and bit layouts as facts), as
recorded for the user's private STM32MP1 models (D62, G14); no
third-party code is copied.  Pure Python: importing this module imports
no extension and no QEMU code, and it has no module-level mutable state
(D1): its tables are tuples and read-only mappings
(`types.MappingProxyType`), and run-time state lives in a peripheral
instance.

Common rules
------------

Each peripheral is one little-endian MMIO region (8- to 32-bit
accesses; a narrower access reads or writes its byte lanes of the
32-bit register).  Its plain registers come from the SVD block at
construction (`regs_init`: offset, SVD reset value, write mask from the
field access, read mask: 0 for a write-only register); the registers
listed for each device below have the device's behaviour instead, at
their RM0436 offsets, whether or not the SVD names them (an SVD
register of the same name at another offset is `SchemaError`).  An
offset outside the table reads 0 and ignores the write (D3
warn-not-fault, as the RCC).

Callbacks touch only the instance (no QEMU call, D44); IRQ outputs are
driven with ``handle.set_irq`` and committed after the callback.  The
peripherals are not migratable (D4, as every Python peripheral).  An
access's master is read from its `Attrs`: ``secure`` for the TrustZone
rules, ``requester_id`` for the HSEM core id; unspecified attributes (a
debugger, an unconfigured link port) count as non-secure, requester 0
(D72).  The only exception a guest access can raise is BSEC's
`PeripheralBusError` (its APB SLVERR, below), which the extension turns
into MEMTX_ERROR; TAMP and RTC protection is silent, as on the part.

The backup-domain devices (RTC, TAMP) keep their registers over a
system reset, so a pending interrupt survives it: ``reset()`` drives
the outputs at the retained level, and the extension drives every
output again after the hold phase of the reset (U388), so the interrupt
controller, which forgets its input levels at its own reset, sees it.

Security at reset (G11 amendment, user decision 2026-12-25)
-----------------------------------------------------------

The models follow the hardware (RM0436, as RM0441/RM0442 state it) and
add no reset-time deny policy of their own: TAMP and RTC are open to
both worlds after a backup-domain reset except for their ``SMCR``
writes, and secure firmware closes them through ``SMCR``; BSEC in
OTP-SECURED mode answers a non-secure write or upper-OTP read with
SLVERR.  The ETZPC has no DECPROT for TAMP or BSEC, so this is all
their protection (G11 as amended: they are not in the permanent secure
map).

BSEC (`Bsec`, 4 KiB)
--------------------

96 OTP words (`BSEC_OTP_WORDS`) with their shadow registers
``BSEC_OTP_DATAn`` (0x200).  The fuses are the instance's OTP profile
(`DK2_OTP`, overridable by the ``otp`` init string) and are
non-volatile: a reset keeps fuses and permanent locks and reloads the
shadows from the fuses (RM0436 "automatic OTP load on system-reset").

OTP mode, from fuse word 0 bits 6:0 at reset (RM0436 table "OTP modes
definition"): OTP-SECURED when one of the bit pairs (2, 0), (5, 3),
(3, 2), (5, 0) is set, closed_device if bit 6 is also set, else
open_device; any other value is OTP-INVALID (the upper shadows read 0).
``BSEC_OTP_STATUS.SECURE`` reports OTP-SECURED, ``INVALID`` the
invalid mode; ``BSEC_DENABLE`` resets to DBGEN|NIDEN|DEVICEEN (0xE) on an
open device and 0 otherwise (RM0436 table "BSEC_DENABLE default values").

TrustZone (RM0436 "TrustZone awareness", tables "Write/Read access
permissions"): in OTP-SECURED mode every register is writable by a
secure access only; the control registers and the lower shadows (0-31)
are readable by both worlds, the upper shadows (32-95) by a secure
access only.  In OTP-INVALID mode nothing is writable and only the
control registers are readable, secure only.  A denied access raises
`PeripheralBusError` (APB SLVERR); a denied read returns nothing.

``BSEC_OTP_CONFIG.PWRUP`` powers the OTP array and
``BSEC_OTP_STATUS.PWRON`` follows it; an operation needs power.  A
write of ``BSEC_OTP_CONTROL`` runs the operation on word ``ADDR`` at
once (``BUSY`` never reads 1):

- read (``PROG=0``): reload the shadow from the fuse, unless the word's
  sticky shadow-read lock (``SRLOCK``) is set, or the word is an upper
  one and ``BSEC_OTP_LOCK.OTP`` is set;
- program (``PROG=1``): OR ``BSEC_OTP_WRDATA`` into the fuse, unless
  ``BSEC_OTP_LOCK.GPLOCK`` is set or the word is permanently locked or
  sticky-programming-locked (``SPLOCK``): then ``STATUS.PROGFAIL`` is
  set (cleared by the next successful program);
- permanent lock (``PROG=1, LOCK=1``): ``ADDR`` names a lock word and
  ``WRDATA`` the words it locks, as the TF-A ``bsec`` driver encodes
  it: lock words 0-3 hold two bits per lower OTP (0-31, both bits
  lock), 4-7 one bit per upper OTP (32-95); ``BSEC_OTP_WRLOCKn``
  reads the locked words.

The sticky registers are write-1-to-set until the next reset (RM0436
"rs"; a 0 changes nothing, no key): ``BSEC_OTP_SPLOCKn``, ``SWLOCKn``,
``SRLOCKn`` (their SVD reset values: ``SWLOCK`` bit 0 set) and
``BSEC_OTP_LOCK`` (``OTP``: no upper reload, ``ROMLOCK``: recorded,
``DENREG``: ``BSEC_DENABLE`` writes ignored, ``GPLOCK``: no
programming).  A shadow write is ignored for a ``SWLOCK``-ed word.

The DK2 profile (`DK2_OTP`): OTP 0 (CFG0) 0x5, an open device (the
pattern 0xxx1x1 of the OTP mode table); OTP 1 (RPN) 0, which with
DBGMCU DEV_ID 0x500 is part number 0x05000000, STM32MP157C (TF-A
``STM32MP157C_PART_NB``); OTP 13-15 a synthetic unique id (ASCII
"PYQEMU" and serial 1: made up here, not read from any board); OTP 16
package ``AC`` (TFBGA361, bits 29:27 = 2, TF-A ``PKG_AC_TFBGA361``);
OTP 59 board id 0x12722301 (MB1272 variant 2, revision C, BOM 1, from
the board marking "MB1272 Var2.0 Rev.C-01" in TF-A's board id
encoding).  The MAC words (57-58) are 0.

HSEM (`Hsem`, 1 KiB)
--------------------

32 semaphores, each free or held by (COREID, PROCID).  The core id of
an access is its master's (`HSEM_COREID_MPU` 1 for both Cortex-A7
cores, requester 0 or unspecified; `HSEM_COREID_MCU` 2 for an access
with ``requester_id`` `HSEM_MCU_REQUESTER`, which the ``mcu`` link
port's attribute template gives every access the M4 instance makes,
D72).  ``HSEM_HWCFGR2`` reads MASTERID1=1, MASTERID2=2.

- ``HSEM_Rn`` write, two-step lock: a ``COREID`` other than the
  master's is ignored; ``LOCK=1`` takes a free semaphore with the
  written ``PROCID``; ``LOCK=0`` frees it if the written COREID and
  PROCID are the owner's.  A read returns ``LOCK | COREID | PROCID``
  or 0.
- ``HSEM_RLRn`` read, one-step lock: takes a free semaphore for the
  master with PROCID 0, then returns ``HSEM_Rn``.
- ``HSEM_CR`` write with ``KEY`` equal to ``HSEM_KEYR.KEY`` frees every
  semaphore that ``COREID`` holds.
- A semaphore freed sets its bit in ``HSEM_C1ISR`` and ``HSEM_C2ISR``;
  ``HSEM_CnICR`` is write-1-to-clear (reads 0), ``HSEM_CnMISR`` is
  ``ISR & IER``.  IRQ output 0 is ``HSEM_IT1``, the MPU's line
  (``MISR1 != 0``; GIC SPI 125, RM0436 "interrupt list"), output 1
  ``HSEM_IT2``, the MCU's, also mirrored on the ``mcu_irq`` link port.

One owner, a synchronous path (D71): the A7 instance owns the state;
the M4 instance (after A7 boot, G9, not wired here) maps `HsemProxy`,
whose region is a synchronous blocking proxy (``LinkPort(sync=True)``)
connected to this device's served ``mcu`` port, so its lock read takes
the semaphore before its next instruction; the proxy drives its IRQ
output from the ``mcu_irq`` events.  A reset frees every semaphore and
clears the interrupt state.

IPCC (`Ipcc`, 1 KiB)
--------------------

Processor 1 is the Cortex-A7 (Linux ``st,proc-id = <0>``), processor 2
the Cortex-M4; `IPCC_CHANNELS` (6) channels per direction, so
``IPCC_HWCFGR.CHANNELS`` reads 6 although the SVD v1.7 reset value
says 2 (RM0436 ``IPCC_HWCFGR`` reset value
0x0000_0006, twelve channel flags; Linux ``stm32-ipcc`` sizes its
channels from it and the DK2 device tree uses channels 0-3).
``CxSCR`` bit n (``CHnC``) clears channel n of the other processor's
``CyTOCxSR``, bit 16 + n (``CHnS``) sets channel n of ``CxTOCySR``;
it reads 0.  IRQ outputs: 0 processor 1 RX occupied (``C1CR.RXOIE``
and a set ``C2TOC1SR`` channel unmasked by ``C1MR.CHnOM``), 1
processor 1 TX free (``TXFIE`` and a clear ``C1TOC2SR`` channel
unmasked by ``CHnFM``), 2 and 3 the same for processor 2.  All four
reach the A7 GIC (RM0436 interrupt list: SPI 100, 101, 103, 104).
This instance holds both halves; mirroring the M4 half over the link
(D71 event-mirrored state) is the M4 instance's task.

RNG (`Rng`, 1 KiB)
------------------

``RNG_CR.RNGEN`` enables it; ``RNG_SR.DRDY`` follows ``RNGEN``; a read
of ``RNG_DR`` returns the next non-zero 32-bit word of the host's
entropy source (``os.urandom``, the kernel CSPRNG; user decision
2026-12-25), or 0 while disabled.  A source that fails sets the seed
error (``SECS``, ``SEIS``) and reads 0, as a seed error does on the
part; ``CEIS``/``SEIS`` are write-0-to-clear.  IRQ output 0: ``IE`` and
(``DRDY`` or an error flag).  A test injects its own source
(``Rng(regs, source=callable)``).

TIM, input capture (`Tim`, 1 KiB; ``qemu:U472``, D88 1A)
--------------------------------------------------------

The general-purpose timer as far as an oscillator measurement needs it
(RM0436 "TIM15/TIM16/TIM17", the register layout of the SVD TIM15 block;
OP-TEE's ``stm32_tim`` counter driver and its HSI/CSI calibration).  The
counter counts the ``ker_ck`` clock input divided by ``TIMx_PSC`` + 1
while ``TIMx_CR1.CEN``, from ``TIMx_CNT`` and wrapping after
``TIMx_ARR`` (no update event, ``UIF`` or repetition counter).  Channel
1 captures in input mode (``TIMx_CCMR1.CC1S`` = 01, ``TIMx_CCER.CC1E``)
the edges of ``TI1``, which ``TIMx_TISEL.TI1SEL`` connects to one of
the internal clock sources of the ``tisel`` init string
(``SEL:SRC:DIV`` records: TI1SEL value, clock input ``ti_src<SRC>``,
divider), one rising edge per ``DIV`` periods of that clock; the
polarity bits do not matter for a clock.  Every 1, 2, 4 or 8 edges
(``CCMR1.IC1PSC``) the counter value is latched in ``TIMx_CCR1``,
``TIMx_SR.CC1IF`` set, and ``CC1OF`` set as well if ``CC1IF`` still was.
In the slave reset mode on ``TI1FP1`` (``TIMx_SMCR`` ``SMS`` = 0100,
``TS`` = 00101) the counter restarts at each ``TI1`` edge, so a capture
reads the counter clocks of one ``TI1`` period, floor(``ker_ck`` x
``DIV`` / (source x (``PSC`` + 1))) modulo ``ARR`` + 1 (the model has no
sub-cycle phase: a constant rate captures a constant count); in the
other slave modes the counter runs freely.  Edges and counts follow the
virtual clock (``handle.vtime_ns``; under icount the instruction count)
from the last configuration change (a write of ``CR1``, ``SMCR``,
``CCMR1``, ``CCER``, ``CNT``, ``PSC``, ``ARR``, ``TISEL``, or a clock
input change), which keeps the counter value reached and restarts the
edge phase.  ``SR`` flags are write-0-to-clear, a read of ``CCR1``
clears ``CC1IF``, ``CCR1`` is read-only in input mode, ``EGR.CC1G``
captures now and ``EGR.UG`` restarts the counter.  Counts are exact
rational floors of the elapsed time (no double rounding).  ``PSC`` and
``ARR`` take effect at once: their preload (``ARPE``, the prescaler's
load at the update event) and the update event itself (overflow,
``UIF``, ``UDIS``/``URS``) are not modelled, so a driver that changes
them while the counter runs (a Linux clocksource/clockevent) sees the
new values without waiting for an update event (debt, ``qemu:U472``
review).  Not modelled:
channel 2, the outputs, the GPIO ``TI1`` input (TI1SEL 0: no edge),
filters, break, DMA and the interrupt (the DK2's OP-TEE DT gives TIM15
no interrupt).  A test injects its own ``clock`` (a callable returning
ns) and calls `Tim.clock_changed` itself.

LPTIM, low-power timer (`Lptim`, 1 KiB; ``qemu:U481``)
-------------------------------------------------------

The low-power timer as far as a clockevent needs it (RM0436 "Low-power
timer (LPTIM)", the SVD LPTIM1 register layout; Linux's
``timer-stm32-lp`` clockevent, which the DK2 DT enables on LPTIM4 and
which becomes the tick broadcast device of the CPU idle state with
``local-timer-stop``).  The counter counts the ``ker_ck`` clock input
divided by 2^``LPTIM_CFGR.PRESC`` (the internal clock, ``CKSEL`` 0),
up from 0.  ``LPTIM_CR``: ``ENABLE`` 0 stops the counter and resets it
to 0; ``SNGSTRT``/``CNTSTRT``/``COUNTRST`` act only while ``ENABLE``
already reads 1 (RM0436) and read 0 (one-shot start, continuous start,
counter reset).  In continuous mode the counter wraps to 0 after
``LPTIM_ARR``; in one-shot mode it stops at its first ``ARR`` match
and then reads 0.  Each time the counter reaches ``LPTIM_ARR``
``ISR.ARRM`` is set, each time it reaches ``LPTIM_CMP`` (when CMP <=
ARR) ``ISR.CMPM``; ``LPTIM_ICR`` clears flags, and the one IRQ output is
high while ``ISR & IER`` is not 0 (level, as the GIC line).  Write rules
(RM0436): ``IER`` and ``CFGR`` are written only while ``ENABLE`` is 0,
``CMP`` and ``ARR`` only while it is 1 (else the write is discarded);
a ``CMP``/``ARR`` write completes at once (``CMPOK``/``ARROK`` set, the
APB-to-kernel-clock synchronisation delay is not modelled) and the
counter continues from its value with the new limits (a counter above
a lowered ``ARR`` wraps modulo ``ARR`` + 1 rather than counting up to
0xFFFF).  Counts are exact floors of the elapsed virtual time
(``handle.vtime_ns``) from the last start or change; a ``ker_ck``
change keeps the counter value and continues at the new rate (0 Hz
holds it).  Without a guest access, the model arms the peripheral's
timer at the instant the counter next sets a clear ``ARRM`` or
``CMPM``, so the interrupt rises while every CPU is idle.  Not
modelled: the external clock and encoder modes, the trigger inputs
(``TRIGEN``), ``TIMOUT``, ``PRELOAD``, the waveform output, the
``UP``/``DOWN``/``EXTTRIG`` flags and ``RSTARE``; those registers and
bits are stored as the SVD gives them.  A test injects its own
``clock`` (a callable returning ns; the timer is then not armed and
`Lptim.next_event_ns` gives its instant).

RTC (`Rtc`, 1 KiB)
------------------

The write protection (``RTC_WPR`` keys 0xCA then 0x53; any other value
locks again) guards ``TR``, ``DR``, ``PRER``, ``WUTR``, ``CR``,
``CALR``, ``SHIFTR``, the alarm registers and ``ICSR.INIT``;
``TR``/``DR``/``PRER`` are writable in initialization mode only
(``INITF`` follows ``INIT`` at once) and ``PRER`` keeps its SVD fields
(``PREDIV_A[6:0]`` at bits 22:16, ``PREDIV_S[14:0]`` at bits 14:0);
an alarm register only while its alarm is disabled or in
initialization mode, ``WUTR`` only while ``WUTE`` is 0 (``WUTWF``;
initialization mode only skips the WUTWF poll, it does not allow a
write while the wakeup timer is enabled).  RM0436 50.6.5 gives the
software sequence for ``PRER`` as two separate writes, ``PREDIV_S``
then ``PREDIV_A``; the model deliberately accepts any unlocked write
in initialization mode and updates both fields at once, as the
register itself updates each write.  The write-protection mechanism
(``WPR``) is not affected by a system reset (RM0436 50.3.9); only a
backup-domain reset relocks it.  In ``RTC_CR``, ``FMT`` and
``REFCKON`` are writable in initialization mode only, ``WUCKSEL[2:0]``
only while ``WUTE`` is 0 (and ``WUTWF`` is 1 outside initialization
mode), and ``ADD1H``/``SUB1H`` are write-only one-hour shifts of the
calendar outside initialization mode and read 0.  ``ICSR``: ``INITS``
is a non-zero year, ``ALRAWF``/``ALRBWF``/``WUTWF`` follow the enable
bits and are cleared in initialization mode, ``RSF`` resets to 0 (SVD
reset ``RTC_ICSR`` 0x7), is cleared by initialization mode, a system
reset, ``BYPSHAD`` or a software write of 0, and is set by the shadow
copy every two ``RTCCLK`` cycles (``BYPSHAD=0``); clearing ``BYPSHAD``
clears ``RSF`` and restarts that two-cycle synchronisation.  A system
reset clears ``INIT``/``INITF``/``RSF`` (the live calendar itself is
kept).  ``RTC_SSR`` resets to 0 (SVD): an explicit shadow-valid flag
keeps it 0 after a backup-domain reset or a system reset with
``BYPSHAD=0`` until the shadow copy, and after leaving initialization
mode the loaded counters make it valid (``PREDIV_S`` at phase 0,
independent of the year field, so a year-2000 calendar works).  With
``BYPSHAD=1`` it reads the direct counter; otherwise it is
``PREDIV_S - phase // (PREDIV_A+1)``.  ``RTC_SCR`` clears ``RTC_SR``
flags.

TrustZone (RM0436 "RTC secure protection modes", ``RTC_SMCR``):
``RTC_SMCR`` is writable by a secure access only and resets (backup
domain) to 0xE00F, every feature unprotected: at reset both worlds may
write every other register.  ``DECPROT=0`` makes every register
secure-write; with ``DECPROT=1`` a cleared ``INITDPROT``,
``CALDPROT``, ``ALRADPROT``, ``ALRBDPROT``, ``WUTDPROT`` or
``TSDPROT`` makes its registers and its ``RTC_CR``/``RTC_SCR`` bits
secure-write.  A non-secure write to a protected register or bit is
ignored without notification; reads are always allowed.  A protected
feature's flags go to ``RTC_SMISR`` and the secure outputs, an
unprotected one's to ``RTC_MISR`` and the non-secure outputs: IRQ
output 0 ``RTC_WKUP_ALARM`` (alarm/wakeup), 1 ``RTC_TS``, 2
``RTC_WKUP_ALARM_S``, 3 ``RTC_TS_S``.

Time (user decision 2026-12-25, D5): the calendar runs on the emulated
timeline at the ``ck_spre`` rate from ``RTC_PRER``,
``f(ck_spre) = f(RTCCLK) / ((PREDIV_A+1) * (PREDIV_S+1))`` (RM0436
50.3.5); the SVD reset ``PRER`` 0x007F00FF gives 1 Hz with an LSE
``RTCCLK`` of 32768 Hz.  The model counts ``RTCCLK`` ticks in exact
integer arithmetic from the current calendar's origin (``elapsed_ns *
rtcclk_hz // (divider * 1e9)`` calendar ticks), so a non-default
``PRER`` changes the calendar rate, the subsecond ``SSR`` counter and
the ck_spre wakeup rate, and there is no drift across accesses; the
divisors are ``field + 1`` (minimum 1, so ``PREDIV_A``/``PREDIV_S`` 0
are valid divide-by-1 values, not a zero divisor).  Before every
callback the extension stores the virtual clock in ``handle.vtime_ns``
(U373), and every access, and every expiry of the peripheral's timer,
first brings ``TR``/``DR`` up to it: the calendar jumps by the elapsed
calendar ticks and an enabled alarm whose next match (computed from its
masks, not by stepping) lies in the gap sets its flag.
Initialization mode stops the calendar and leaving it restarts it from
the current clock with the new ``PRER``.  Virtual time advances only
while the VM runs (under icount and lockstep it is the
instruction-count time, so it is deterministic) and is not reset by a
machine reset, so the calendar keeps running over a system reset.

``RTCCLK`` (``qemu:U393``, user decision 2026-12-25: a real RCC clock
model, not a fixed clock): `Rtc` has a qdev clock input ``rtc_ck``
(``CLOCK_INPUTS``, `pyqemu.peripheral` U393).  In the machine it is
connected to the RCC's ``rtc_ck`` output (`pyqemu.machines.stm32mp1.Rcc`:
``RCC_BDCR`` ``RTCSRC``/``RTCCKEN``, ``RCC_RTCDIVR``, the oscillators)
and the RTC is built with ``rtcclk_hz=None``: it follows the input.  At
reset ``RCC_BDCR`` selects no source and gates the clock, so ``RTCCLK``
is 0 Hz until the firmware programs the RCC: the registers stay
accessible, but the calendar, the subsecond counter, the wakeup timer
and the shadow copy (``RSF``) do not advance, ``INITF`` does not follow
``INIT`` (the calendar stops on an ``RTCCLK`` edge) and ``TR``/``DR``/
``PRER`` are not writable (they need ``INITF``), and no alarm or wakeup
timer is armed.  The model keeps one ``RTCCLK`` phase, in 1e-9 cycles
(elapsed ns times Hz, exact for a whole-Hz rate): it advances at the
current rate and, at each change of the input (``clock_changed``:
source, gate, divider or oscillator), keeps the phase reached and
continues at the new rate; the calendar, ``SSR``, the wakeup timer and
the shadow copy are positions on that phase (whole cycles are what
they count), so after the change they continue from where they were,
and the alarm/wakeup timer is re-armed at the instant the new rate
reaches its next event.  With a constant rate this is the elapsed-time
arithmetic of the fixed clock unchanged.  Pure-model tests and the
`stm32mp1_periph_build` scenarios keep a fixed ``rtcclk_hz`` (default
32768, the LSE), which ignores the input; a test of the input path
calls `Rtc.clock_changed` itself or connects the input.

Alarm and wakeup events without an access (U386): after every callback
the model arms the peripheral's timer (``handle.timer_mod_ns``) at the
earliest instant one of them sets a flag that is clear: the next match
of an enabled alarm (``ALRAF``/``ALRBF``; not in initialization mode)
and the next period end of the enabled wakeup timer (``WUTF``), and
cancels it when there is none.  The expiry syncs the calendar and the
wakeup counter, which set the flags, and drives the outputs, so
``RTC_WKUP_ALARM`` (or ``RTC_WKUP_ALARM_S``, SPIs 198/199 per
``RTC_SMCR``) rises when the instant passes, while the guest is idle.
The wakeup timer (``WUTE``) counts from its enable: a period is
``WUT + 1`` cycles of ``RTCCLK``/16, /8, /4 or /2 (``WUCKSEL`` 0xx) or
``WUT + 1`` ``ck_spre`` cycles (10x; 11x adds 2^16 to ``WUT``), with
the same ``PRER``-derived ``ck_spre`` rate as the calendar, and each
period end sets ``WUTF`` (cleared by ``RTC_SCR.CWUTF``); periods are
counted in exact ``RTCCLK`` cycles from the enable without drift.  A
``ck_spre`` wakeup does not count in initialization mode and restarts
at its exit; an ``RTCCLK`` one keeps counting.  The RM0436 forbidden
combination ``WUT=0`` with ``WUCKSEL=011`` is not rejected by the
model: it still counts one period of two ``RTCCLK`` cycles and never
aborts.  A test injects its own ``clock`` (a
callable returning ns) instead of the virtual clock: the timer is then
not armed, `Rtc.next_event_ns` gives the instant it would be armed at,
and `Rtc.timer_expired` runs the expiry by hand.  `Rtc.advance` steps
the calendar by hand (tests), leaving the clock-derived tick counter
unchanged.  The RTC is in the backup domain: a system reset keeps its
registers and the WPR unlock state, clears ``ICSR.INIT``/``INITF``/
``RSF`` (and the ``BYPSHAD=0`` SSR shadow), keeps the live calendar
and re-arms the timer (the extension cancels it at every reset);
`Rtc.backup_reset` restores the SVD reset values, relocks WPR and stops
the wakeup timer, as a backup-domain reset does.

TAMP (`Tamp`, 1 KiB)
--------------------

32 backup registers ``TAMP_BKPnR`` (0x100; the mask-ROM handoff uses
BKP4 magic and BKP5 entry, D74) and the tamper registers.  Backup
domain: a reset keeps every register; `Tamp.backup_reset` restores the
SVD reset values.

TrustZone (RM0436 "TAMP secure protection modes", ``TAMP_SMCR``):
``TAMP_SMCR`` is writable by a secure access only; at its backup-domain
reset (0x80000000) every other register is open to both worlds.
``TAMPDPROT=0`` makes the tamper configuration and interrupt registers
(everything but the backup registers) secure-write, hides
``TAMP_ATOR.PRNG`` from non-secure reads, and moves the tamper
interrupt to ``TAMP_SMISR`` and the secure output.  The backup
registers below ``BKPRWDPROT`` are zone 1 (secure read and write), from
there below ``BKPWDPROT`` zone 2 (secure write), the rest zone 3.  A
non-secure access to a protected register reads 0 or is ignored,
without notification.  GPIO inputs 0-2 are the external tamper pins:
with ``TAMPxE`` an edge to the active level (``TAMPxTRG`` 0: rising,
1: falling) sets ``TAMPxF`` and, unless ``TAMPxNOER``, erases the
backup registers.  ``TAMP_SCR`` clears flags.  IRQ output 0 is
``TAMP`` (non-secure), 1 ``TAMP_S``.  The ETZPC assigns no DECPROT to
TAMP or BSEC: their own protection is all there is (user decision
2026-12-25).

Machine wiring
--------------

`PERIPHERALS` names, per SVD peripheral, the class and, per IRQ output
this (Cortex-A7) instance wires, the SVD interrupt whose number is the
GIC SPI; `python_node` builds the IR node and its IRQ links.  The SVD
numbers are the A7 GIC SPIs of RM0436's interrupt list, except HSEM:
the SVD's only HSEM interrupt is ``HSEM_IT2`` = 125, the M4 NVIC slot,
and RM0436 puts the A7's ``HSEM_IT1`` at GIC SPI 125 too, so output 0
takes that number and ``HSEM_IT2`` stays unwired here.
"""

import datetime
import os
import re
import types
from typing import Any, Callable, Optional

from ..ir import (
    Access, DeviceNode, IRQLink, IRQOutput, IRQRef, PythonImpl,
    RegisterBlock, SchemaError,
)
from ..peripheral import (
    AccessSize, Attrs, LinkPort, MMIORegion, Peripheral,
    PeripheralBusError, PeripheralDecodeError,
)

__all__ = ('BSEC_OTP_WORDS', 'BSEC_OPEN', 'BSEC_CLOSED', 'BSEC_INVALID',
           'DK2_OTP', 'HSEM_COREID_MPU',
           'HSEM_COREID_MCU', 'HSEM_MCU_REQUESTER', 'IPCC_CHANNELS',
           'PERIPHERALS', 'Bsec', 'Hsem', 'HsemProxy', 'Ipcc', 'Rng',
           'Rtc', 'Tamp', 'Tim', 'TIM_SOURCES', 'Lptim', 'alarm_next',
           'regs_init', 'otp_mode', 'otp_text', 'python_node')

_U32 = 0xffff_ffff
_PEEK = Attrs(secure=True)
_MODULE = 'pyqemu.machines.stm32mp1_peripherals'
_HEX = re.compile(r'[0-9a-f]{1,8}\Z')


def _region(name: str, size: int) -> MMIORegion:
    return MMIORegion(name, size, valid=AccessSize(1, 4),
                      impl=AccessSize(1, 4))


def _records(text: object, arity: int, what: str) -> list:
    """Comma-separated ``:``-joined unsigned hex records (as `Rcc`)."""
    if not isinstance(text, str):
        raise TypeError(f'{what}: expected a str, got '
                        f'{type(text).__name__}')
    if not text:
        return []
    out = []
    for rec in text.split(','):
        parts = rec.split(':')
        if len(parts) != arity or not all(_HEX.match(p) for p in parts):
            raise ValueError(f'{what}: bad record {rec!r}')
        out.append(tuple(int(p, 16) for p in parts))
    return out


def _secure(attrs: Any) -> bool:
    return attrs is not None and not attrs.unspecified and \
        bool(attrs.secure)


def _requester(attrs: Any) -> int:
    if attrs is None or attrs.unspecified:
        return 0
    return attrs.requester_id


class _RegFile(Peripheral):
    """
    A table of 32-bit registers (module doc, common rules): ``regs`` is
    the `regs_init` string.  Subclasses override ``_read``/``_write``
    for their special registers and ``_irqs`` for their output levels.
    """

    SIZE = 0x400
    REGIONS: tuple = ()
    #: register name -> RM0436 offset of the special registers
    LAYOUT: tuple = ()
    #: (offset, reset, write mask): RM0436 registers the behaviour needs,
    #: used when the SVD block lacks them
    DEFAULTS: tuple = ()
    #: the IR names of the IRQ outputs, by index
    IRQ_NAMES: tuple = ()

    def __init__(self, regs: str):
        reset, wmask, rmask = {}, {}, {}
        who = type(self).__name__
        for off, value, wm, rm in _records(regs, 4, f'{who} regs'):
            if off % 4 or off >= self.SIZE or off in reset:
                raise ValueError(f'{who} regs: bad register {off:#x}')
            reset[off], wmask[off], rmask[off] = value, wm, rm
        for off, value, wm in self.DEFAULTS:
            if off not in reset:
                reset[off], wmask[off], rmask[off] = value, wm, _U32
        self._reset_v = reset
        self._wmask = wmask
        self._rmask = rmask
        self._v = dict(reset)

    # the register table

    def _get(self, off: int) -> int:
        return self._v.get(off, 0)

    def _store(self, off: int, value: int, lane: int) -> None:
        if off in self._wmask:
            m = lane & self._wmask[off]
            self._v[off] = (self._v[off] & ~m) | (value & m)

    def _read(self, off: int, attrs: Any) -> int:
        return self._v.get(off, 0) & self._rmask.get(off, 0)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        self._store(off, value, lane)

    def _irqs(self) -> tuple:
        return ()

    def _drive(self) -> None:
        handle = self.handle
        if handle is None:
            return
        for n, level in enumerate(self._irqs()):
            handle.set_irq(n, level)

    def _table_reset(self) -> None:
        self._v = dict(self._reset_v)

    # Peripheral

    def peek(self, offset: int) -> int:
        """The 32-bit register at ``offset`` as a secure read sees it
        (with its read side effects: do not peek RLR or RNG_DR)."""
        return self._read(offset & ~3, _PEEK) & _U32

    def read(self, region: int, offset: int, size: int, attrs) -> int:
        word, shift = offset & ~3, 8 * (offset & 3)
        value = self._read(word, attrs)
        self._drive()
        return (value >> shift) & ((1 << (8 * size)) - 1)

    def write(self, region: int, offset: int, value: int, size: int,
              attrs) -> None:
        word, shift = offset & ~3, 8 * (offset & 3)
        lane = (((1 << (8 * size)) - 1) << shift) & _U32
        self._write(word, (value << shift) & lane, lane, attrs)
        self._drive()


def _check_layout(cls: type, block: RegisterBlock) -> None:
    for name, off in cls.LAYOUT:
        r = next((x for x in block.registers if x.name == name), None)
        if r is not None and r.offset != off:
            raise SchemaError(f'{block.peripheral}: SVD register {name} at '
                              f'{r.offset:#x}, the model has it at '
                              f'{off:#x}', at=f'{block.peripheral}.{name}')


def _masks(reg) -> tuple:
    width = (1 << reg.width) - 1
    writable = (Access.RW, Access.WO, Access.WRITE_ONCE, Access.RW_ONCE)
    covered = wmask = 0
    for f in reg.fields:
        m = ((1 << f.width) - 1) << f.lsb
        covered |= m
        if f.access in writable:
            wmask |= m
    if reg.access in writable:
        wmask |= width & ~covered
    rmask = 0 if reg.access is Access.WO else width
    return wmask & width, rmask


def regs_init(block: RegisterBlock, size: int) -> str:
    """
    The ``regs`` init string of a `_RegFile` from the SVD ``block``:
    ``OFF:RESET:WMASK:RMASK`` records of every register.  A register
    narrower than 32 bits (U472: the SVD's 16-bit TIM15 registers) is
    the low bits of its word, the rest reading 0 and not writable.  A
    register that is not a top-level register of at most 32 bits at a
    word offset inside ``size`` bytes is `SchemaError`.
    """
    recs = []
    for r in sorted(block.registers, key=lambda x: x.offset):
        if r.width not in (8, 16, 32) or r.offset % 4 or \
                r.offset >= size or r.cluster_path:
            raise SchemaError(f'{block.peripheral}: register {r.name} is '
                              f'not a top-level register of at most 32 '
                              f'bits at a word offset of the '
                              f'{size:#x}-byte block',
                              at=f'{block.peripheral}.{r.name}')
        wm, rm = _masks(r)
        recs.append(f'{r.offset:x}:{r.reset & _U32:x}:{wm:x}:{rm:x}')
    return ','.join(recs)


# --- BSEC -------------------------------------------------------------------

BSEC_OTP_WORDS = 96
_B_LOWER = 32
#: the OTP modes (`Bsec.mode`)
BSEC_OPEN, BSEC_CLOSED, BSEC_INVALID = 'open', 'closed', 'invalid'
#: (word, value): the MP157C-DK2 OTP profile (module doc)
DK2_OTP = (
    (0, 0x0000_0005),       # CFG0: OTP-SECURED open_device (0xxx1x1)
    (1, 0x0000_0000),       # RPN: STM32MP157C with DEV_ID 0x500
    (13, 0x4551_5950),      # UID: synthetic, "PYQE" (little-endian)
    (14, 0x0000_554D),      # UID: synthetic, "MU"
    (15, 0x0000_0001),      # UID: synthetic serial 1
    (16, 0x1000_0000),      # package AC (TFBGA361), bits 29:27 = 2
    (59, 0x1272_2301),      # board id: MB1272 var 2 rev C BOM 1
)

_B_CONF, _B_CTRL, _B_WRDATA, _B_STATUS = 0x0, 0x4, 0x8, 0xC
_B_LOCKR, _B_DEN = 0x10, 0x14
_B_WRLOCK, _B_SPLOCK, _B_SWLOCK, _B_SRLOCK = 0x4C, 0x64, 0x7C, 0x94
_B_DATA = 0x200
_B_PWRUP = 1 << 0
_B_ADDR, _B_PROG, _B_LOCK = 0x7F, 1 << 8, 1 << 9
_B_SECURE, _B_INVALID, _B_PROGFAIL, _B_PWRON = 1 << 0, 1 << 2, 1 << 4, \
    1 << 5
#: BSEC_OTP_LOCK: OTP (no upper reload), ROMLOCK, DENREG, GPLOCK
_B_L_OTP, _B_L_DENREG, _B_L_GPLOCK, _B_L_MASK = 1 << 0, 1 << 2, 1 << 4, \
    0x17
#: BSEC_DENABLE on an open device: DBGEN, NIDEN, DEVICEEN
_B_DEN_OPEN, _B_DEN_MASK = 0xE, 0x6FE
_B_LOCKWORDS = 3


def otp_text(profile: tuple = DK2_OTP) -> str:
    """The `Bsec` ``otp`` init string of ``(word, value)`` pairs."""
    return ','.join(f'{w:x}:{v:x}' for w, v in profile)


def otp_mode(cfg0: int) -> str:
    """The OTP mode of fuse word 0 (module doc, RM0436 OTP modes)."""
    b = [cfg0 >> n & 1 for n in range(7)]
    if (b[2] and b[0]) or (b[5] and b[3]) or (b[3] and b[2]) or \
            (b[5] and b[0]):
        return BSEC_CLOSED if b[6] else BSEC_OPEN
    return BSEC_INVALID


class Bsec(_RegFile):
    """The STM32MP15x BSEC (module doc)."""

    SIZE = 0x1000
    REGIONS = (_region('bsec', 0x1000),)
    LAYOUT = (('BSEC_OTP_CONFIG', _B_CONF), ('BSEC_OTP_CONTROL', _B_CTRL),
              ('BSEC_OTP_WRDATA', _B_WRDATA), ('BSEC_OTP_STATUS', _B_STATUS),
              ('BSEC_OTP_LOCK', _B_LOCKR), ('BSEC_DENABLE', _B_DEN),
              ('BSEC_OTP_WRLOCK0', _B_WRLOCK),
              ('BSEC_OTP_SPLOCK0', _B_SPLOCK),
              ('BSEC_OTP_SWLOCK0', _B_SWLOCK),
              ('BSEC_OTP_SRLOCK0', _B_SRLOCK), ('BSEC_OTP_DATA0', _B_DATA))
    DEFAULTS = ((_B_CONF, 0xE, 0x1FF), (_B_CTRL, 0, 0x37F),
                (_B_WRDATA, 0, _U32), (0xB4, 0, _U32))
    _STICKY = (_B_SPLOCK, _B_SWLOCK, _B_SRLOCK)

    def __init__(self, regs: str, otp: str = ''):
        super().__init__(regs)
        fuse = [0] * BSEC_OTP_WORDS
        for word, value in _records(otp, 2, 'Bsec otp'):
            if word >= BSEC_OTP_WORDS:
                raise ValueError(f'Bsec otp: no OTP word {word}')
            fuse[word] = value
        self._fuse = fuse            # non-volatile: kept across reset
        self._perm = 0               # permanent locks, one bit per word
        self.reset(None)

    def reset(self, kind) -> None:
        self._table_reset()
        for k in range(_B_LOCKWORDS):
            for base in self._STICKY:
                self._v[base + 4 * k] = self._reset_v.get(base + 4 * k, 0)
        self.mode = otp_mode(self._fuse[0])
        self._shadow = list(self._fuse)
        if self.mode == BSEC_INVALID:
            self._shadow[_B_LOWER:] = [0] * (BSEC_OTP_WORDS - _B_LOWER)
        self._lockr = 0
        self._den = _B_DEN_OPEN if self.mode == BSEC_OPEN else 0
        self._progfail = False

    def _lock_bit(self, base: int, word: int) -> bool:
        return bool(self._v[base + 4 * (word // 32)] >> (word % 32) & 1)

    def _locked(self, word: int) -> bool:
        return bool(self._perm >> word & 1)

    @staticmethod
    def _sticky(off: int) -> bool:
        return any(b <= off < b + 4 * _B_LOCKWORDS for b in Bsec._STICKY)

    def _deny(self, off: int, write: bool, attrs: Any) -> None:
        """RM0436 BSEC TrustZone access permissions: SLVERR if denied."""
        secure = _secure(attrs)
        shadow = _B_DATA <= off < _B_DATA + 4 * BSEC_OTP_WORDS
        upper = shadow and off >= _B_DATA + 4 * _B_LOWER
        if self.mode == BSEC_INVALID:
            ok = not write and not shadow and secure
        elif write:
            ok = secure
        else:
            ok = secure or not upper
        if not ok:
            raise PeripheralBusError(
                f'BSEC: {"write" if write else "read"} at {off:#x} denied '
                f'({"secure" if secure else "non-secure"}, {self.mode})')

    def _read(self, off: int, attrs: Any) -> int:
        self._deny(off, False, attrs)
        if off == _B_STATUS:
            st = _B_INVALID if self.mode == BSEC_INVALID else _B_SECURE
            if self._get(_B_CONF) & _B_PWRUP:
                st |= _B_PWRON
            if self._progfail:
                st |= _B_PROGFAIL
            return st
        if off == _B_LOCKR:
            return self._lockr
        if off == _B_DEN:
            return self._den
        if _B_DATA <= off < _B_DATA + 4 * BSEC_OTP_WORDS:
            return self._shadow[(off - _B_DATA) // 4]
        if _B_WRLOCK <= off < _B_WRLOCK + 4 * _B_LOCKWORDS:
            return (self._perm >> (8 * (off - _B_WRLOCK))) & _U32
        if self._sticky(off):
            return self._v[off]
        return super()._read(off, attrs)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        self._deny(off, True, attrs)
        if _B_DATA <= off < _B_DATA + 4 * BSEC_OTP_WORDS:
            word = (off - _B_DATA) // 4
            if not self._lock_bit(_B_SWLOCK, word):
                old = self._shadow[word]
                self._shadow[word] = (old & ~lane) | value
            return
        if self._sticky(off):
            self._v[off] |= value          # sticky: set only
            return
        if off == _B_LOCKR:
            self._lockr |= value & _B_L_MASK
            return
        if off == _B_DEN:
            if not self._lockr & _B_L_DENREG:
                self._den = ((self._den & ~lane) | value) & _B_DEN_MASK
            return
        if off == _B_STATUS or \
                _B_WRLOCK <= off < _B_WRLOCK + 4 * _B_LOCKWORDS:
            return
        self._store(off, value, lane)
        if off == _B_CTRL:
            self._operate(self._get(_B_CTRL))

    def _operate(self, ctrl: int) -> None:
        if not self._get(_B_CONF) & _B_PWRUP:
            return
        addr = ctrl & _B_ADDR
        data = self._get(_B_WRDATA)
        if ctrl & _B_PROG and ctrl & _B_LOCK:
            if self._lockr & _B_L_GPLOCK:
                self._progfail = True
            else:
                self._permanent_lock(addr, data)
        elif ctrl & _B_PROG:
            if addr >= BSEC_OTP_WORDS or self._locked(addr) or \
                    self._lockr & _B_L_GPLOCK or \
                    self._lock_bit(_B_SPLOCK, addr):
                self._progfail = True
            else:
                self._fuse[addr] |= data
                self._progfail = False
        elif not ctrl & _B_LOCK and addr < BSEC_OTP_WORDS and \
                not self._lock_bit(_B_SRLOCK, addr) and \
                not (addr >= _B_LOWER and self._lockr & _B_L_OTP):
            self._shadow[addr] = self._fuse[addr]

    def _permanent_lock(self, addr: int, data: int) -> None:
        if addr < 4:
            for j in range(8):
                if data >> (2 * j) & 3 == 3:
                    self._perm |= 1 << (8 * addr + j)
        elif addr < 8:
            for j in range(16):
                if data >> j & 1:
                    self._perm |= 1 << (32 + 16 * (addr - 4) + j)
        else:
            self._progfail = True

    def fuse(self, word: int) -> int:
        """The fused value of OTP ``word`` (not the shadow)."""
        return self._fuse[word]


# --- HSEM -------------------------------------------------------------------

HSEM_SEMAPHORES = 32
#: HSEM core ids (RM0436 HSEM_HWCFGR2): the MPU (both Cortex-A7 cores)
#: and the MCU (Cortex-M4)
HSEM_COREID_MPU = 1
HSEM_COREID_MCU = 2
#: the requester_id that marks an MCU access (the ``mcu`` port template)
HSEM_MCU_REQUESTER = 2
_H_R, _H_RLR, _H_C1, _H_CR, _H_KEYR = 0x0, 0x80, 0x100, 0x140, 0x144
_H_IER, _H_ICR, _H_ISR, _H_MISR = 0x0, 0x4, 0x8, 0xC
_H_LOCK = 1 << 31


class Hsem(_RegFile):
    """The STM32MP15x HSEM, the owner instance (module doc)."""

    REGIONS = (_region('hsem', 0x400),)
    IRQ_OUTPUTS = 2
    IRQ_NAMES = ('hsem_it1', 'hsem_it2')
    LINK_PORTS = (
        LinkPort('mcu', 'mmio', 'in', region='hsem',
                 attrs=Attrs(requester_id=HSEM_MCU_REQUESTER)),
        LinkPort('mcu_irq', 'irq', 'out', 1),
    )
    LAYOUT = (('HSEM_R0', _H_R), ('HSEM_RLR0', _H_RLR),
              ('HSEM_C1IER', _H_C1), ('HSEM_CR', _H_CR),
              ('HSEM_KEYR', _H_KEYR))

    def __init__(self, regs: str):
        super().__init__(regs)
        # the level last sent on mcu_irq: a reset sends the drop
        self._mcu_level = False
        self.reset(None)

    def reset(self, kind) -> None:
        self._table_reset()
        self._sem = [None] * HSEM_SEMAPHORES
        self._ier = [0, 0]
        self._isr = [0, 0]
        self._key = 0
        self._drive()

    @staticmethod
    def coreid(attrs: Any) -> int:
        """The HSEM core id of an access's master (module doc)."""
        if _requester(attrs) == HSEM_MCU_REQUESTER:
            return HSEM_COREID_MCU
        return HSEM_COREID_MPU

    def _value(self, n: int) -> int:
        s = self._sem[n]
        return 0 if s is None else _H_LOCK | s[0] << 8 | s[1]

    def _free(self, n: int) -> None:
        self._sem[n] = None
        self._isr[0] |= 1 << n
        self._isr[1] |= 1 << n

    def _irqs(self) -> tuple:
        return tuple(bool(self._isr[c] & self._ier[c]) for c in (0, 1))

    def _drive(self) -> None:
        super()._drive()
        mcu = self._irqs()[1]
        if self.handle is not None and mcu != self._mcu_level:
            self._mcu_level = mcu
            self.handle.set_level('mcu_irq', 0, mcu)

    def _read(self, off: int, attrs: Any) -> int:
        if off < _H_RLR:
            return self._value(off // 4)
        if off < _H_C1:
            n = (off - _H_RLR) // 4
            if self._sem[n] is None:
                self._sem[n] = (self.coreid(attrs), 0)
            return self._value(n)
        if _H_C1 <= off < _H_C1 + 0x20:
            c, reg = (off - _H_C1) // 0x10, off & 0xF
            return {_H_IER: self._ier[c], _H_ICR: 0,
                    _H_ISR: self._isr[c],
                    _H_MISR: self._isr[c] & self._ier[c]}[reg]
        if off == _H_CR:
            return 0
        if off == _H_KEYR:
            return self._key
        return super()._read(off, attrs)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        if off < _H_RLR:
            n = off // 4
            core, proc = value >> 8 & 0xF, value & 0xFF
            if core != self.coreid(attrs):
                return
            if value & _H_LOCK:
                if self._sem[n] is None:
                    self._sem[n] = (core, proc)
            elif self._sem[n] == (core, proc):
                self._free(n)
        elif _H_C1 <= off < _H_C1 + 0x20:
            c, reg = (off - _H_C1) // 0x10, off & 0xF
            if reg == _H_IER:
                self._ier[c] = (self._ier[c] & ~lane) | value
            elif reg == _H_ICR:
                self._isr[c] &= ~value
        elif off == _H_CR:
            if value >> 16 == self._key >> 16:
                core = value >> 8 & 0xF
                for n, s in enumerate(self._sem):
                    if s is not None and s[0] == core:
                        self._free(n)
        elif off == _H_KEYR:
            self._key = ((self._key & ~lane) | value) & 0xFFFF_0000
        elif off >= _H_C1:
            self._store(off, value, lane)

    def semaphore(self, n: int) -> tuple | None:
        """(COREID, PROCID) of the owner of semaphore n, or None."""
        return self._sem[n]


class HsemProxy(Peripheral):
    """
    The HSEM as a non-owner instance (the M4's, after A7 boot) sees it
    (module doc): region ``hsem`` is a synchronous blocking proxy of the
    owner's ``mcu`` port (its accesses never reach ``read``/``write``);
    IRQ output 0 follows the owner's ``mcu_irq`` events on the ``irq``
    port.
    """

    REGIONS = (_region('hsem', 0x400),)
    IRQ_OUTPUTS = 1
    LINK_PORTS = (LinkPort('hsem', 'mmio', 'out', region='hsem', sync=True),
                  LinkPort('irq', 'irq', 'in', 1))

    def reset(self, kind) -> None:
        pass

    def read(self, region, offset, size, attrs):
        raise PeripheralDecodeError('the HSEM proxy region reached Python')

    def write(self, region, offset, value, size, attrs):
        raise PeripheralDecodeError('the HSEM proxy region reached Python')

    def link_event(self, port, line, level, vtime_ns, applied_ns):
        if port == 'irq' and self.handle is not None:
            self.handle.set_irq(0, level)


# --- IPCC -------------------------------------------------------------------

IPCC_CHANNELS = 6
_I_CR, _I_MR, _I_SCR, _I_SR, _I_HWCFGR = 0x0, 0x4, 0x8, 0xC, 0x3F0
_I_CH = (1 << IPCC_CHANNELS) - 1
_I_RXOIE, _I_TXFIE = 1 << 0, 1 << 16


class Ipcc(_RegFile):
    """The STM32MP15x IPCC, both processors' halves (module doc)."""

    REGIONS = (_region('ipcc', 0x400),)
    IRQ_OUTPUTS = 4
    IRQ_NAMES = ('ipcc_rx0', 'ipcc_tx0', 'ipcc_rx1', 'ipcc_tx1')
    LAYOUT = (('IPCC_C1CR', 0x0), ('IPCC_C1MR', 0x4), ('IPCC_C1SCR', 0x8),
              ('IPCC_C1TOC2SR', 0xC), ('IPCC_C2CR', 0x10),
              ('IPCC_C2MR', 0x14), ('IPCC_C2SCR', 0x18),
              ('IPCC_C2TOC1SR', 0x1C), ('IPCC_HWCFGR', _I_HWCFGR))
    DEFAULTS = ((_I_CR, 0, 0x0001_0001), (_I_MR, _U32, 0x003F_003F),
                (_I_CR + 0x10, 0, 0x0001_0001),
                (_I_MR + 0x10, _U32, 0x003F_003F))

    def __init__(self, regs: str):
        super().__init__(regs)
        self.reset(None)

    def reset(self, kind) -> None:
        self._table_reset()
        self._flags = [0, 0]         # C1TOC2SR, C2TOC1SR
        self._drive()

    def _irqs(self) -> tuple:
        out = []
        for p in (0, 1):
            cr, mr = self._get(_I_CR + 0x10 * p), self._get(_I_MR + 0x10 * p)
            rx = self._flags[1 - p] & ~mr & _I_CH
            tx = ~self._flags[p] & ~(mr >> 16) & _I_CH
            out += [bool(cr & _I_RXOIE and rx), bool(cr & _I_TXFIE and tx)]
        return tuple(out)

    def _read(self, off: int, attrs: Any) -> int:
        if off in (_I_SCR, _I_SCR + 0x10):
            return 0
        if off in (_I_SR, _I_SR + 0x10):
            return self._flags[off // 0x10]
        if off == _I_HWCFGR:
            return (self._get(off) & ~0xFF) | IPCC_CHANNELS
        return super()._read(off, attrs)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        if off in (_I_SCR, _I_SCR + 0x10):
            p = off // 0x10
            self._flags[1 - p] &= ~(value & _I_CH)
            self._flags[p] |= value >> 16 & _I_CH
        elif off in (_I_SR, _I_SR + 0x10, _I_HWCFGR):
            return
        else:
            self._store(off, value, lane)


# --- RNG --------------------------------------------------------------------

_R_CR, _R_SR, _R_DR = 0x0, 0x4, 0x8
_R_RNGEN, _R_IE = 1 << 2, 1 << 3
_R_DRDY, _R_SECS, _R_ERR = 1 << 0, 1 << 2, (1 << 5) | (1 << 6)
_R_SEIS = 1 << 6


class Rng(_RegFile):
    """The STM32MP15x RNG1/RNG2 over the host's entropy (module doc)."""

    REGIONS = (_region('rng', 0x400),)
    IRQ_OUTPUTS = 1
    IRQ_NAMES = ('rng',)
    LAYOUT = (('RNG_CR', _R_CR), ('RNG_SR', _R_SR), ('RNG_DR', _R_DR))
    DEFAULTS = ((_R_CR, 0, 0x2C),)

    def __init__(self, regs: str,
                 source: Optional[Callable[[int], bytes]] = None):
        super().__init__(regs)
        if source is not None and not callable(source):
            raise TypeError('Rng source: expected a callable or None')
        #: n -> n random bytes; the host's CSPRNG unless injected
        self.source = os.urandom if source is None else source
        self.reset(None)

    def reset(self, kind) -> None:
        self._table_reset()
        self._err = 0
        self._secs = False
        self._drive()

    def _status(self) -> int:
        st = _R_DRDY if self._get(_R_CR) & _R_RNGEN and not self._secs \
            else 0
        return st | (_R_SECS if self._secs else 0) | self._err

    def _irqs(self) -> tuple:
        return (bool(self._get(_R_CR) & _R_IE and self._status()),)

    def _draw(self) -> int:
        try:
            for _ in range(8):
                data = self.source(4)
                if not isinstance(data, (bytes, bytearray)) or \
                        len(data) != 4:
                    break
                value = int.from_bytes(data, 'little')
                if value:
                    self._secs = False
                    return value
        except Exception:  # pylint: disable=broad-except
            pass
        # no usable data: a seed error, as on the part
        self._secs = True
        self._err |= _R_SEIS
        return 0

    def _read(self, off: int, attrs: Any) -> int:
        if off == _R_SR:
            return self._status()
        if off == _R_DR:
            if not self._get(_R_CR) & _R_RNGEN:
                return 0
            return self._draw()
        return super()._read(off, attrs)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        if off == _R_SR:
            self._err &= value | ~(lane & _R_ERR)
        elif off != _R_DR:
            self._store(off, value, lane)


# --- TIM --------------------------------------------------------------------

_M_CR1, _M_SMCR, _M_DIER, _M_SR, _M_EGR = 0x0, 0x8, 0xC, 0x10, 0x14
_M_CCMR1, _M_CCER, _M_CNT, _M_PSC, _M_ARR = 0x18, 0x20, 0x24, 0x28, 0x2C
_M_CCR1, _M_TISEL = 0x34, 0x68
_M_CEN = 1 << 0
_M_UIF, _M_CC1IF, _M_CC1OF = 1 << 0, 1 << 1, 1 << 9
_M_CC1G, _M_UG = 1 << 1, 1 << 0
_M_CC1E = 1 << 0
#: SMCR: SMS[2:0] | SMS[3] (bit 16), TS[2:0] (bits 6:4) | TS[4:3]
#: (bits 21:20); the reset mode on TI1FP1
_M_SMS_MASK, _M_TS_MASK = 0x0001_0007, 0x0030_0070
_M_SMS_RESET, _M_TS_TI1FP1 = 0x4, 0x5 << 4
#: the registers whose write changes the counting or capture: the
#: counter value is kept and the edge phase restarts (module doc)
_M_CONFIG = (_M_CR1, _M_SMCR, _M_CCMR1, _M_CCER, _M_CNT, _M_PSC, _M_ARR,
             _M_TISEL)
#: the number of internal clock sources a `Tim` can select
TIM_SOURCES = 4


class Tim(_RegFile):
    """
    The STM32MP15x general-purpose timer's counter and channel-1 input
    capture of an internal clock (module doc).  ``tisel`` is the
    ``SEL:SRC:DIV`` table (hex); ``clock`` (not an IR init value) is a
    callable giving the time in ns, None (the machine's case) the
    virtual clock the extension hands to each callback.
    """

    REGIONS = (_region('tim', 0x400),)
    CLOCK_INPUTS = ('ker_ck',) + tuple(f'ti_src{i}'
                                       for i in range(TIM_SOURCES))
    LAYOUT = (('TIM15_CR1', _M_CR1), ('TIMx_SMCR', _M_SMCR),
              ('TIM15_DIER', _M_DIER), ('TIM15_SR', _M_SR),
              ('TIMx_EGR', _M_EGR), ('TIMx_CCMR1_Output', _M_CCMR1),
              ('TIM15_CCER', _M_CCER), ('TIM15_CNT', _M_CNT),
              ('TIM15_PSC', _M_PSC), ('TIM15_ARR', _M_ARR),
              ('TIM15_CCR1', _M_CCR1), ('TIM15_TISEL', _M_TISEL))
    #: RM0436 reset values and write masks of the registers the model
    #: needs, used when the SVD block lacks them
    DEFAULTS = ((_M_CR1, 0, 0xB8F), (_M_SMCR, 0, 0x0031_FFF7),
                (_M_DIER, 0, 0x67E7), (_M_SR, 0, 0x6E7),
                (_M_CCMR1, 0, 0x0101_FFFF), (_M_CCER, 0, 0xBF),
                (_M_CNT, 0, 0xFFFF), (_M_PSC, 0, 0xFFFF),
                (_M_ARR, 0xFFFF, 0xFFFF), (_M_CCR1, 0, 0xFFFF),
                (_M_TISEL, 0, 0x0F0F))

    def __init__(self, regs: str, tisel: str = '',
                 clock: Optional[Callable[[], int]] = None):
        super().__init__(regs)
        if clock is not None and not callable(clock):
            raise TypeError('Tim clock: expected a callable or None')
        table = {}
        for sel, src, div in _records(tisel, 3, 'Tim tisel'):
            if not 0 < sel <= 0xF or sel in table or \
                    src >= TIM_SOURCES or not div:
                raise ValueError(f'Tim tisel: bad record '
                                 f'{sel:x}:{src:x}:{div:x}')
            table[sel] = (src, div)
        self._tisel = types.MappingProxyType(table)
        self._clock = clock
        self._hz = dict.fromkeys(self.CLOCK_INPUTS, 0)
        self.reset(None)

    # the inputs and the time base

    def _now(self) -> int:
        if self._clock is not None:
            return int(self._clock())
        handle = self.handle
        return handle.vtime_ns if handle is not None else 0

    def realize(self) -> None:
        self._follow_inputs()

    def _follow_inputs(self) -> None:
        handle = self.handle
        if handle is None:
            return
        for name in self.CLOCK_INPUTS:
            try:
                self._hz[name] = handle.clock_hz(name)
            except KeyError:
                pass

    def clock_changed(self, name: str, hz: int) -> None:
        """A clock input changed: count up to now at the old rate, then
        continue at the new one (the edge phase restarts)."""
        if name in self._hz:
            self._reanchor()
            self._hz[name] = max(int(hz), 0)

    def reset(self, kind) -> None:
        self._table_reset()
        self._follow_inputs()
        # the counter value at the anchor time, and the captures counted
        # since the anchor (module doc)
        self._cnt0 = 0
        self._anchor = self._now()
        self._caps = 0

    def _running(self) -> bool:
        return bool(self._get(_M_CR1) & _M_CEN) and self._hz['ker_ck'] > 0

    def _source(self) -> Optional[tuple]:
        """(Hz, divider) of the clock TI1 follows, or None (no edge)."""
        entry = self._tisel.get(self._get(_M_TISEL) & 0xF)
        if entry is None:
            return None
        hz = self._hz[f'ti_src{entry[0]}']
        return (hz, entry[1]) if hz > 0 else None

    def _capturing(self) -> bool:
        return self._running() and self._get(_M_CCER) & _M_CC1E and \
            self._get(_M_CCMR1) & 3 == 1

    def _reset_mode(self) -> bool:
        smcr = self._get(_M_SMCR)
        return smcr & _M_SMS_MASK == _M_SMS_RESET and \
            smcr & _M_TS_MASK == _M_TS_TI1FP1

    def _counts(self, ns: int, den: int = 1) -> int:
        """Counter clocks in ns / den ns of running time (exact: one
        floor of the rational, U472 review)."""
        return ns * self._hz['ker_ck'] // \
            (_NS * den * ((self._get(_M_PSC) & 0xFFFF) + 1))

    def _edges(self, ns: int, src: tuple) -> int:
        """TI1 edges in ns after the anchor."""
        hz, div = src
        return ns * hz // (div * _NS)

    def _edge_ns(self, k: int, src: tuple) -> tuple:
        """The time of TI1 edge k after the anchor, exact: (numerator
        ns, denominator)."""
        hz, div = src
        return k * div * _NS, hz

    def _wrap(self, value: int) -> int:
        return value % ((self._get(_M_ARR) & 0xFFFF) + 1)

    def _cnt_at(self, ns: int) -> int:
        """The counter ns after the anchor (running)."""
        src = self._source()
        if self._reset_mode() and src is not None:
            k = self._edges(ns, src)
            if k:
                num, den = self._edge_ns(k, src)
                return self._wrap(self._counts(ns * den - num, den))
        return self._wrap(self._cnt0 + self._counts(ns))

    def _cnt(self, now: int) -> int:
        if not self._running():
            return self._cnt0
        return self._cnt_at(now - self._anchor)

    def _sync(self, now: int) -> None:
        """Latch the captures that happened up to now."""
        src = self._source()
        if not self._capturing() or src is None:
            return
        per = 1 << (self._get(_M_CCMR1) >> 2 & 3)
        caps = self._edges(now - self._anchor, src) // per
        if caps <= self._caps:
            return
        sr = self._get(_M_SR)
        if sr & _M_CC1IF or caps - self._caps > 1:
            sr |= _M_CC1OF
        k = caps * per
        if self._reset_mode():
            # the counter restarted at the edge before: one TI1 period
            value = self._wrap(self._counts(*self._edge_ns(1, src)))
        else:
            value = self._wrap(self._cnt0 +
                               self._counts(*self._edge_ns(k, src)))
        self._v[_M_CCR1] = value
        self._v[_M_SR] = sr | _M_CC1IF
        self._caps = caps

    def _reanchor(self, cnt: Optional[int] = None) -> None:
        """Count up to now, keep the counter value (or set ``cnt``) and
        restart the edge phase."""
        now = self._now()
        self._sync(now)
        self._cnt0 = self._cnt(now) if cnt is None else cnt & 0xFFFF
        self._anchor = now
        self._caps = 0

    # the registers

    def _read(self, off: int, attrs: Any) -> int:
        self._sync(self._now())
        if off == _M_CNT:
            return self._cnt(self._now())
        if off == _M_CCR1:
            value = self._get(_M_CCR1)
            if self._get(_M_CCMR1) & 3:
                self._v[_M_SR] = self._get(_M_SR) & ~_M_CC1IF
            return value
        return super()._read(off, attrs)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        now = self._now()
        self._sync(now)
        if off == _M_SR:
            # rc_w0: a 0 written to a flag of the lane clears it
            self._v[_M_SR] = self._get(_M_SR) & (value | ~lane)
        elif off == _M_EGR:
            if value & _M_UG:
                self._reanchor(0)
                self._v[_M_SR] = self._get(_M_SR) | _M_UIF
            if value & _M_CC1G and self._get(_M_CCER) & _M_CC1E:
                sr = self._get(_M_SR)
                if sr & _M_CC1IF:
                    sr |= _M_CC1OF
                self._v[_M_CCR1] = self._cnt(now)
                self._v[_M_SR] = sr | _M_CC1IF
        elif off == _M_CCR1:
            if not self._get(_M_CCMR1) & 3:
                self._store(off, value, lane)
        elif off == _M_CNT:
            cnt = self._cnt(now)
            m = lane & 0xFFFF
            self._reanchor((cnt & ~m) | (value & m))
        elif off in _M_CONFIG:
            self._reanchor()
            self._store(off, value, lane)
        else:
            self._store(off, value, lane)


# --- LPTIM ------------------------------------------------------------------

_L_ISR, _L_ICR, _L_IER, _L_CFGR, _L_CR = 0x0, 0x4, 0x8, 0xC, 0x10
_L_CMP, _L_ARR, _L_CNT = 0x14, 0x18, 0x1C
_L_CMPM, _L_ARRM, _L_CMPOK, _L_ARROK = 1 << 0, 1 << 1, 1 << 3, 1 << 4
#: the ISR/ICR/IER flag bits (CMPM, ARRM, EXTTRIG, CMPOK, ARROK, UP,
#: DOWN)
_L_FLAGS = 0x7F
_L_ENABLE, _L_SNGSTRT, _L_CNTSTRT, _L_COUNTRST = 1 << 0, 1 << 1, 1 << 2, \
    1 << 3
_L_PRESC_LSB, _L_PRESC_MASK = 9, 0x7 << 9
#: the RM0436 bits of the registers the model gives behaviour: a write
#: never stores a reserved bit, whatever write mask the SVD block gives
#: (ST's SVD leaves the reserved bits of a read-write register writable)
_L_RM_BITS = types.MappingProxyType({
    _L_IER: _L_FLAGS, _L_CFGR: 0x01FE_EEDF, _L_CR: 0x1F,
    _L_CMP: 0xFFFF, _L_ARR: 0xFFFF})


class Lptim(_RegFile):
    """
    The STM32MP15x low-power timer's internally clocked up-counter and
    its compare/autoreload matches and interrupt (module doc).
    ``clock`` (not an IR init value) is a callable giving the time in
    ns, None (the machine's case) the virtual clock the extension hands
    to each callback; ``ker_ck`` is the counter's kernel clock input.
    """

    REGIONS = (_region('lptim', 0x400),)
    IRQ_OUTPUTS = 1
    IRQ_NAMES = ('lptim',)
    CLOCK_INPUTS = ('ker_ck',)
    LAYOUT = (('LPTIM_ISR', _L_ISR), ('LPTIM_ICR', _L_ICR),
              ('LPTIM_IER', _L_IER), ('LPTIM_CFGR', _L_CFGR),
              ('LPTIM_CR', _L_CR), ('LPTIM_CMP', _L_CMP),
              ('LPTIM_ARR', _L_ARR), ('LPTIM_CNT', _L_CNT))
    #: RM0436 reset values and write masks of the registers the model
    #: needs, used when the SVD block lacks them
    DEFAULTS = tuple((off, 1 if off == _L_ARR else 0, bits)
                     for off, bits in _L_RM_BITS.items())

    def __init__(self, regs: str,
                 clock: Optional[Callable[[], int]] = None):
        super().__init__(regs)
        if clock is not None and not callable(clock):
            raise TypeError('Lptim clock: expected a callable or None')
        self._clock = clock
        self._hz = 0
        self.reset(None)

    # the input and the time base

    def _now(self) -> int:
        if self._clock is not None:
            return int(self._clock())
        handle = self.handle
        return int(handle.vtime_ns) if handle is not None else 0

    def realize(self) -> None:
        self._follow_input()
        self._rearm()

    def _follow_input(self) -> None:
        handle = self.handle
        if handle is None:
            return
        try:
            self._hz = max(int(handle.clock_hz('ker_ck')), 0)
        except KeyError:
            pass

    def clock_changed(self, name: str, hz: int) -> None:
        """The kernel clock changed: count up to now at the old rate,
        then continue at the new one."""
        if name == 'ker_ck':
            now = self._now()
            self._sync(now)
            self._reanchor_at(now)
            self._hz = max(int(hz), 0)
            self._drive()

    def reset(self, kind) -> None:
        self._table_reset()
        self._follow_input()
        self._isr = 0
        # the counting state: None (stopped), else 'single' or
        # 'continuous'; the counter reads _cnt0 at clock time _anchor,
        # and _done counter clocks were counted since
        self._mode: Optional[str] = None
        self._cnt0 = 0
        self._anchor = self._now()
        self._done = 0
        self._drive()

    def _top(self) -> int:
        return self._get(_L_ARR) & 0xFFFF

    def _cmp(self) -> int:
        return self._get(_L_CMP) & 0xFFFF

    def _div(self) -> int:
        return 1 << ((self._get(_L_CFGR) & _L_PRESC_MASK) >> _L_PRESC_LSB)

    def _clocks(self, ns: int) -> int:
        """Counter clocks in ns of running time (exact floor)."""
        return ns * self._hz // (_NS * self._div())

    def _clock_ns(self, k: int) -> int:
        """The earliest ns after the anchor at which k counter clocks
        were counted (exact ceiling)."""
        den = self._hz
        return -(-k * _NS * self._div() // den)

    @staticmethod
    def _hits(start: int, stop: int, value: int, period: int) -> int:
        """How many positions n in (start, stop] have n = value modulo
        period (0 <= value < period, 0 <= start)."""
        def upto(n: int) -> int:
            return 0 if n < value else (n - value) // period + 1
        return upto(stop) - upto(start) if stop > start else 0

    def _end(self) -> int:
        """The counter clocks from the anchor to the next autoreload
        match."""
        period = self._top() + 1
        return (self._top() - self._cnt0) % period or period

    def _sync(self, now: int) -> None:
        """Count up to now: set ARRM/CMPM for every match passed; a
        one-shot count stops at its autoreload match (module doc)."""
        if self._mode is None or self._hz <= 0:
            self._reanchor_at(now)
            return
        total = self._clocks(now - self._anchor)
        if total <= self._done:
            return
        period = self._top() + 1
        stop = total
        if self._mode == 'single':
            stop = min(total, self._end())
        start, stop_p = self._cnt0 + self._done, self._cnt0 + stop
        if self._hits(start, stop_p, self._top(), period):
            self._isr |= _L_ARRM
        if self._cmp() < period and \
                self._hits(start, stop_p, self._cmp(), period):
            self._isr |= _L_CMPM
        self._done = stop
        if self._mode == 'single' and stop == self._end():
            # the one-shot count ended: stopped, the counter reads 0
            self._mode = None
            self._reanchor_at(now, 0)

    def _value(self) -> int:
        """The counter now (after `_sync`)."""
        if self._mode is None:
            return self._cnt0
        return (self._cnt0 + self._done) % (self._top() + 1)

    def _reanchor_at(self, now: int, cnt: Optional[int] = None) -> None:
        """Keep the counter value reached (or set ``cnt``) and count on
        from now."""
        self._cnt0 = self._value() if cnt is None else cnt
        self._anchor = now
        self._done = 0

    def next_event_ns(self) -> Optional[int]:
        """The virtual time at which the counter next sets a clear
        ARRM or CMPM flag, or None (stopped, no clock, both set)."""
        if self._mode is None or self._hz <= 0:
            return None
        period = self._top() + 1
        pos = self._cnt0 + self._done
        cands = []
        if not self._isr & _L_ARRM:
            cands.append((self._top() - pos) % period or period)
        if not self._isr & _L_CMPM and self._cmp() < period:
            step = (self._cmp() - pos) % period or period
            if self._mode != 'single' or self._done + step <= self._end():
                cands.append(step)
        if not cands:
            return None
        return self._anchor + self._clock_ns(self._done + min(cands))

    def timer_expired(self) -> None:
        """The match instant the timer was armed for passed: set the
        flags, drive the output, re-arm."""
        self._sync(self._now())
        self._drive()

    def _rearm(self) -> None:
        handle = self.handle
        if handle is None or self._clock is not None:
            return
        at = self.next_event_ns()
        if at is None:
            handle.timer_cancel()
        else:
            handle.timer_mod_ns(at)

    def _drive(self) -> None:
        super()._drive()
        self._rearm()

    def _irqs(self) -> tuple:
        return (bool(self._isr & self._get(_L_IER) & _L_FLAGS),)

    # the registers

    def _read(self, off: int, attrs: Any) -> int:
        self._sync(self._now())
        if off == _L_ISR:
            return self._isr
        if off == _L_CNT:
            return self._value()
        if off == _L_ICR:
            return 0
        return super()._read(off, attrs)

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        now = self._now()
        self._sync(now)
        enabled = bool(self._get(_L_CR) & _L_ENABLE)
        if off == _L_ISR or off == _L_CNT:
            return
        lane &= _L_RM_BITS.get(off, _U32)
        if off == _L_ICR:
            self._isr &= ~(value & lane & _L_FLAGS)
        elif off in (_L_IER, _L_CFGR):
            # RM0436: only while the LPTIM is disabled
            if not enabled:
                self._store(off, value, lane)
        elif off in (_L_CMP, _L_ARR):
            # RM0436: only while the LPTIM is enabled; the write
            # completes at once (CMPOK/ARROK)
            if enabled:
                self._reanchor_at(now)
                self._store(off, value, lane)
                self._isr |= _L_CMPOK if off == _L_CMP else _L_ARROK
        elif off == _L_CR:
            self._write_cr(now, value & lane | self._get(_L_CR) & ~lane)
        else:
            self._store(off, value, lane)

    def _write_cr(self, now: int, cr: int) -> None:
        # the register's write mask and the RM0436 bits 4:0: reserved
        # bits are neither stored nor acted on
        cr &= self._wmask.get(_L_CR, 0) & _L_RM_BITS[_L_CR]
        if not cr & _L_ENABLE:
            # disabling stops and resets the counter
            self._v[_L_CR] = cr & ~(_L_SNGSTRT | _L_CNTSTRT | _L_COUNTRST)
            self._mode = None
            self._reanchor_at(now, 0)
            return
        was = bool(self._get(_L_CR) & _L_ENABLE)
        # the start and reset bits act once and read 0; they need the
        # LPTIM enabled before (RM0436)
        self._v[_L_CR] = cr & ~(_L_SNGSTRT | _L_CNTSTRT | _L_COUNTRST)
        if not was:
            return
        if cr & _L_COUNTRST:
            self._reanchor_at(now, 0)
        if cr & _L_CNTSTRT:
            self._reanchor_at(now)
            self._mode = 'continuous'
        elif cr & _L_SNGSTRT:
            self._reanchor_at(now)
            self._mode = 'single'


# --- RTC --------------------------------------------------------------------

_T_TR, _T_DR, _T_SSR, _T_ICSR, _T_PRER, _T_WUTR, _T_CR = \
    0x0, 0x4, 0x8, 0xC, 0x10, 0x14, 0x18
_T_SMCR, _T_WPR, _T_CALR, _T_SHIFTR = 0x20, 0x24, 0x28, 0x2C
_T_ALRMAR, _T_ALRMASSR, _T_ALRMBR, _T_ALRMBSSR = 0x40, 0x44, 0x48, 0x4C
_T_SR, _T_MISR, _T_SMISR, _T_SCR = 0x50, 0x54, 0x58, 0x5C
_T_INIT, _T_INITF, _T_RSF, _T_INITS = 1 << 7, 1 << 6, 1 << 5, 1 << 4
_T_ALRAE, _T_ALRBE, _T_WUTE = 1 << 8, 1 << 9, 1 << 10
_T_ADD1H, _T_SUB1H = 1 << 16, 1 << 17
_T_FMT, _T_REFCKON, _T_BYPSHAD = 1 << 6, 1 << 4, 1 << 5
_T_WUCKSEL = 0x7
_T_WUCKSEL_SPRE = 1 << 2
_T_PRER_MASK = 0x7F7FFF
_T_CR_MASK = 0xE7FF_FF7F
_T_WUTR_MASK = 0xFFFF
_T_SMCR_MASK = 0xE00F
_T_CALR_MASK = 0xE1FF
_T_ALRMSSR_MASK = 0x0F00_7FFF
_T_ALRAF, _T_ALRBF, _T_WUTF = 1 << 0, 1 << 1, 1 << 2
# RTC_SMCR protection groups (their SMCR bits) and DECPROT; _T_G_DEC
# stands for what only DECPROT protects
_T_G_ALRA, _T_G_ALRB, _T_G_WUT, _T_G_TS = 1 << 0, 1 << 1, 1 << 2, 1 << 3
_T_G_CAL, _T_G_INIT, _T_DECPROT = 1 << 13, 1 << 14, 1 << 15
_T_G_DEC = 1 << 16
_T_GROUPS = _T_G_ALRA | _T_G_ALRB | _T_G_WUT | _T_G_TS | _T_G_CAL | \
    _T_G_INIT
#: register -> protection group
_T_REG_GROUP = types.MappingProxyType({
    _T_TR: _T_G_INIT, _T_DR: _T_G_INIT, _T_PRER: _T_G_INIT,
    _T_WPR: _T_G_INIT, _T_SHIFTR: _T_G_CAL, _T_CALR: _T_G_CAL,
    _T_ALRMAR: _T_G_ALRA, _T_ALRMASSR: _T_G_ALRA, _T_ALRMBR: _T_G_ALRB,
    _T_ALRMBSSR: _T_G_ALRB, _T_WUTR: _T_G_WUT,
})
#: (group, RTC_CR bits) of RM0436 "RTC secure protection modes"
_T_CR_GROUPS = (
    (_T_G_INIT, 1 << 6),                                    # FMT
    (_T_G_CAL, (1 << 16) | (1 << 17) | (1 << 4)),           # ADD1H..REFCKON
    (_T_G_ALRA, (1 << 8) | (1 << 12)),
    (_T_G_ALRB, (1 << 9) | (1 << 13)),
    (_T_G_WUT, (1 << 10) | (1 << 14) | 0x7),
    (_T_G_TS, (1 << 25) | (1 << 24) | (1 << 11) | (1 << 15) | (1 << 3)),
)
#: (SR flag bit, CR interrupt enable bit, group)
_T_IE = ((0, 12, _T_G_ALRA), (1, 13, _T_G_ALRB), (2, 14, _T_G_WUT),
         (3, 15, _T_G_TS), (4, 15, _T_G_TS), (5, 15, _T_G_TS))
_T_PROTECTED = (_T_TR, _T_DR, _T_PRER, _T_WUTR, _T_CR, _T_CALR, _T_SHIFTR,
                _T_ALRMAR, _T_ALRMASSR, _T_ALRMBR, _T_ALRMBSSR)
_NS = 1_000_000_000
#: the fixed RTCCLK an `Rtc` defaults to (the LSE), in Hz; the machine
#: builds it with ``rtcclk_hz=None`` (the RCC's rtc_ck input, U393)
_T_RTCCLK = 32768
#: the days `Rtc` searches for an alarm's next match: a date alarm on
#: day 31 matches within two months; past a year an alarm never matches
_T_ALARM_DAYS = 366


def _bcd(value: int) -> int:
    return (value // 10) << 4 | value % 10


def _unbcd(value: int) -> int:
    return (value >> 4) * 10 + (value & 0xF)


def _alarm_values(field: int, masked: bool, limit: int, low: int = 0) -> range:
    """The values an alarm field matches: all of low..limit-1 when
    masked, else the BCD field's value if it is one in that range (an
    invalid field never matches, as the raw comparison on the part)."""
    if masked:
        return range(low, limit)
    v = _unbcd(field)
    if _bcd(v) != field or not low <= v < limit:
        return range(0)
    return range(v, v + 1)


def _next_tod(hours: range, minutes: range, seconds: range,
              lb: tuple) -> Optional[tuple]:
    """The first (h, m, s) from the ranges at or after lb, or None."""
    for h in hours:
        if h < lb[0]:
            continue
        for m in minutes:
            if h == lb[0] and m < lb[1]:
                continue
            for sec in seconds:
                if (h, m) == lb[:2] and sec < lb[2]:
                    continue
                return h, m, sec
    return None


def alarm_next(alrm: int, after: datetime.datetime
               ) -> Optional[datetime.datetime]:
    """
    The first calendar second strictly after ``after`` that the
    ``RTC_ALRMxR`` value ``alrm`` matches (MSK1-4 masks; ``WDSEL``
    weekday or date; 24-hour), or None within `_T_ALARM_DAYS`: computed
    from the fields, O(days searched), not by stepping seconds (U386).
    """
    secs = _alarm_values(alrm & 0x7F, bool(alrm >> 7 & 1), 60)
    mins = _alarm_values(alrm >> 8 & 0x7F, bool(alrm >> 15 & 1), 60)
    hours = _alarm_values(alrm >> 16 & 0x3F, bool(alrm >> 23 & 1), 24)
    any_day = bool(alrm >> 31 & 1)
    wdsel = bool(alrm >> 30 & 1)
    du = alrm >> 24 & (0xF if wdsel else 0x3F)
    days = None if any_day or wdsel else _alarm_values(du, False, 32, 1)
    if not secs or not mins or not hours or (days is not None and
                                             not days):
        return None
    try:
        start = after + datetime.timedelta(seconds=1)
    except OverflowError:
        return None
    day = start.date()
    for _ in range(_T_ALARM_DAYS):
        if any_day or (du == day.isoweekday() if wdsel else
                       day.day in days):
            lb = (start.hour, start.minute, start.second) \
                if day == start.date() else (0, 0, 0)
            tod = _next_tod(hours, mins, secs, lb)
            if tod is not None:
                return datetime.datetime(day.year, day.month, day.day, *tod)
        try:
            day += datetime.timedelta(days=1)
        except OverflowError:
            return None
    return None


class Rtc(_RegFile):
    """
    The STM32MP15x RTC, backup domain (module doc).  ``clock`` (not an
    IR init value) is a callable giving the time in ns; None (the
    machine's case) uses the virtual clock the extension hands to each
    callback (``handle.vtime_ns``).  ``rtcclk_hz`` is a fixed RTCCLK in
    Hz, or None: the ``rtc_ck`` clock input (U393), 0 Hz until driven.
    """

    REGIONS = (_region('rtc', 0x400),)
    IRQ_OUTPUTS = 4
    CLOCK_INPUTS = ('rtc_ck',)
    IRQ_NAMES = ('rtc_wkup_alarm', 'rtc_ts', 'rtc_wkup_alarm_s',
                 'rtc_ts_s')
    LAYOUT = (('RTC_TR', _T_TR), ('RTC_DR', _T_DR), ('RTC_SSR', _T_SSR),
              ('RTC_ICSR', _T_ICSR), ('RTC_PRER', _T_PRER),
              ('RTC_WUTR', _T_WUTR), ('RTC_CR', _T_CR),
              ('RTC_SMCR', _T_SMCR), ('RTC_WPR', _T_WPR),
              ('RTC_CALR', _T_CALR), ('RTC_SHIFTR', _T_SHIFTR),
              ('RTC_ALRMAR', _T_ALRMAR), ('RTC_ALRMASSR', _T_ALRMASSR),
              ('RTC_ALRMBR', _T_ALRMBR), ('RTC_ALRMBSSR', _T_ALRMBSSR),
              ('RTC_SR', _T_SR), ('RTC_MISR', _T_MISR),
              ('RTC_SMISR', _T_SMISR), ('RTC_SCR', _T_SCR))
    #: the SVD reset values (RM0436 50.6) of the registers the model
    #: needs: PRER 0x007F00FF (PREDIV_A 0x7F, PREDIV_S 0xFF), WUTR
    #: 0xFFFF, CR 0, SMCR 0xE00F, CALR 0, DR 0x2101; ICSR 0x7 and SSR
    #: 0 are produced from the SVD reset/state in `_icsr` and `_ssr_value`
    DEFAULTS = ((_T_TR, 0, 0x7F7F7F), (_T_DR, 0x2101, 0xFFFF3F),
                (_T_PRER, 0x7F00FF, _T_PRER_MASK),
                (_T_WUTR, 0xFFFF, _T_WUTR_MASK),
                (_T_CR, 0, _T_CR_MASK), (_T_SMCR, 0xE00F, _T_SMCR_MASK),
                (_T_CALR, 0, _T_CALR_MASK),
                (_T_ALRMAR, 0, _U32), (_T_ALRMASSR, 0, _T_ALRMSSR_MASK),
                (_T_ALRMBR, 0, _U32), (_T_ALRMBSSR, 0, _T_ALRMSSR_MASK))

    def __init__(self, regs: str,
                 clock: Optional[Callable[[], int]] = None,
                 rtcclk_hz: Optional[int] = _T_RTCCLK):
        super().__init__(regs)
        if clock is not None and not callable(clock):
            raise TypeError('Rtc clock: expected a callable or None')
        if rtcclk_hz is not None and (
                isinstance(rtcclk_hz, bool) or
                not isinstance(rtcclk_hz, int) or rtcclk_hz <= 0):
            raise ValueError('Rtc rtcclk_hz: expected a positive int or '
                             'None (the rtc_ck clock input)')
        self._clock = clock
        # U393: a fixed RTCCLK (rtcclk_hz), or None: the rtc_ck input,
        # stopped until the RCC drives it
        self._fixed_hz = rtcclk_hz
        self._rtcclk_hz = rtcclk_hz if rtcclk_hz is not None else 0
        # the RTCCLK phase, in 1e-9 RTCCLK cycles (ns * Hz, exact): the
        # phase _phase_base at clock time _phase_ns (None: not started;
        # a free-running counter, not a register: no reset restarts it)
        self._phase_base = 0
        self._phase_ns: Optional[int] = None
        self.backup_reset()

    @property
    def rtcclk_hz(self) -> int:
        """The RTCCLK frequency in Hz the RTC runs at now (0: no
        clock): the fixed ``rtcclk_hz``, or the ``rtc_ck`` input's."""
        return self._rtcclk_hz

    def backup_reset(self) -> None:
        """A backup-domain reset: every register to its SVD reset value."""
        self._table_reset()
        self._init = False
        self._sr = 0
        self._wpr = 0
        # the wakeup timer: the RTCCLK phase it counts from (None: not
        # counting), and the periods counted since
        self._wut_anchor: Optional[int] = None
        self._wut_done = 0
        # calendar ticks applied since the origin (an RTCCLK phase), and
        # the RSF/shadow state (the SVD reset value of RTC_ICSR 0x7 has
        # RSF clear, and RTC_SSR resets to 0: the shadow counters are
        # not valid until the first two-RTCCLK copy, or a calendar load
        # leaves INIT); the two-cycle copies start at an RTCCLK phase
        self._applied_ct = 0
        self._rsf = False
        self._rsf_t0 = 0
        self._ssr_valid = False
        self._shadow_t0 = 0
        self._origin_t: Optional[int] = None
        self._restart_run()
        self._drive()

    def realize(self) -> None:
        self._follow_input()

    def reset(self, kind) -> None:
        # backup domain: the registers survive; the protection mechanism
        # (WPR) is not affected by a system reset (RM0436 50.3.9); the
        # outputs keep the retained flags' level (module doc, U388);
        # the extension cancelled the timer: arm it again.  A
        # system reset clears ICSR INIT/INITF/RSF (RM0436 50.6.4), and
        # when BYPSHAD is 0 resets the SSR shadow to 0 (RM0436 50.6.3)
        # while the live calendar keeps running.  U393: first take the
        # rtc_ck input's current frequency (the extension refreshed it).
        self._follow_input()
        self._sync()
        if self._init:
            self._set_init(False)
        now = self._now_phase()
        now = now if now is not None else 0
        bypshad = bool(self._get(_T_CR) & _T_BYPSHAD)
        self._rsf = False
        self._rsf_t0 = now
        self._shadow_t0 = now
        if not bypshad:
            self._ssr_valid = False
        self._drive()

    def clock_changed(self, name: str, hz: int) -> None:
        """
        U393: the ``rtc_ck`` input changed (the RCC's RTCSRC/RTCCKEN/
        RTCDIV, or its oscillator): bring the calendar, the wakeup
        counter and the shadow copy up to now at the old rate, continue
        the RTCCLK count at the new one (0: stopped), and re-arm the
        alarm/wakeup timer.  Ignored with a fixed ``rtcclk_hz``.
        """
        if name == 'rtc_ck' and self._fixed_hz is None:
            self._set_rtcclk(int(hz))

    def _follow_input(self) -> None:
        handle = self.handle
        if self._fixed_hz is None and handle is not None:
            try:
                hz = handle.clock_hz('rtc_ck')
            except KeyError:
                return
            if hz != self._rtcclk_hz:
                self._set_rtcclk(hz)

    def _set_rtcclk(self, hz: int) -> None:
        """Switch RTCCLK to hz at the current clock time (module doc)."""
        if hz < 0:
            hz = 0
        if hz == self._rtcclk_hz:
            return
        now = self._clock_ns()
        if now is not None:
            self._sync()
            self._phase_base = self._phase(now)
            self._phase_ns = now
        self._rtcclk_hz = hz
        self._drive()

    def _set_init(self, enable: bool) -> None:
        """Enter or leave initialization mode (INIT/INITF, module doc)."""
        if enable == self._init:
            return
        self._init = enable
        if enable:
            self._rsf = False
            now = self._now_phase()
            self._rsf_t0 = now if now is not None else 0
        else:
            self._restart_run()
            # leaving INIT loads the calendar counters: SSR is valid
            self._ssr_valid = True

    def _restart_run(self) -> None:
        """Restart the calendar clock and a ck_spre wakeup from now."""
        now = self._now_phase()
        self._origin_t = now if now is not None else (
            0 if self._clock is None else None)
        self._applied_ct = 0
        self._rsf = False
        self._rsf_t0 = now if now is not None else 0
        self._shadow_t0 = self._rsf_t0
        cr = self._get(_T_CR)
        if cr & _T_WUTE and cr & _T_WUCKSEL_SPRE:
            self._wut_restart()

    def timer_expired(self) -> None:
        """
        The alarm/wakeup instant the timer was armed for passed (U386):
        bring the calendar and the wakeup counter up to the clock (which
        sets the flags), drive the outputs, re-arm.
        """
        self._sync()
        self._drive()

    # time

    def _clock_ns(self) -> Optional[int]:
        """The time in ns: the injected clock's, else the virtual clock
        the extension handed to this callback, else None (unbound, no
        clock)."""
        try:
            if self._clock is not None:
                return int(self._clock())
            if self.handle is not None:
                return int(self.handle.vtime_ns)
        except Exception:  # pylint: disable=broad-except
            pass
        return None

    def _phase(self, now: int) -> int:
        """
        The RTCCLK phase at clock time now (U393), in 1e-9 RTCCLK
        cycles (``ns * Hz``, so exact for any whole-Hz rate; whole
        cycles are ``phase // _NS``): the phase at the last rate change
        plus the elapsed ns times the current rate.  The virtual
        clock's phase starts at 0 ns, an injected clock's at its first
        reading.
        """
        if self._phase_ns is None:
            self._phase_ns = 0 if self._clock is None else now
        elapsed = now - self._phase_ns
        if elapsed <= 0:
            return self._phase_base
        return self._phase_base + elapsed * self._rtcclk_hz

    def _now_phase(self) -> Optional[int]:
        now = self._clock_ns()
        return None if now is None else self._phase(now)

    def _phase_at_ns(self, phase: int) -> Optional[int]:
        """The first clock time (ns) at which the phase reaches phase,
        or None while RTCCLK is stopped (no event comes then)."""
        hz = self._rtcclk_hz
        if hz <= 0 or self._phase_ns is None:
            return None
        ahead = phase - self._phase_base
        if ahead <= 0:
            return self._phase_ns
        return self._phase_ns + (ahead + hz - 1) // hz

    def _prescalers(self) -> tuple:
        """The RTC_PRER (PREDIV_A, PREDIV_S) fields (module doc)."""
        prer = self._get(_T_PRER) & _T_PRER_MASK
        return prer >> 16 & 0x7F, prer & 0x7FFF

    def _ckspre_div(self) -> int:
        """The total prescaler division factor for ck_spre."""
        pre_a, pre_s = self._prescalers()
        return (pre_a + 1) * (pre_s + 1)

    def _ssr_value(self) -> int:
        """The synchronous prescaler counter (RTC_SSR.SS, module doc)."""
        pre_a, pre_s = self._prescalers()
        if self._init:
            return pre_s
        cr = self._get(_T_CR)
        if not cr & _T_BYPSHAD and not self._ssr_valid:
            return 0
        now = self._now_phase()
        if now is None or self._origin_t is None:
            return pre_s
        rtc_ticks = max(0, now - self._origin_t) // _NS
        phase = rtc_ticks % self._ckspre_div()
        return pre_s - phase // (pre_a + 1)

    def _wut_period(self) -> Optional[int]:
        """The wakeup timer's period in RTCCLK cycles per WUCKSEL and
        WUTR, or None when it does not count now (disabled, or ck_spre
        in initialization mode)."""
        cr = self._get(_T_CR)
        if not cr & _T_WUTE:
            return None
        sel, wut = cr & 7, self._get(_T_WUTR) & 0xFFFF
        if sel < 4:
            return (wut + 1) * (16 >> sel)
        if self._init:
            return None
        count = wut + 1 + (0x10000 if sel >= 6 else 0)
        return count * self._ckspre_div()

    def _wut_restart(self) -> None:
        self._wut_anchor = self._now_phase()
        self._wut_done = 0

    def _sync_wakeup(self, now: int) -> None:
        cycles = self._wut_period()
        if cycles is None:
            return
        if self._wut_anchor is None:
            self._wut_restart()
            return
        done = max(0, now - self._wut_anchor) // (cycles * _NS)
        if done > self._wut_done:
            self._wut_done = done
            self._sr |= _T_WUTF

    def _sync_shadow(self, now: int) -> None:
        """The shadow copy (every two RTCCLK cycles, BYPSHAD=0)."""
        if self._init or self._get(_T_CR) & _T_BYPSHAD:
            return
        if not self._ssr_valid and now - self._shadow_t0 >= 2 * _NS:
            self._ssr_valid = True
        if not self._rsf and now - self._rsf_t0 >= 2 * _NS:
            self._rsf = True

    def _sync(self) -> None:
        now = self._now_phase()
        if now is None:
            return
        self._sync_wakeup(now)
        self._sync_shadow(now)
        if self._init:
            return
        if self._origin_t is None:
            self._origin_t = now
            self._applied_ct = 0
            return
        elapsed = now - self._origin_t
        if elapsed > 0:
            ticks = elapsed // (self._ckspre_div() * _NS)
            steps = ticks - self._applied_ct
            if steps > 0:
                self._applied_ct = ticks
                self._advance_calendar(steps)
                self._drive()

    def next_event_ns(self) -> Optional[int]:
        """
        The clock time in ns (the virtual clock, or the injected clock)
        of the next alarm match or wakeup period end that sets a flag
        that is clear now, or None (none, or RTCCLK stopped): where the
        timer is armed (U386).  Assumes the calendar is synced (every
        callback syncs first).
        """
        best = None
        cr = self._get(_T_CR)
        if not self._init and self._origin_t is not None:
            try:
                now = self._now()
            except ValueError:
                now = None
            div = self._ckspre_div()
            for en, flag, reg in ((_T_ALRAE, _T_ALRAF, _T_ALRMAR),
                                  (_T_ALRBE, _T_ALRBF, _T_ALRMBR)):
                if now is None or not cr & en or self._sr & flag:
                    continue
                nxt = alarm_next(self._get(reg), now)
                if nxt is not None:
                    ticks = self._applied_ct + \
                        int((nxt - now).total_seconds())
                    at = self._phase_at_ns(self._origin_t +
                                           ticks * div * _NS)
                    if at is not None:
                        best = at if best is None else min(best, at)
        cycles = self._wut_period()
        if cycles is not None and self._wut_anchor is not None and \
                not self._sr & _T_WUTF:
            at = self._phase_at_ns(self._wut_anchor +
                                   (self._wut_done + 1) * cycles * _NS)
            if at is not None:
                best = at if best is None else min(best, at)
        return best

    def _rearm(self) -> None:
        """Arm the timer at `next_event_ns`, or cancel it (U386); only
        on the virtual clock (an injected clock is not QEMU's)."""
        handle = self.handle
        if handle is None or self._clock is not None:
            return
        at = self.next_event_ns()
        if at is None:
            handle.timer_cancel()
        else:
            handle.timer_mod_ns(at)

    def _drive(self) -> None:
        super()._drive()
        self._rearm()

    # security

    def _secure_groups(self) -> int:
        """The protected groups (and _T_G_DEC) per RTC_SMCR."""
        smcr = self._get(_T_SMCR)
        if not smcr & _T_DECPROT:
            return _T_GROUPS | _T_G_DEC
        return _T_GROUPS & ~smcr

    def _masked(self) -> tuple:
        cr, secure = self._get(_T_CR), self._secure_groups()
        misr = smisr = 0
        for flag, ie, group in _T_IE:
            if self._sr >> flag & 1 and cr >> ie & 1:
                if secure & group:
                    smisr |= 1 << flag
                else:
                    misr |= 1 << flag
        return misr, smisr

    def _irqs(self) -> tuple:
        misr, smisr = self._masked()
        return (bool(misr & 0x7), bool(misr & 0x38), bool(smisr & 0x7),
                bool(smisr & 0x38))

    def _icsr(self) -> int:
        cr = self._get(_T_CR)
        v = 0
        if not self._init:
            v |= 0 if cr & _T_ALRAE else 1
            v |= 0 if cr & _T_ALRBE else 2
            v |= 0 if cr & _T_WUTE else 4
        if self._get(_T_DR) >> 16 & 0xFF:
            v |= _T_INITS
        if self._init:
            # INITF: the calendar stops on RTCCLK; without it (U393:
            # rtc_ck gated or no source) INITF stays 0
            return v | _T_INIT | (_T_INITF if self._rtcclk_hz else 0)
        if self._rsf and not cr & _T_BYPSHAD:
            v |= _T_RSF
        return v

    def _read(self, off: int, attrs: Any) -> int:
        self._sync()
        if off == _T_ICSR:
            return self._icsr()
        if off == _T_SSR:
            return self._ssr_value()
        if off == _T_SR:
            return self._sr
        if off in (_T_MISR, _T_SMISR):
            return self._masked()[off == _T_SMISR]
        if off in (_T_SCR, _T_WPR, _T_SHIFTR):
            return 0
        return super()._read(off, attrs)

    def _adjust_hour(self, add: bool, sub: bool) -> None:
        """ADD1H/SUB1H: one-hour calendar shift outside INIT (RM0436)."""
        if add == sub:
            return
        try:
            t = self._now()
            if sub:
                if t.hour == 0:
                    return
                t -= datetime.timedelta(hours=1)
            else:
                t += datetime.timedelta(hours=1)
            self._set(t)
        except (ValueError, OverflowError):
            pass

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        self._sync()
        prot = 0 if _secure(attrs) else self._secure_groups()
        if off == _T_SMCR:
            if _secure(attrs):
                self._store(off, value & _T_SMCR_MASK,
                            lane & _T_SMCR_MASK)
            return
        # silent: DECPROT=0 protects every register, a group bit its
        # registers (its RTC_CR and RTC_SCR bits are filtered below)
        if prot & _T_G_DEC or _T_REG_GROUP.get(off, 0) & prot:
            return
        unlocked = self._wpr == 2
        cr = self._get(_T_CR)
        if off == _T_WPR:
            key = value & 0xFF
            self._wpr = 1 if key == 0xCA else (
                2 if key == 0x53 and self._wpr == 1 else 0)
        elif off == _T_ICSR:
            init = bool(value & _T_INIT)
            if unlocked and lane & _T_INIT and not prot & _T_G_INIT \
                    and init != self._init:
                self._set_init(init)
            if lane & _T_RSF and not value & _T_RSF:
                self._rsf = False
                now = self._now_phase()
                self._rsf_t0 = now if now is not None else 0
        elif off == _T_SCR:
            for flag, _ie, group in _T_IE:
                if value >> flag & 1 and not prot & group:
                    self._sr &= ~(1 << flag)
        elif off in _T_PROTECTED:
            if not unlocked:
                return
            if off in (_T_TR, _T_DR, _T_PRER) and not (
                    self._init and self._rtcclk_hz):
                # writable while INITF (U393: never without RTCCLK)
                return
            if off in (_T_ALRMAR, _T_ALRMASSR) and not self._init and \
                    cr & _T_ALRAE:
                return
            if off in (_T_ALRMBR, _T_ALRMBSSR) and not self._init and \
                    cr & _T_ALRBE:
                return
            if off == _T_WUTR and cr & _T_WUTE:
                return
            hour_op = 0
            if off == _T_CR:
                lane &= _T_CR_MASK
                for group, bits in _T_CR_GROUPS:
                    if prot & group:
                        lane &= ~bits
                if not self._init:
                    lane &= ~(_T_FMT | _T_REFCKON)
                if cr & _T_WUTE:
                    lane &= ~_T_WUCKSEL
                hour_op = value & lane & (_T_ADD1H | _T_SUB1H)
                lane &= ~(_T_ADD1H | _T_SUB1H)
            elif off == _T_PRER:
                value &= _T_PRER_MASK
                lane &= _T_PRER_MASK
            elif off == _T_WUTR:
                value &= _T_WUTR_MASK
                lane &= _T_WUTR_MASK
            elif off in (_T_ALRMASSR, _T_ALRMBSSR):
                value &= _T_ALRMSSR_MASK
                lane &= _T_ALRMSSR_MASK
            elif off == _T_CALR:
                value &= _T_CALR_MASK
                lane &= _T_CALR_MASK
            self._store(off, value, lane)
            if off == _T_CR:
                new_cr = self._get(_T_CR)
                if hour_op and not self._init:
                    self._adjust_hour(bool(hour_op & _T_ADD1H),
                                      bool(hour_op & _T_SUB1H))
                if (cr ^ new_cr) & _T_BYPSHAD:
                    # BYPSHAD clears RSF; leaving it re-synchronises the
                    # shadow registers over two RTCCLK cycles
                    now = self._now_phase()
                    now = now if now is not None else 0
                    self._rsf = False
                    self._rsf_t0 = now
                    self._shadow_t0 = now
                    self._ssr_valid = False
                if (cr ^ new_cr) & _T_WUTE:
                    # the wakeup counter starts at its enable (U386)
                    self._wut_anchor, self._wut_done = None, 0
                    if new_cr & _T_WUTE:
                        self._wut_restart()
        elif off not in (_T_SSR, _T_SR, _T_MISR, _T_SMISR):
            self._store(off, value, lane)

    def _now(self) -> datetime.datetime:
        tr, dr = self._get(_T_TR), self._get(_T_DR)
        return datetime.datetime(
            2000 + _unbcd(dr >> 16 & 0xFF), _unbcd(dr >> 8 & 0x1F),
            _unbcd(dr & 0x3F), _unbcd(tr >> 16 & 0x3F),
            _unbcd(tr >> 8 & 0x7F), _unbcd(tr & 0x7F))

    def _set(self, t: datetime.datetime) -> None:
        self._v[_T_TR] = _bcd(t.hour) << 16 | _bcd(t.minute) << 8 | \
            _bcd(t.second)
        self._v[_T_DR] = _bcd(t.year % 100) << 16 | t.isoweekday() << 13 | \
            _bcd(t.month) << 8 | _bcd(t.day)

    def _advance_calendar(self, seconds: int) -> None:
        try:
            old = self._now()
            new = old + datetime.timedelta(seconds=seconds)
            cr = self._get(_T_CR)
            for en, flag, reg in ((_T_ALRAE, _T_ALRAF, _T_ALRMAR),
                                  (_T_ALRBE, _T_ALRBF, _T_ALRMBR)):
                if cr & en and not self._sr & flag:
                    nxt = alarm_next(self._get(reg), old)
                    if nxt is not None and nxt <= new:
                        self._sr |= flag
            self._set(new)
        except (ValueError, OverflowError):
            pass

    def advance(self, seconds: int) -> None:
        """
        Move the calendar ``seconds`` ahead, unless in initialization
        mode or holding an invalid date, setting the flag of each
        enabled alarm whose next match (`alarm_next`) lies in
        ``(now, now + seconds]``: one jump, whatever the gap (U386).
        A test calls it directly; `_sync` catches the calendar up from
        the clock with the same calendar step.  It leaves the
        clock-derived ``_applied_ct`` unchanged, so a later clock sync
        still advances by the time elapsed from the origin.
        """
        if self._init or seconds <= 0:
            return
        self._advance_calendar(seconds)
        self._drive()


# --- TAMP -------------------------------------------------------------------

TAMP_BACKUP_REGS = 32
_P_CR1, _P_CR2, _P_FLTCR, _P_ATCR1, _P_ATSEEDR, _P_ATOR = \
    0x0, 0x4, 0xC, 0x10, 0x14, 0x18
_P_SMCR, _P_IER, _P_SR, _P_MISR, _P_SMISR, _P_SCR = \
    0x20, 0x2C, 0x30, 0x34, 0x38, 0x3C
_P_CFGR, _P_BKP = 0x50, 0x100
_P_TAMPDPROT = 1 << 31
_P_PINS = 3


class Tamp(_RegFile):
    """The STM32MP15x TAMP with its backup registers (module doc)."""

    REGIONS = (_region('tamp', 0x400),)
    IRQ_OUTPUTS = 2
    IRQ_NAMES = ('tamp', 'tamp_s')
    GPIO_INPUTS = _P_PINS
    LAYOUT = (('TAMP_CR1', _P_CR1), ('TAMP_CR2', _P_CR2),
              ('TAMP_ATOR', _P_ATOR), ('TAMP_SMCR', _P_SMCR),
              ('TAMP_IER', _P_IER), ('TAMP_SR', _P_SR),
              ('TAMP_MISR', _P_MISR), ('TAMP_SMISR', _P_SMISR),
              ('TAMP_SCR', _P_SCR), ('TAMP_BKP0R', _P_BKP))
    DEFAULTS = ((_P_CR1, 0xFFFF_0000, 0x009F_0007),
                (_P_CR2, 0, 0x0707_0007),
                (_P_SMCR, 0x8000_0000, 0x80FF_00FF),
                (_P_IER, 0, 0x009F_0007)) + tuple(
                    (_P_BKP + 4 * k, 0, _U32)
                    for k in range(TAMP_BACKUP_REGS))

    def __init__(self, regs: str):
        super().__init__(regs)
        self.backup_reset()

    def backup_reset(self) -> None:
        """A backup-domain reset: every register to its SVD reset value."""
        self._table_reset()
        self._sr = 0
        self._drive()

    def reset(self, kind) -> None:
        # backup domain: everything survives a system reset; the outputs
        # keep the retained flags' level (module doc, U388)
        self._drive()

    def _protected(self) -> bool:
        """Whether TAMPDPROT=0 protects the tamper registers."""
        return not self._get(_P_SMCR) & _P_TAMPDPROT

    def _masked(self) -> tuple:
        m = self._sr & self._get(_P_IER)
        return (0, m) if self._protected() else (m, 0)

    def _irqs(self) -> tuple:
        return tuple(bool(x) for x in self._masked())

    def _zone(self, k: int) -> int:
        """1: secure read/write, 2: secure write, 3: open."""
        smcr = self._get(_P_SMCR)
        rw, w = smcr & 0xFF, smcr >> 16 & 0xFF
        if k < rw:
            return 1
        return 2 if k < w else 3

    def _read(self, off: int, attrs: Any) -> int:
        secure = _secure(attrs)
        if _P_BKP <= off < _P_BKP + 4 * TAMP_BACKUP_REGS:
            if self._zone((off - _P_BKP) // 4) == 1 and not secure:
                return 0
            return self._get(off)
        if off == _P_SR:
            return self._sr
        if off in (_P_MISR, _P_SMISR):
            return self._masked()[off == _P_SMISR]
        if off == _P_SCR:
            return 0
        value = super()._read(off, attrs)
        if off == _P_ATOR and self._protected() and not secure:
            value &= ~0xFF                      # PRNG: secure read only
        return value

    def _write(self, off: int, value: int, lane: int, attrs: Any) -> None:
        secure = _secure(attrs)
        if _P_BKP <= off < _P_BKP + 4 * TAMP_BACKUP_REGS:
            if self._zone((off - _P_BKP) // 4) < 3 and not secure:
                return
        elif off == _P_SMCR:
            if not secure:
                return
        elif self._protected() and not secure:
            return
        if off == _P_SCR:
            self._sr &= ~value
        elif off not in (_P_SR, _P_MISR, _P_SMISR):
            self._store(off, value, lane)

    def gpio_input(self, line: int, level: bool) -> None:
        if not 0 <= line < _P_PINS or not self._get(_P_CR1) >> line & 1:
            return
        cr2 = self._get(_P_CR2)
        if bool(level) == bool(cr2 >> (24 + line) & 1):
            return
        self._sr |= 1 << line
        if not cr2 >> line & 1:
            for k in range(TAMP_BACKUP_REGS):
                self._v[_P_BKP + 4 * k] = 0
        self._drive()


# --- Machine wiring ---------------------------------------------------------

#: SVD peripheral -> (class, ((IRQ output, SVD interrupt giving the GIC
#: SPI), ...)): the Python peripherals of the Cortex-A7 instance and
#: the lines it wires (module doc; HSEM output 0 is HSEM_IT1 at SPI 125,
#: the number the SVD gives its HSEM_IT2)
PERIPHERALS = types.MappingProxyType({
    'BSEC': ('Bsec', ()),
    'HSEM': ('Hsem', ((0, 'HSEM_IT2'),)),
    'IPCC': ('Ipcc', ((0, 'IPCC_RX0'), (1, 'IPCC_TX0'), (2, 'IPCC_RX1'),
                      (3, 'IPCC_TX1'))),
    'RNG1': ('Rng', ((0, 'RNG1'),)),
    'RNG2': ('Rng', ((0, 'RNG2'),)),
    'RTC': ('Rtc', ((0, 'RTC_WKUP_ALARM'), (1, 'RTC_TS'),
                    (2, 'RTC_WKUP_ALARM_S'), (3, 'RTC_TS_S'))),
    'TAMP': ('Tamp', ((0, 'TAMP'), (1, 'TAMP_S'))),
    # U472: the timer OP-TEE's HSI/CSI calibration uses (no IRQ, module
    # doc); its tisel table and clocks come from the SoC
    'TIM15': ('Tim', ()),
    # U481: the low-power timers (LPTIM4 is the DK2 Linux's broadcast
    # clockevent); kernel clock from the RCC
    **{f'LPTIM{n}': ('Lptim', ((0, f'LPTIM{n}'),)) for n in range(1, 6)},
})

_CLASSES = types.MappingProxyType({
    'Bsec': Bsec, 'Hsem': Hsem, 'Ipcc': Ipcc, 'Rng': Rng, 'Rtc': Rtc,
    'Tamp': Tamp, 'Tim': Tim, 'Lptim': Lptim})


def python_node(did: str, periph, block: RegisterBlock, mmio: tuple,
                gic: str, spis: int, clock_in: dict | None = None,
                init: dict | None = None) -> tuple:
    """
    The IR node of SVD peripheral ``periph`` (a `PERIPHERALS` key) as
    its Python peripheral, id ``did`` with register ``block`` and
    ``mmio``, and its IRQ links to the GIC device ``gic`` (input line =
    the SVD interrupt's number, below ``spis``): ``(DeviceNode,
    links)``.  ``clock_in`` maps the class's clock inputs to
    `pyqemu.ir.ClockRef`s (U393); an `Rtc` whose ``rtc_ck`` is connected
    follows it (``rtcclk_hz=None``).  ``init`` adds IR init values the
    SoC chooses (U472: a `Tim`'s ``tisel``; U492: a `Bsec`'s ``otp``
    profile, `DK2_OTP` otherwise).  An interrupt the SVD does
    not list
    leaves its output unwired (and undeclared); an SVD layout that
    contradicts the model, an interrupt number outside the GIC or a
    clock input the class lacks is `SchemaError`.
    """
    name, lines = PERIPHERALS[periph.name]
    cls = _CLASSES[name]
    _check_layout(cls, block)
    init = {**(init or {}), 'regs': regs_init(block, cls.SIZE)}
    if cls is Bsec and 'otp' not in init:
        init['otp'] = otp_text()
    clock_in = dict(clock_in or {})
    for cname in clock_in:
        if cname not in cls.CLOCK_INPUTS:
            raise SchemaError(f'{did}: {cname!r} is not a clock input of '
                              f'{name}', at=did)
    if cls is Rtc and 'rtc_ck' in clock_in:
        init['rtcclk_hz'] = None
    try:
        cls(**init)
    except (TypeError, ValueError) as e:
        raise SchemaError(f'{did}: {e}', at=did) from e
    irqs = {i.name: i.value for i in periph.interrupts}
    outs, links = [], []
    for line, svd_name in lines:
        if svd_name not in irqs:
            continue
        spi = irqs[svd_name]
        if not 0 <= spi < spis:
            raise SchemaError(f'{did}: interrupt {svd_name} {spi} is not a '
                              f'GIC SPI below {spis}', at=did)
        out = cls.IRQ_NAMES[line]
        outs.append(IRQOutput(out, line))
        links.append(IRQLink(f'{did}_{out}', IRQRef(did, out),
                             IRQRef(gic, spi), provenance=periph.provenance))
    node = DeviceNode(did, impl='python', registers=block, mmio=mmio,
                      irq_out=tuple(outs), clock_in=clock_in,
                      python=PythonImpl(f'{_MODULE}:{name}', init),
                      provenance=periph.provenance)
    return node, tuple(links)
