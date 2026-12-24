# SPDX-License-Identifier: GPL-2.0-or-later
#
# Guests, a Python peripheral and build callables for the M1 shared RAM
# test (D60, D70): tests/pyqemu/test_shared_ram.py.
#
# - "writer" (child A): the whole shared memfd mapped at A_BASE
#   (Machine.add_shared_ram), the WRITER guest and a link_build.Bridge
#   initiator: the guest stores DATA in shared RAM, "dsb", rings the
#   doorbell (a link level to B), stores MAGIC at RESULT and spins.
# - "reader" (child B): only the window [0, B_PERMIT) of the memfd is
#   handed to it; the backing is unmapped and the guest sees it through
#   the alias window B_WIN (D60: per-instance windows are aliases).  Its
#   Bridge target raises the CPU IRQ on A's doorbell (the link barrier);
#   the READER ISR loads the shared word through B_WIN, stores it at
#   RESULT + 4, counts at RESULT and acks.  The build records its
#   refused-window checks as flags at CHECKS.
# - "plain": a CPU spinning in private RAM and the shared memfd mapped,
#   no Python peripheral (whose vmsd would block migration by itself):
#   migrate and savevm must be refused for the shared RAM (D70).  The
#   build records its flush_code checks at CHECKS.
# - "flusher": the FLUSHER guest calls FUNC in shared RAM, waits for the
#   coordinator to patch FUNC behind QEMU's back (SharedMemory.write)
#   and set GO, calls FUNC again (the stale translation still runs),
#   writes the Flusher's FLUSH register (a release point: the
#   peripheral's PeripheralHandle.flush_code, committed after the
#   callback) and calls FUNC a third time (the new code runs).
#
# It imports pyqemu.board (pure Python) and never an extension itself.
# The A32 programs were assembled with llvm-mc -triple=armv7a
# -mcpu=cortex-a15; the listings are next to each program.

import struct

# MAGIC is re-exported for the test (sb.MAGIC)
from link_build import BASE, MAGIC, RESULT, Bridge, _cpu  # noqa: F401

from pyqemu.board import (
    AccessSize,
    MMIORegion,
    Peripheral,
    PeripheralDecodeError,
)

SHM_SIZE = 0x1_0000
A_BASE = 0x2000_0000        # A (and plain, flusher) map the memfd here
B_WIN = 0x3000_0000         # B's alias window of [0, B_WIN_SIZE)
B_WIN_SIZE = 0x1000
B_PERMIT = 0x8000           # the window of the memfd handed to B
DATA_OFF = 0x100
DATA = 0xc0de_beef
CHECKS = RESULT + 0x40      # one word per build-time check, 1 = passed
GO_OFF = 0x800              # flusher: the coordinator's go flag
MAGIC1 = 0x600d_d001
MAGIC2 = 0x600d_d002

# writer: movw r2, #0x100; movt r2, #0x2000; r1 = DATA; str r1, [r2];
# dsb sy; r0 = BASE; mov r1, #1; str r1, [r0] (DOORBELL);
# movw r2, #0x8000; r1 = MAGIC; str r1, [r2]; b .
WRITER = struct.pack(
    '<15I',
    0xe3002100, 0xe3422000, 0xe30b1eef, 0xe34c10de,
    0xe5821000, 0xf57ff04f, 0xe3000000, 0xe3440000,
    0xe3a01001, 0xe5801000, 0xe3082000, 0xe30d100e,
    0xe346100d, 0xe5821000, 0xeafffffe)

