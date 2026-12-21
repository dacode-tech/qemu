# SPDX-License-Identifier: GPL-2.0-or-later
#
# Register blocks and access scripts for tests/pyqemu/test_regblock.py
# (U257, U259, U261, U266, U280).  Imported by the test (pure Python) and by
# its child processes inside the pyqemu-board construction hook; it never
# imports an extension itself.  The hook_* functions are the U266
# runtime hooks, imported by path ("regblock_build:hook_log") both by
# the C block's RegisterHooks in the child and by the RegisterDispatcher
# model in the test.

import threading

from pyqemu.ir import (
    Access, DeviceNode, Field, Hook, MachineIR, ReadAction, Register,
    RegisterBlock, WriteAction,
)
from pyqemu.peripheral import MEMTX_DECODE_ERROR, PeripheralAccessError
from pyqemu.regblock import migrate_state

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


# --- U266: per-register/field runtime hooks on the C block -----------------

HK_BASE = 0x4000_6000
HK_SIZE = 0x20
HKBE_BASE = 0x4000_7000
HKBE_SIZE = 0x4
# the machine of the child, for hook_reenter only (test code)
MACHINE = []


def _log(ctx, mode):
    ctx.state.setdefault('log', []).append(
        [mode, ctx.register.name, ctx.field.name if ctx.field else None,
         ctx.is_write, ctx.offset, ctx.size, ctx.value, ctx.stored])


def hook_log(ctx):
    """before/observe: record what the hook sees."""
    _log(ctx, 'log')


def hook_after_tag(ctx):
    """after: a write stores bit 8 set as well; a read is unchanged."""
    _log(ctx, 'after')
    return ctx.value | 0x100 if ctx.is_write else None


def hook_counter(ctx):
    """
    replace (register): a read returns the number of reads since reset;
    a write stores only the low byte of the written value.
    """
    if ctx.is_write:
        return ctx.value & 0xff
    ctx.state['n'] = ctx.state.get('n', 0) + 1
    return ctx.state['n']


def hook_w1s(ctx):
    """replace (field): write-one-to-set, which has no Register API mask."""
    if ctx.is_write:
        old = (ctx.stored >> ctx.field.lsb) & ((1 << ctx.field.width) - 1)
        return old | ctx.value
    return ctx.value


def hook_before_fail(ctx):
    """before: a write of 0xbad fails before the commit (MEMTX_ERROR)."""
    if ctx.is_write and ctx.value == 0xbad:
        raise RuntimeError('refused 0xbad')


def hook_after_fail(ctx):
    """after: a write of 0x7e57 returns a str: MEMTX_ERROR, committed."""
    if ctx.is_write and ctx.value == 0x7e57:
        return 'not an int'
    return None


def hook_observe_fail(ctx):
    """observe: a read of 0x5eed fails with a decode error."""
    if not ctx.is_write and ctx.stored == 0x5eed:
        raise PeripheralAccessError('decode', result=MEMTX_DECODE_ERROR)


def hook_reenter(ctx):
    """before: a wrapper call from a hook; pyqemu.board refuses it."""
    try:
        MACHINE[0].memory.read(HK_BASE + 0x14, 4)
    except BaseException as e:
        ctx.state['error'] = type(e).__name__
        raise
    ctx.state['error'] = None


