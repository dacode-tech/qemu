# SPDX-License-Identifier: GPL-2.0-or-later
#
# Register blocks and access scripts for tests/pyqemu/test_regblock.py
# (U257).  Imported by the test (pure Python) and by its child process
# inside the pyqemu-board construction hook; it never imports an
# extension itself.

from pyqemu.ir import (
    Access, DeviceNode, Field, MachineIR, ReadAction, Register,
    RegisterBlock, WriteAction,
)

CPU_TYPE = 'cortex-a15-arm-cpu'
BASE = 0x4000_0000
BE_BASE = 0x4000_1000
TMP_BASE = 0x4000_2000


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


def machine_ir(block):
    """A MachineIR with one svd_stub device for RegisterDispatcher."""
    return MachineIR('m', 'arm', devices=(
        DeviceNode(block.peripheral, impl='svd_stub', registers=block),))