# reader: vectors (reset -> main, IRQ -> isr); main: cpsie i; wfi; b.
# isr (0x2c): dsb sy; movw r2, #0x100; movt r2, #0x3000; ldr r3, [r2];
# movw r2, #0x8000; str r3, [r2, #4]; RESULT += 1; r0 = BASE;
# mov r1, #1; str r1, [r0, #8] (ACK); subs pc, lr, #4
READER = struct.pack(
    '<25I',
    0xea000006, 0xeafffffe, 0xeafffffe, 0xeafffffe,
    0xeafffffe, 0xeafffffe, 0xea000003, 0xeafffffe,
    0xf1080080, 0xe320f003, 0xeafffffd,
    0xf57ff04f, 0xe3002100, 0xe3432000, 0xe5923000,
    0xe3082000, 0xe5823004, 0xe5923000, 0xe2833001,
    0xe5823000, 0xe3000000, 0xe3440000, 0xe3a01001,
    0xe5801008, 0xe25ef004)

# flusher: movw r4, #0x8000; r5 = A_BASE; blx r5; str r0, [r4, #4];
# r1 = MAGIC1; str r1, [r4]; 1: ldr r1, [r5, #0x800]; cmp r1, #0;
# beq 1b; dsb sy; blx r5; str r0, [r4, #8]; r0 = BASE; mov r1, #1;
# str r1, [r0] (FLUSH); blx r5; str r0, [r4, #12]; r1 = MAGIC2;
# str r1, [r4]; b .
FLUSHER = struct.pack(
    '<24I',
    0xe3084000, 0xe3005000, 0xe3425000, 0xe12fff35,
    0xe5840004, 0xe30d1001, 0xe346100d, 0xe5841000,
    0xe5951800, 0xe3510000, 0x0afffffc, 0xf57ff04f,
    0xe12fff35, 0xe5840008, 0xe3000000, 0xe3440000,
    0xe3a01001, 0xe5801000, 0xe12fff35, 0xe584000c,
    0xe30d1002, 0xe346100d, 0xe5841000, 0xeafffffe)

# FUNC at offset 0 of the memfd: "mov r0, #1; bx lr"; the patch is
# "mov r0, #2" in its first word
FUNC = struct.pack('<2I', 0xe3a00001, 0xe12fff1e)
FUNC_PATCH = struct.pack('<I', 0xe3a00002)

SPIN = struct.pack('<I', 0xeafffffe)


class Flusher(Peripheral):
    """
    0x0 FLUSH (W: request the code flush of the region at a release
    point, PeripheralHandle.flush_code; R: the count of requests).
    """

    REGIONS = (MMIORegion('ctl', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)

    def __init__(self, region):
        self.region = region
        self.requests = 0

    def reset(self, kind):
        pass

    def read(self, region, offset, size, attrs):
        if offset == 0x0:
            return self.requests
        raise PeripheralDecodeError(f'no register at {offset:#x}')

    def write(self, region, offset, value, size, attrs):
        if offset != 0x0:
            raise PeripheralDecodeError(f'no register at {offset:#x}')
        self.handle.flush_code(self.region)
        self.requests += 1


def _check(flags, fn, exc_name, text=None):
    """Record 1 if fn() raises exc_name (with text in its message)."""
    try:
        fn()
    except Exception as exc:  # pylint: disable=broad-except
        ok = type(exc).__name__ == exc_name and \
            (text is None or text in str(exc))
        if not ok:
            print(f'check: {type(exc).__name__}: {exc}', flush=True)
        flags.append(int(ok))
        return
    print(f'check: no {exc_name}', flush=True)
    flags.append(0)


def writer(m):
    """Child A: the WRITER guest, the memfd at A_BASE, a Bridge."""
    _cpu(m)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, WRITER)
    m.add_shared_ram('shm', A_BASE, SHM_SIZE, fd=m.shared_memory['shm'])
    m.add_peripheral(Bridge('initiator'), name='br', base=BASE)