HK_BLOCK = RegisterBlock('HK', 'hk', 'little', 32, registers=(
    reg('CTRL', 0x0, 32, Access.RW, 0x11, fields=(
        Field('ID', 24, 8, Access.RO),
        Field('CFG', 0, 24, Access.RW))),
    # write-once has no Register API mask: allowed under a replace hook
    reg('CNT', 0x4, 32, Access.WRITE_ONCE, 0),
    reg('SET', 0x8, 32, Access.RW, 0, fields=(
        Field('S', 0, 8, Access.RW, on_write=WriteAction.W1S),
        Field('T', 8, 8, Access.RW),
        Field('C', 16, 8, Access.RW, on_read=ReadAction.CLEAR))),
    reg('ERR', 0xc, 32, Access.RW, 0),
    reg('RE', 0x10, 32, Access.RW, 0),
    reg('PLAIN', 0x14, 32, Access.RW, 0x600d),
    reg('EVT', 0x18, 16, Access.RW, 0, on_read=ReadAction.CLEAR),
))
_RB = 'regblock_build:'
HK_HOOKS = (
    Hook('ctrl_obs', 'runtime', 'hk.CTRL', _RB + 'hook_log', 'observe'),
    Hook('ctrl_after', 'runtime', 'hk.CTRL', _RB + 'hook_after_tag',
         'after'),
    Hook('ctrl_before', 'runtime', 'hk.CTRL', _RB + 'hook_log', 'before'),
    Hook('cfg_before', 'runtime', 'hk.CTRL.CFG', _RB + 'hook_log',
         'before'),
    Hook('cnt', 'runtime', 'hk.CNT', _RB + 'hook_counter', 'replace'),
    Hook('set_s', 'runtime', 'hk.SET.S', _RB + 'hook_w1s', 'replace'),
    Hook('set_obs', 'runtime', 'hk.registers.SET', _RB + 'hook_log',
         'observe'),
    Hook('err_before', 'runtime', 'hk.ERR', _RB + 'hook_before_fail',
         'before'),
    Hook('err_after', 'runtime', 'hk.ERR', _RB + 'hook_after_fail',
         'after'),
    Hook('err_obs', 'runtime', 'hk.ERR', _RB + 'hook_observe_fail',
         'observe'),
    Hook('re', 'runtime', 'hk.RE', _RB + 'hook_reenter', 'before'),
    Hook('evt_obs', 'runtime', 'hk.EVT', _RB + 'hook_log', 'observe'),
    # construction-time hooks are validated, never run at access
    Hook('build', 'construct', 'hk', _RB + 'hook_log', 'construct'),
)
HK_NODE = DeviceNode('hk', impl='svd_stub', registers=HK_BLOCK,
                     hooks=HK_HOOKS)
HK_HOOK_IDS = tuple(h.id for h in HK_HOOKS if h.phase == 'runtime')
# (op, offset, size[, value]) on HK_NODE
HK_OPS = (
    ('r', 0x0, 4),
    ('w', 0x0, 4, 0xffffffff), ('r', 0x0, 4),
    ('w', 0x1, 1, 0x00), ('r', 0x3, 1), ('r', 0x0, 2),
    ('r', 0x4, 4), ('r', 0x4, 4), ('w', 0x4, 4, 0x1234), ('r', 0x4, 1),
    ('w', 0x8, 4, 0x00ff0003), ('w', 0x8, 4, 0x00ffff04), ('r', 0x8, 4),
    ('r', 0x8, 4), ('w', 0x8, 1, 0x00),
    ('w', 0xc, 4, 0xbad), ('r', 0xc, 4),
    ('w', 0xc, 4, 0x7e57), ('r', 0xc, 4),
    ('w', 0xc, 4, 0x5eed), ('r', 0xc, 4), ('r', 0xc, 2),
    ('r', 0x10, 4), ('w', 0x10, 4, 1),
    ('w', 0x18, 2, 0x1234), ('r', 0x18, 2), ('r', 0x18, 1),
)
# the no-hook register of HK_NODE: no hook phase may run for these
HK_PLAIN_OPS = (('r', 0x14, 4), ('w', 0x14, 4, 0xabc), ('r', 0x14, 2),
                ('w', 0x15, 1, 0x7f), ('r', 0x14, 4))

# a big-endian hooked register: the lanes of the hooks' view
HKBE_BLOCK = RegisterBlock('HKBE', 'hkbe', 'big', 32, registers=(
    reg('ID', 0x0, 32, Access.RW, 0x11223344),))
