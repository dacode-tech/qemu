# SPDX-License-Identifier: GPL-2.0-or-later
#
# Register blocks and access scripts for tests/pyqemu/test_regblock.py
# (U257, U259, U261).  Imported by the test (pure Python) and by its
# child processes inside the pyqemu-board construction hook; it never
# imports an extension itself.

from pyqemu.ir import (
    Access, DeviceNode, Field, MachineIR, ReadAction, Register,
    RegisterBlock, WriteAction,
)

CPU_TYPE = 'cortex-a15-arm-cpu'
BASE = 0x4000_0000
BE_BASE = 0x4000_1000
TMP_BASE = 0x4000_2000
# U259: HOT_BLOCK at HOT_BASE in a 4 KiB region; everything from 0x18 on
# is an uncovered hole, so every access below has its own address.
HOT_BASE = 0x4000_3000
HOT_SIZE = 0x1000
# two more such blocks, for the per-device isolation of the sink
ISOA_BASE = 0x4000_4000
ISOB_BASE = 0x4000_5000
# The OC2 sink's budget, PRB_WARN_BURST in pyqemu-regblock.c: messages
# of one format string logged in full per window of 1 s of host time.
WARN_BURST = 10
# a wait past the window (PRB_WARN_WINDOW_NS)
WARN_WAIT = 1.1


def reg(name, offset, width, access, reset, **kw):
    return Register(name, offset, width, access, reset, (1 << width) - 1,
                    **kw)


# One little-endian block with every native rule: a read-only field,
# a one-to-clear field, a clear-on-read register, a write-only register,
# mixed widths (8/16/32/64) and an uncovered hole at 0x18-0x1f.
LE_BLOCK = RegisterBlock('BLK', 'blk', 'little', 32, registers=(
    reg('CTRL', 0x0, 32, Access.RW, 0x12345678, fields=(
        Field('ID', 24, 8, Access.RO),
        Field('CFG', 0, 24, Access.RW))),
    reg('STAT', 0x4, 32, Access.RW, 0xff, fields=(
        Field('FLAGS', 0, 8, Access.RW, on_write=WriteAction.W1C),)),
    reg('DATA', 0x8, 16, Access.RO, 0xbeef, on_read=ReadAction.CLEAR),
    reg('KEY', 0xc, 8, Access.WO, 0x5a),
    reg('BIG', 0x10, 64, Access.RW, 0x1122334455667788),
))
LE_SIZE = 0x20

# One big-endian 32-bit register: byte lanes count from the MSB.
BE_BLOCK = RegisterBlock('BEBLK', 'beblk', 'big', 32, registers=(
    reg('ID', 0x0, 32, Access.RW, 0x11223344),
))
BE_SIZE = 0x4

# (op, offset, size[, value]) on the little-endian block
LE_OPS = (
    ('r', 0x0, 4),
    ('w', 0x0, 4, 0xffffffff), ('r', 0x0, 4),
    ('w', 0x1, 1, 0x00), ('r', 0x0, 4), ('r', 0x3, 1),
    ('r', 0x4, 4), ('w', 0x4, 4, 0x0f), ('r', 0x4, 4),
    ('r', 0x8, 2), ('r', 0x8, 2),
    ('r', 0xc, 1), ('w', 0xc, 1, 0xa5), ('r', 0xc, 1),
    ('r', 0x10, 8), ('r', 0x14, 4), ('w', 0x14, 4, 0xcafef00d),
    ('r', 0x10, 8),
    ('r', 0x18, 4), ('w', 0x18, 4, 0x1234),
    ('r', 0x2, 4),
)
BE_OPS = (
    ('r', 0x0, 4), ('r', 0x0, 1), ('r', 0x3, 1),
    ('w', 0x1, 1, 0xaa), ('r', 0x0, 4),
)


# U259: the registers of LE_BLOCK under the device id (log prefix) 'hot'
HOT_BLOCK = RegisterBlock('HOT', 'hot', 'little', 32,
                          registers=LE_BLOCK.registers)
ISOA_BLOCK = RegisterBlock('ISOA', 'isoa', 'little', 32,
                           registers=LE_BLOCK.registers)
ISOB_BLOCK = RegisterBlock('ISOB', 'isob', 'little', 32,
                           registers=LE_BLOCK.registers)

# U259 (OC2): 40 reads, one format string at 40 distinct addresses (over
# the budget), and 3 writes (the other format string, under it); after
# the device reset, 16 more reads (a second, shorter group); after a
# wait past the window, 13 more (they end that group, then a third).
HOT_READS = tuple(('r', 0x100 + 4 * i, 4) for i in range(40))
HOT_WRITES = tuple(('w', 0x800 + 4 * i, 4, i) for i in range(3))
HOT_READS2 = tuple(('r', 0x400 + 4 * i, 4) for i in range(16))
HOT_READS3 = tuple(('r', 0x600 + 4 * i, 4) for i in range(13))
# 13 reads on each of two devices, interleaved: each over its own budget
ISO_READS = tuple(('r', 0x100 + 4 * i, 4) for i in range(13))
# then 11 on the first: one over the budget, a group of one
ISO_READS2 = tuple(('r', 0x200 + 4 * i, 4) for i in range(11))
# then 12: a group of two (first and last, nothing suppressed)
ISO_PAIR = tuple(('r', 0x300 + 4 * i, 4) for i in range(12))
# then 13 writes over the write budget, with 3 reads (the other format
# string) between the first ones: the two groups stay apart
ISO_WRITES = tuple(('w', 0x900 + 4 * i, 4, i) for i in range(13))
ISO_MIXED = tuple(op for i, w in enumerate(ISO_WRITES)
                  for op in ((w, ('r', 0x380 + 4 * i, 4)) if i < 3
                             else (w,)))


