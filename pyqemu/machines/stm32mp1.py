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
"""

import re
from collections.abc import Mapping

from ..ir import Access, Register, RegisterBlock, SchemaError
from ..peripheral import AccessSize, MMIORegion, Peripheral

__all__ = ('mirror_ready', 'Rcc', 'RCC_SIZE', 'RCC_READY',
           'RCC_ALWAYS_READY', 'rcc_init')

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
# SRC:SBIT:DST:DBIT).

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
    ``setclr``, ``w1c`` and ``ready`` are the `rcc_init` strings.
    """

    REGIONS = (MMIORegion('rcc', RCC_SIZE, valid=AccessSize(1, 4),
                          impl=AccessSize(1, 4)),)

    def __init__(self, regs: str, setclr: str = '', w1c: str = '',
                 ready: str = ''):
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
        self._ready = {k: tuple(v) for k, v in rules.items()}
        self._values = dict(reset)

    def reset(self, kind) -> None:
        self._values = dict(self._reset)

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
        key = self._store.get(word, word)
        old = self._values[key]
        if word in self._set:
            self._values[key] = old | bits
        elif word in self._clr:
            self._values[key] = old & ~bits
        elif word in self._w1c:
            self._values[key] = old & ~bits
        else:
            self._values[key] = (old & ~(lane & self._wmask[word])) | bits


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


def rcc_init(block: RegisterBlock) -> dict:
    """
    The `Rcc` init strings from the SVD RCC ``block``: every 32-bit
    register with its reset value (plus `RCC_ALWAYS_READY`) and write
    mask, the ``xxxSETR``/``xxxCLRR`` pairs, the ``*_RSTSCLRR``
    write-1-to-clear registers and the `RCC_READY` rules.  A rule naming
    a register or field the block lacks is `SchemaError`.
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
    init = {'regs': table, 'setclr': ','.join(pairs), 'w1c': ','.join(w1c),
            'ready': ','.join(ready)}
    try:
        Rcc(**init)
    except ValueError as e:
        raise SchemaError(f'RCC: {e}', at='rcc') from e
    return init