HKBE_NODE = DeviceNode('hkbe', impl='svd_stub', registers=HKBE_BLOCK,
                       hooks=(
                           Hook('be_obs', 'runtime', 'hkbe.ID',
                                _RB + 'hook_log', 'observe'),
                           Hook('be_after', 'runtime', 'hkbe.ID',
                                _RB + 'hook_after_tag', 'after')))
HKBE_OPS = (('r', 0x0, 4), ('r', 0x0, 1), ('w', 0x3, 1, 0x00),
            ('r', 0x0, 4), ('r', 0x2, 2))

# a register with only a before hook that succeeds: the default access
# proceeds (a write stored with its masks, a clear-on-read field cleared)
HKB_BASE = 0x4000_a000
HKB_BLOCK = RegisterBlock('HKB', 'hkb', 'little', 32, registers=(
    reg('R', 0x0, 32, Access.RW, 0x5, fields=(
        Field('RO', 24, 8, Access.RO),
        Field('EV', 16, 8, Access.RW, on_read=ReadAction.CLEAR),
        Field('V', 0, 16, Access.RW))),))
HKB_NODE = DeviceNode('hkb', impl='svd_stub', registers=HKB_BLOCK, hooks=(
    Hook('b_before', 'runtime', 'hkb.R', _RB + 'hook_log', 'before'),))
HKB_OPS = (('r', 0x0, 4), ('w', 0x0, 4, 0xffab1234), ('r', 0x0, 4),
           ('r', 0x0, 4), ('w', 0x2, 1, 0x7), ('r', 0x2, 2))

# the callback-cost measurement (U266, tests/pyqemu/regblock_bench.py):
# the same two 32-bit RW registers in two blocks.  COST_NODE has one
# observe hook on R (it counts its calls and notes its thread) and none
# on Q (a register without hooks in a hooked block); COST_BLOCK has no
# hook at all (the no-hook fast path).
COST_BASE = 0x4000_8000
COST_PLAIN_BASE = 0x4000_9000
COST_BLOCK = RegisterBlock('COSTP', 'costp', 'little', 32, registers=(
    reg('R', 0x0, 32, Access.RW, 0), reg('Q', 0x4, 32, Access.RW, 0)))
COST_NODE = DeviceNode('cost', impl='svd_stub', registers=RegisterBlock(
    'COST', 'cost', 'little', 32, registers=COST_BLOCK.registers),
    hooks=(Hook('cost_obs', 'runtime', 'cost.R', _RB + 'hook_count',
                'observe'),))


def hook_count(ctx):
    """observe: count the calls, note the thread of the first."""
    n = ctx.state.get('n', 0)
    if not n:
        ctx.state['thread'] = threading.get_ident()
    ctx.state['n'] = n + 1


def hooked_ir(*nodes):
    """A MachineIR of hooked svd_stub nodes for RegisterDispatcher."""
    return MachineIR('m', 'arm', devices=nodes)


# --- U280 (D41 C): hook-state migration of a hooked block -----------------
#
# HM_NODE: CNT has a replace hook counting the reads (declared n), SH an
# observe hook with declared state of every type, UND an observe hook
# without a declaration (its state does not migrate), BAD an observe
# hook that can put a value of another type or an undeclared key into
# its declared state (the capture then fails), PLAIN no hook.  HMU_NODE
# is a hooked block whose hooks declare nothing: no hook-state data in
# the stream, the U261 fingerprint.

HM_BASE = 0x4000_b000
HM_SIZE = 0x20
HMU_BASE = 0x4000_c000
HMU_SIZE = 0x4


@migrate_state(n=int)
def hook_mig_counter(ctx):
    """replace: a read returns the reads since reset (or restore)."""
    if ctx.is_write:
        return ctx.value & 0xff
    ctx.state['n'] = ctx.state.get('n', 0) + 1
    return ctx.state['n']


@migrate_state(last=int, armed=bool, tag=str, raw=bytes)
def hook_mig_shadow(ctx):
    """observe: every write noted in state of each declarable type."""
    if ctx.is_write:
        ctx.state['last'] = ctx.value
        ctx.state['armed'] = not ctx.state.get('armed', False)
        ctx.state['tag'] = f'w{ctx.value:x}'
        ctx.state['raw'] = ctx.state.get('raw', b'') + bytes(
            [ctx.value & 0xff])