def reader(m):
    """
    Child B: the READER guest, the unmapped backing of the permitted
    window and its alias window at B_WIN, a Bridge whose IRQ output 0 is
    the CPU's IRQ input; the refused windows recorded at CHECKS.
    """
    cpu = _cpu(m)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, READER)
    window = m.shared_memory['shm']
    flags = []
    # 0: a region larger than the permitted window (IR/Python level)
    _check(flags, lambda: m.add_shared_ram('big', None, SHM_SIZE,
                                           fd=window),
           'ValueError', 'outside the window')
    backing = m.add_shared_ram('shm', None, B_PERMIT, fd=window)
    m.add_alias('shm_win', B_WIN, backing, 0, B_WIN_SIZE)
    # 1, 2: alias windows outside the backing (Python level)
    _check(flags, lambda: m.add_alias('bad1', 0x3100_0000, backing,
                                      B_PERMIT, 0x1000),
           'ValueError', 'outside the target')
    _check(flags, lambda: m.add_alias('bad2', 0x3100_0000, backing,
                                      B_PERMIT - 0x1000, 0x2000),
           'ValueError', 'outside the target')
    # 3: the same refused by the C backstop (pyqemu_board_add_region)
    # pylint: disable=protected-access
    _check(flags, lambda: m._ext._board_add_region(
        m.handle, 'alias', 'bad3', 0x2000, None, 0x3100_0000, None,
        backing.path, B_PERMIT - 0x1000), 'QEMUError', 'outside the target')
    # 4: a raw fd range past the end of the file (C level)
    _check(flags, lambda: m.add_shared_ram('raw', None, 2 * SHM_SIZE,
                                           fd=window.fd),
           'QEMUError', 'outside the file')
    # 5: path= is the later shared-file wave
    _check(flags, lambda: m.add_shared_ram('file', None, 0x1000,
                                           path='/dev/shm/x'),
           'NotImplementedError', 'shared-file')
    # 6: an unmapped region has no priority
    _check(flags, lambda: m.add_shared_ram('np', None, 0x1000, fd=window,
                                           priority=1),
           'ValueError', 'unmapped')
    # 7: a page-misaligned window offset
    _check(flags, lambda: m.add_shared_ram('mis', None, 0x1000, fd=window,
                                           offset=0x800),
           'ValueError', 'multiples')
    m.memory.write(CHECKS, struct.pack(f'<{len(flags)}I', *flags))
    dev = m.add_peripheral(Bridge('target'), name='br', base=BASE)
    dev.irq_out[0].connect(cpu._gpio_in(0))


def plain(m):
    """A spinning CPU and the memfd at A_BASE; flush_code checks."""
    _cpu(m)
    sram = m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, SPIN)
    shm = m.add_shared_ram('shm', A_BASE, SHM_SIZE,
                           fd=m.shared_memory['shm'])
    win = m.add_alias('shm_win', B_WIN, shm, 0x1000, 0x1000)
    flags = []
    # 0-2: the flush itself, on the region, a part of it and a window
    for fn in (lambda: m.flush_code(shm),
               lambda: shm.flush_code(0x1000, 0x1000),
               lambda: m.flush_code(win)):
        try:
            fn()
            flags.append(1)
        except Exception as exc:  # pylint: disable=broad-except
            print(f'check: {type(exc).__name__}: {exc}', flush=True)
            flags.append(0)
    # 3: private RAM is not shared RAM (C level)
    _check(flags, lambda: m.flush_code(sram), 'QEMUError', 'not shared RAM')
    # 4: a range outside the region (Python level)
    _check(flags, lambda: m.flush_code(win, 0x800, 0x1000), 'ValueError',
           'outside the region')
    # 5: the C level range check
    # pylint: disable=protected-access
    _check(flags, lambda: m._ext._board_flush_code(m.handle, win.path,
                                                   0x800, 0x1000),
           'QEMUError', 'outside the region')
    m.memory.write(CHECKS, struct.pack(f'<{len(flags)}I', *flags))


def flusher(m):
    """The FLUSHER guest, the memfd at A_BASE, a Flusher at BASE."""
    _cpu(m)
    m.add_ram('sram', 0, 0x1_0000)
    m.memory.write(0, FLUSHER)
    shm = m.add_shared_ram('shm', A_BASE, SHM_SIZE,
                           fd=m.shared_memory['shm'])
    m.add_peripheral(Flusher(shm), name='fl', base=BASE)