# U261 (OC7-A): the migration roundtrip.  The source and every
# destination build the blocks of mig_blocks(variant) in their order,
# each at its own base in a region of MIG_SIZE bytes.  MIG_LE covers the
# widths 8/16/32/64, a read-only field, a one-to-clear field, a
# clear-on-read register the guest can write (EVT: its value survives
# only if nothing reads it) and a write-only register; MIG_BE and
# MIG_BE2 have one layout (big-endian, 8/16/32) under two names.
MIG_SIZE = 0x20
MIG_BASES = {'mig': 0x4000_0000, 'migbe': 0x4000_1000,
             'migbe2': 0x4000_2000}
_MIG_LE_REGS = (
    reg('CTRL', 0x0, 32, Access.RW, 0x12345678, fields=(
        Field('ID', 24, 8, Access.RO),
        Field('CFG', 0, 24, Access.RW))),
    reg('STAT', 0x4, 32, Access.RW, 0xff, fields=(
        Field('FLAGS', 0, 8, Access.RW, on_write=WriteAction.W1C),)),
    reg('EVT', 0x8, 16, Access.RW, 0, on_read=ReadAction.CLEAR),
    reg('KEY', 0xc, 8, Access.WO, 0x5a),
    reg('BIG', 0x10, 64, Access.RW, 0x1122334455667788),
)
MIG_LE = RegisterBlock('MIG', 'mig', 'little', 32, registers=_MIG_LE_REGS)
_MIG_BE_REGS = (
    reg('ID', 0x0, 32, Access.RW, 0x11223344),
    reg('HALF', 0x4, 16, Access.RW, 0x5566),
    reg('BYTE', 0x6, 8, Access.RW, 0x77),
)
MIG_BE = RegisterBlock('MIGBE', 'migbe', 'big', 32, registers=_MIG_BE_REGS)
MIG_BE2 = RegisterBlock('MIGBE2', 'migbe2', 'big', 32,
                        registers=_MIG_BE_REGS)
# the mismatched destinations: one reset value, one more register
MIG_LE_RESET = RegisterBlock('MIG', 'mig', 'little', 32, registers=(
    reg('CTRL', 0x0, 32, Access.RW, 0x12345679, fields=(
        Field('ID', 24, 8, Access.RO),
        Field('CFG', 0, 24, Access.RW))),) + _MIG_LE_REGS[1:])
MIG_LE_EXTRA = RegisterBlock('MIG', 'mig', 'little', 32,
                             registers=_MIG_LE_REGS + (
                                 reg('EXTRA', 0x18, 32, Access.RW, 0),))

# The source's guest writes, (block, offset, size, value), in the byte
# order of each block; MIG_EXPECT is the state they leave (descriptor
# order), none of it a reset value.
MIG_WRITES = (
    ('mig', 0x0, 4, 0x00abcdef),            # CTRL: the RO ID stays 0x12
    ('mig', 0x4, 4, 0x0f),                  # STAT: W1C clears 0x0f
    ('mig', 0x8, 2, 0x5aa5),                # EVT: clear-on-read, unread
    ('mig', 0xc, 1, 0xa5),                  # KEY: write-only
    ('mig', 0x10, 8, 0x0123456789abcdef),   # BIG
    ('migbe', 0x0, 4, 0xdeadbeef),
    ('migbe', 0x4, 2, 0xa1b2),
    ('migbe', 0x6, 1, 0xc3),
    ('migbe2', 0x0, 4, 0xfeedface),
    ('migbe2', 0x4, 2, 0x0bad),
    ('migbe2', 0x6, 1, 0x3c),
)
MIG_RESET = {'mig': [0x12345678, 0xff, 0, 0x5a, 0x1122334455667788],
             'migbe': [0x11223344, 0x5566, 0x77],
             'migbe2': [0x11223344, 0x5566, 0x77]}
MIG_EXPECT = {'mig': [0x12abcdef, 0xf0, 0x5aa5, 0xa5, 0x0123456789abcdef],
              'migbe': [0xdeadbeef, 0xa1b2, 0xc3],
              'migbe2': [0xfeedface, 0x0bad, 0x3c]}


def mig_blocks(variant):
    """The (device name, block) list of a migration machine, in order."""
    blocks = {'source': (MIG_LE, MIG_BE, MIG_BE2),
              'same': (MIG_LE, MIG_BE, MIG_BE2),
              'reset': (MIG_LE_RESET, MIG_BE, MIG_BE2),
              'extra': (MIG_LE_EXTRA, MIG_BE, MIG_BE2),
              # one layout, two names, in the other realize order
              'swap': (MIG_LE, MIG_BE2, MIG_BE)}[variant]
    return [(b.peripheral, b) for b in blocks]


def machine_ir(block):
    """A MachineIR with one svd_stub device for RegisterDispatcher."""
    return MachineIR('m', 'arm', devices=(
        DeviceNode(block.peripheral, impl='svd_stub', registers=block),))