@migrate_state(last=int, armed=bool, tag=str)
def hook_mig_shadow2(ctx):
    """hook_mig_shadow under another declaration (no raw)."""
    if ctx.is_write:
        ctx.state['last'] = ctx.value


@migrate_state(last=int)
def hook_mig_bad(ctx):
    """observe: 0xf10a stores a float, 0x0e an undeclared key."""
    if ctx.is_write:
        if ctx.value == 0xf10a:
            ctx.state['last'] = 1.5
        elif ctx.value == 0x0e:
            ctx.state['extra'] = 1
        else:
            ctx.state['last'] = ctx.value


HM_BLOCK = RegisterBlock('HM', 'hm', 'little', 32, registers=(
    reg('CNT', 0x0, 32, Access.RW, 0),
    reg('SH', 0x4, 32, Access.RW, 0),
    reg('UND', 0x8, 32, Access.RW, 0),
    reg('BAD', 0xc, 32, Access.RW, 0),
    reg('PLAIN', 0x10, 32, Access.RW, 0x600d),
))


def hm_node(shadow='hook_mig_shadow'):
    """HM_NODE, with SH's hook callable shadow."""
    return DeviceNode('hm', impl='svd_stub', registers=HM_BLOCK, hooks=(
        Hook('hm_cnt', 'runtime', 'hm.CNT', _RB + 'hook_mig_counter',
             'replace'),
        Hook('hm_sh', 'runtime', 'hm.SH', _RB + shadow, 'observe'),
        Hook('hm_und', 'runtime', 'hm.UND', _RB + 'hook_count', 'observe'),
        Hook('hm_bad', 'runtime', 'hm.BAD', _RB + 'hook_mig_bad',
             'observe'),
    ))


HM_NODE = hm_node()
HM_HOOK_IDS = ('hm_cnt', 'hm_sh', 'hm_und', 'hm_bad')
HMU_NODE = DeviceNode('hmu', impl='svd_stub', registers=RegisterBlock(
    'HMU', 'hmu', 'little', 32, registers=(reg('R', 0x0, 32, Access.RW, 0),)),
    hooks=(Hook('hmu_obs', 'runtime', 'hmu.R', _RB + 'hook_log',
                'observe'),))
# the source's guest accesses: (block, op, offset[, value]), 32 bits
HM_OPS = (
    ('hm', 'r', 0x0), ('hm', 'r', 0x0), ('hm', 'r', 0x0),
    ('hm', 'w', 0x0, 0x1234),
    ('hm', 'w', 0x4, 0x11), ('hm', 'w', 0x4, 0xa5), ('hm', 'w', 0x4, 0x5a),
    ('hm', 'w', 0x8, 0x77),
    ('hm', 'w', 0x10, 0xbeef),
    ('hmu', 'w', 0x0, 0x42),
)
# the stored values after HM_OPS (descriptor order) and at reset
HM_EXPECT = {'hm': [0x34, 0x5a, 0x77, 0, 0xbeef], 'hmu': [0x42]}
HM_RESET = {'hm': [0, 0, 0, 0, 0x600d], 'hmu': [0]}
# the declared state after HM_OPS (bytes as hex, as the child reports)
HM_STATE = {'hm_cnt': {'n': 3},
            'hm_sh': {'last': 0x5a, 'armed': True, 'tag': 'w5a',
                      'raw': '11a55a'},
            'hm_bad': {}}


def hm_nodes(variant):
    """The (base, size, node) list of a hook-state migration machine."""
    sh = 'hook_mig_shadow2' if variant == 'hdecl' else 'hook_mig_shadow'
    return [(HM_BASE, HM_SIZE, hm_node(sh)), (HMU_BASE, HMU_SIZE, HMU_NODE)]
