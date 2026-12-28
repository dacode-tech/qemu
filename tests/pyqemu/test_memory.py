#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The ROM, alias and container memory construction helpers (U256):
# Machine.add_rom, add_alias and add_container over the fork's
# pyqemu_board_add_region().  A memory map written as U21 MemoryNode
# values (rom, alias, container, ram, a prioritized overlay) is built
# through the high-level API inside the pyqemu-board construction hook;
# the test checks the resulting regions (kind, address, container,
# priority, alias target), guest-visible behaviour (ROM read-only and
# loaded through address_space_write_rom(), an alias showing its
# target's window, a register block and an alias inside a container,
# the overlay winning by priority), the state after the machine-ready
# reset, and every refusal before QEMU is changed.  U268: an alias of a
# device's MMIO region (and of another region a device owns) shows the
# device to the guest, Device.destroy() of the aliased device (or of the
# parent embedding it) is refused, the alias holds exactly one reference
# on the separately allocated object the target lives in (none for a
# machine-owned target) and releases it once, and a device's region is
# refused as a container by every helper and by the C backstops.  U270:
# Memory.write_rom() loads ROM, Region.unmap() takes a machine region
# out of its container, Region.remove() destroys an alias or container
# (releasing an alias's reference once, so the aliased device can be
# destroyed), every refusal of both and the C refusals behind the
# Python checks; a second machine with main RAM (ram_size=) aliases it.
# U269: Machine.add_ram takes priority= and container= like add_rom, and
# MemoryNode.container maps to the helpers' container= (base relative to
# the container): a RAM node inside the peripheral container at priority
# 1, overlaid by add_ram at priority 2, with add_ram's refusals.  D65: a
# view (Machine.add_view) as the container of every helper, a register
# block and a device's MMIO map, a view's region as alias target, an
# alias of a view without base in the system memory, and attrs= on
# Memory.read/write (tests/pyqemu/test_secure_view.py has the rest).
#
# Machine.local() initializes QEMU in its process, once, so the machine
# scenario runs in a fresh child process that builds one machine,
# reports JSON and exits; this process never imports the extension.
# Run, with the build tree's pyvenv (on an ASan/UBSan build, with the
# environment of tests/pyqemu/meson.build):
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_memory.py \
#       --pkgdir <build>/pyqemu [--module qemu._qemu_arm]
#
# Without --pkgdir (or PYQEMU_PKGDIR) the machine scenario is skipped
# (exit 77).

import argparse
import json
import os
import subprocess
import sys
import traceback

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')

FLASH = 0x0800_0000
SRAM = 0x2000_0000
PERIPH = 0x4000_0000


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _skip_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenario uses an Arm CPU'
    return None


CHILD = r'''
import json, sys
import regblock_build as rb
from pyqemu.board import *
from pyqemu.ir import MemoryNode, SchemaError
target = sys.argv[1]
FLASH, SRAM, PERIPH = 0x0800_0000, 0x2000_0000, 0x4000_0000
SUB_RAM, SUB_ROM = 0x6100_0000, 0x6200_0000
out = {}

# A U21 memory map: a flash ROM aliased at 0 (the STM32 boot alias of
# the schema's example A), an OTP ROM over the start of the flash at a
# higher priority, SRAM, a window on the SRAM, a peripheral container,
# and a RAM inside it at an offset relative to it (U269: container=
# names an earlier container node; priority 1, so it may be overlaid).
NODES = (
    MemoryNode('flash', 'rom', FLASH, 0x10_0000),
    MemoryNode('flash_alias', 'alias', 0x0, 0x10_0000, alias_of='flash'),
    MemoryNode('otp', 'rom', FLASH, 0x1000, priority=1),
    MemoryNode('sram', 'ram', SRAM, 0x1_0000),
    MemoryNode('sram_win', 'alias', 0x3000_0000, 0x100, alias_of='sram',
               alias_offset=0x100),
    MemoryNode('periph', 'container', PERIPH, 0x1_0000),
    MemoryNode('sram2', 'ram', 0x2000, 0x2000, priority=1,
               container='periph'),
)


def build_memory(m, nodes):
    """
    MemoryNode -> the high-level helpers; priority 0 is not overlap, a
    container id names an earlier node.  A lowering rule of this test
    helper, not product coverage: owner must be None in v0 (every helper
    region is the machine's; schema 2.2, a SchemaError in U24).
    """
    regions = {}
    for n in nodes:
        if n.owner is not None:
            raise SchemaError(f'{n.id}: owner must be None in v0')
        prio = n.priority or None
        cont = regions[n.container] if n.container is not None else None
        if n.kind == 'ram':
            r = m.add_ram(n.id, n.base, n.size, priority=prio,
                          container=cont)
        elif n.kind == 'rom':
            r = m.add_rom(n.id, n.base, n.size, priority=prio,
                          container=cont)
        elif n.kind == 'container':
            r = m.add_container(n.id, n.base, n.size, priority=prio,
                                container=cont)
        else:
            r = m.add_alias(n.id, n.base, regions[n.alias_of],
                            offset=n.alias_offset, size=n.size,
                            priority=prio, container=cont)
        regions[n.id] = r
    return regions


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return [type(e).__name__, str(e)]
    return 'ok'


def info(r):
    return [r.path, r.name, r.size, r.addr, r.container, r.ram,
            r.readonly, r.alias_of, r.alias_offset, r.priority]


def rd(m, addr, n=4):
    return m.memory.read(addr, n).hex()


keep = {}


def build(m):
    ext = m._ext
    m.add_cpu(rb.CPU_TYPE)
    r = build_memory(m, NODES)
    keep.update(r)
    periph = r['periph']
    # a register block and a window on the SRAM inside the container
    blk = m.add_register_block(rb.BE_BLOCK, name='blk', base=0x100,
                               container=periph)
    inner = m.add_alias('sram_in_periph', 0x8000, r['sram'], size=0x1000,
                        container=periph)
    keep['inner'] = inner
    # U269: add_ram at priority 2 over the upper half of sram2 (priority
    # 1) in the container; a window on sram2's hidden half shows that
    # the overlay, not sram2, takes the guest's accesses there
    keep['ram3'] = m.add_ram('ram3', 0x3000, 0x1000, priority=2,
                             container=periph)
    hidden = m.add_alias('sram2_hidden', 0x7e00_0000, r['sram2'],
                         offset=0x1000)
    m.memory.write(PERIPH + 0x2000, b'S2S2')
    m.memory.write(PERIPH + 0x3000, b'R3R3')
    out['ram_prio'] = [rd(m, PERIPH + 0x2000), rd(m, PERIPH + 0x3000),
                       rd(m, 0x7e00_0000)]
    m.memory.write(0x7e00_0000, b'HIDE')
    out['ram_prio'] += [rd(m, PERIPH + 0x3000), rd(m, 0x7e00_0000)]
    hidden.close()
    out['ram_refused'] = {
        'overlap': outcome(m.add_ram, 'ram_dup', 0x3000, 0x1000,
                           container=periph),
        'misaligned': outcome(m.add_ram, 'ram_mis', 0x2800, 0x1000,
                              priority=3, container=periph),
        'no_fit': outcome(m.add_ram, 'ram_big', 0xf000, 0x2000,
                          priority=3, container=periph),
        'bad_priority': outcome(m.add_ram, 'ram_bp', 0x5000_2000, 0x1000,
                                priority='1'),
        'bad_container': outcome(m.add_ram, 'ram_bc', 0x5000_2000, 0x1000,
                                 container='periph'),
        'alias_container': outcome(m.add_ram, 'ram_ac', 0, 0x1000,
                                   container=r['flash_alias']),
        # build_memory's lowering rule (no helper takes an owner)
        'owner': outcome(build_memory, m, (
            MemoryNode('ram_own', 'ram', 0x5000_2000, 0x1000,
                       owner='blk'),)),
    }
    # U411: a RAM and a ROM at a 4 KiB-aligned base whose size is not a
    # multiple of 4 KiB: the region keeps the exact size (QEMU rounds
    # only the RAM block), its last byte is the guest's and the first
    # byte past it is unassigned
    sub_ram = m.add_ram('ram_sub', SUB_RAM, 0x2800)
    sub_rom = m.add_rom('rom_sub', SUB_ROM, 0x800)
    m.memory.write(SUB_RAM + 0x27fc, b'TAIL')
    m.memory.write_rom(SUB_ROM + 0x7fc, b'ROMT')
    out['sub_page'] = [info(sub_ram)[2:6], info(sub_rom)[2:7],
                       rd(m, SUB_RAM + 0x27fc), rd(m, SUB_RAM + 0x27ff, 1),
                       outcome(m.memory.read, SUB_RAM + 0x2800, 1)[0],
                       outcome(m.memory.write, SUB_RAM + 0x2800, b'x')[0],
                       rd(m, SUB_ROM + 0x7fc),
                       # a load across the end writes the region's part
                       # only and skips the rest (write_rom skips bytes
                       # off RAM/ROM silently), the byte past stays
                       # unassigned
                       outcome(m.memory.write_rom, SUB_ROM + 0x7fe,
                               b'WXYZ'),
                       rd(m, SUB_ROM + 0x7fc),
                       outcome(m.memory.read, SUB_ROM + 0x800, 1)[0]]
    out['info'] = {k: info(v) for k, v in sorted(keep.items())}
    out['blk'] = [blk.mmio[0].container, rd(m, PERIPH + 0x100)]
    out['no_ram'] = m.ram is None
    # ROM contents come from the loaders' path, not guest writes
    out['load'] = [outcome(m.memory.write_rom, FLASH, b'OTP!'),
                   outcome(m.memory.write_rom, FLASH + 0x1000,
                           bytearray(b'BOOT'))]
    # U270: write_rom() checks its arguments, writes RAM too and skips
    # a register block (MMIO) silently
    reg = rd(m, PERIPH + 0x100)
    out['write_rom'] = [outcome(m.memory.write_rom, FLASH, 'OTP!')[0],
                        outcome(m.memory.write_rom, -1, b'x')[0],
                        outcome(m.memory.write_rom, PERIPH + 0x100,
                                b'\xff' * 4),
                        rd(m, PERIPH + 0x100) == reg,
                        outcome(m.memory.write_rom, SRAM + 0x200, b'RAM!'),
                        rd(m, SRAM + 0x200)]
    out['rom'] = [rd(m, FLASH), rd(m, FLASH + 0x1000), rd(m, 0x1000),
                  rd(m, 0x0)]
    out['rom_write'] = [outcome(m.memory.write, FLASH + 0x1000, b'XXXX')[0],
                        outcome(m.memory.write, 0x1000, b'XXXX')[0],
                        rd(m, FLASH + 0x1000)]
    # the RAM through both windows, and back
    m.memory.write(SRAM + 0x100, b'\x11\x22\x33\x44')
    m.memory.write(SRAM, b'\xaa\xbb\xcc\xdd')
    out['windows'] = [rd(m, 0x3000_0000), rd(m, PERIPH + 0x8000)]
    m.memory.write(0x3000_0004, b'\x55\x66\x77\x88')
    out['back'] = rd(m, SRAM + 0x104)
    out['beyond_window'] = outcome(m.memory.read, 0x3000_0100, 4)[0]
    out['unassigned'] = outcome(m.memory.read, PERIPH + 0x4000, 4)[0]
    # U268: an alias of the register block's MMIO region shows the
    # device, both ways, and the device cannot go while it exists
    dev_region = Region(m, '/machine/blk/BEBLK[0]')
    rc = ext._refcount
    blk_alias = m.add_alias('blk_alias', 0x5100_0000, dev_region)
    keep['blk_alias'] = blk_alias
    out['dev_alias'] = [info(blk_alias)[2:5] + info(blk_alias)[7:9],
                        rd(m, 0x5100_0000)]
    m.memory.write(0x5100_0000, b'\xde\xad\xbe\xef')
    out['dev_alias'] += [rd(m, PERIPH + 0x100), rd(m, 0x5100_0000)]
    m.memory.write(PERIPH + 0x100, b'\x01\x02\x03\x04')
    out['dev_alias'] += [rd(m, 0x5100_0000),
                         ext.sysbus_mmio_info(blk.handle, 0)['aliased']]
    out['destroy_aliased'] = outcome(blk.destroy)
    out['after_destroy_refused'] = [blk.closed, blk.realized,
                                    blk.mmio[0].container,
                                    rd(m, PERIPH + 0x100),
                                    rd(m, 0x5100_0000)]
    # a device's own alias (not its sysbus region) as target: the alias
    # holds the device, whose destroy() is refused by that reference
    nor = Device('cfi.pflash02', name='nor', width=4, mappings=2,
                 **{'sector-length': 0x1000, 'num-blocks': 1})
    m.attach(nor, name='nor')
    nor_region = Region(m, nor.path + '/pflash-alias[0]')
    nor_alias = m.add_alias('nor_alias', 0x5200_0000, nor_region)
    out['nor_alias'] = [nor_alias.alias_of, nor_alias.size,
                        ext.sysbus_mmio_info(nor.handle, 0)['aliased'],
                        outcome(nor.destroy), nor.realized]
    nor_region.close()
    # Reference counts: the flat views hold a reference on the owner of
    # every region they render, and an old view drops its own through
    # call_rcu().  A machine-owned target takes no reference on the
    # machine (a cycle): an alias of an empty machine container renders
    # nothing, it is in a machine container (the mapping takes none),
    # and close() drops the returned wrapper's; drained, the count is
    # unchanged.
    empty = m.add_container('empty', 0x7200_0000, 0x1000)
    ext._drain_call_rcu()
    ms_rc = [rc(m.handle)]
    m.add_alias('empty_alias', 0x9000, empty, size=0x100,
                container=periph).close()
    ext._drain_call_rcu()
    ms_rc.append(rc(m.handle))
    out['ms_rc'] = ms_rc
    out['empty_release'] = ext._board_alias_release(
        m.handle, '/machine/empty_alias[0]')
    empty.close()
    # A device target (blk owns its region and was allocated by
    # object_new()): the alias holds exactly one reference on blk.  It
    # is mapped under the OTP ROM at a lower priority, so no flat view
    # renders it (none refers to blk for it), and the mapping's own
    # reference is on the machine (the alias's owner); drained, the
    # count rises by one.  Then the release seam (U270's alias
    # removal): back to the baseline once, then nothing.
    ext._drain_call_rcu()
    before = rc(blk.handle)
    rel = m.add_alias('blk_rel', FLASH, dev_region, priority=-1)
    ext._drain_call_rcu()
    out['release'] = [rc(blk.handle) - before,
                      ext._board_alias_release(m.handle, rel.path),
                      rc(blk.handle) - before,
                      ext._board_alias_release(m.handle, rel.path),
                      rc(blk.handle) - before,
                      ext._board_alias_release(m.handle,
                                               r['flash_alias'].path)]
    # a region of an embedded child (the GIC inside a15mpcore_priv): the
    # alias holds the parent, whose allocation the GIC lives in, not the
    # GIC (which no view refers to the parent for: exact counts), and
    # the parent's destroy() is refused
    mp = Device('a15mpcore_priv', **{'num-irq': 64})
    m.attach(mp, name='mp')
    gic_region = Region(m, mp.path + '/gic/gic_dist[0]')
    gic = gic_region.handle
    mp_rc = [rc(mp.handle)]
    gic_alias = m.add_alias('gic_alias', 0x5400_0000, gic_region)
    ext._drain_call_rcu()
    mp_rc.append(rc(mp.handle))
    out['embedded'] = [mp_rc[1] - mp_rc[0], outcome(mp.destroy),
                       mp.realized, gic_alias.alias_of,
                       ext.sysbus_mmio_info(mp.handle, 0)['aliased']]
    # its release drops the parent's reference, not the GIC's
    gic_rc = rc(gic)
    mp_rc.append(rc(mp.handle))
    out['embedded_release'] = [
        ext._board_alias_release(m.handle, gic_alias.path),
        rc(mp.handle) - mp_rc[2], rc(gic) - gic_rc,
        ext._board_alias_release(m.handle, gic_alias.path)]
    # (the GIC stays reachable: mp stays realized and parented)
    gic_region.close()
    # a device's region is no container: every helper, then the C
    # backstops behind them
    blk2 = m.add_register_block(rb.BE_BLOCK, name='blk2')
    dpath = dev_region.path
    out['lifetime'] = [ext.memory_region_info(dpath)['machine_lifetime'],
                       ext.memory_region_info(periph.path)
                       ['machine_lifetime'],
                       ext.memory_region_info(ext.system_memory_path())
                       ['machine_lifetime']]
    out['dev_container'] = {
        'rom': outcome(m.add_rom, 'drom', 0, 0x1000, container=dev_region),
        'ram': outcome(m.add_ram, 'dram', 0, 0x1000, priority=1,
                       container=dev_region),
        'container': outcome(m.add_container, 'dc', 0, 0x4,
                             container=dev_region),
        'alias': outcome(m.add_alias, 'da', 0, r['sram'], size=0x4,
                         container=dev_region),
        'register_block': outcome(m.add_register_block, rb.BE_BLOCK,
                                  name='blk3', base=0, container=dev_region),
        'mmio_map': outcome(blk2.mmio[0].map, 0, container=dev_region),
        'c_board': outcome(ext._board_add_region, m.handle, 'container',
                           'dc2', 0x4, dpath, 0),
        'c_mmio': outcome(ext._mmio_map_in, blk2.handle, 0, dpath, 0),
    }
    out['dev_container_clean'] = ['blk3' not in m.props,
                                  blk2.mmio[0].contained,
                                  ext.memory_region_info(dpath)['size']]
    # refusals, each before QEMU is changed
    # nested containers, and a legal alias of the outer one
    outer = m.add_container('outer', 0x7000_0000, 0x2000)
    innerc = m.add_container('innerc', 0x0, 0x1000, container=outer)
    outer_alias = m.add_alias('outer_alias', 0x7100_0000, outer)
    out['refused'] = {
        'cycle': outcome(m.add_alias, 'loop', 0x0, periph, size=0x100,
                         container=periph),
        'nested_cycle': outcome(m.add_alias, 'loop2', 0x0, outer,
                                size=0x100, container=innerc),
        'alias_chain_cycle': outcome(m.add_alias, 'loop3', 0x0,
                                     outer_alias, size=0x100,
                                     container=innerc),
        'system_memory': outcome(m.add_alias, 'loop4', 0x6000_0000,
                                 m.memory, size=0x1000),
        'alias_container': outcome(m.add_rom, 'x', 0, 0x1000,
                                   container=r['flash_alias']),
        'no_fit': outcome(m.add_container, 'big', 0xf000, 0x2000,
                          container=periph),
        'overlap': outcome(m.add_rom, 'dup', FLASH + 0x2000, 0x1000),
        'overlap_in': outcome(m.add_container, 'c2', 0x8800, 0x100,
                              container=periph),
        'ram_block_name': outcome(m.add_rom, 'sram', 0x5000_0000, 0x1000),
        'misaligned_rom': outcome(m.add_rom, 'r1', 0x5000_0800, 0x1000),
        'window_outside': outcome(m.add_alias, 'w', 0x5000_0000,
                                  r['sram'], offset=0x1_0000),
        'window_too_big': outcome(m.add_alias, 'w', 0x5000_0000,
                                  r['sram'], offset=0x100, size=0x1_0000),
        'bad_name': outcome(m.add_container, 'a b', 0x5000_0000, 0x100),
        'bad_target': outcome(m.add_alias, 'w', 0x5000_0000, 'sram'),
        'bad_priority': outcome(m.add_container, 'p', 0x5000_0000, 0x100,
                                priority=True),
        'empty': outcome(m.add_container, 'e', 0x5000_0000, 0),
        'offset_none': outcome(m.add_alias, 'on', 0x5000_0000, r['sram'],
                               offset=None),
    }
    # U270: the C refusals that the Python checks pre-empt, called
    # directly; none changes the machine
    sram_path = r['sram'].path
    out['c_refused'] = {
        'no_fit': outcome(ext._board_add_region, m.handle, 'container',
                          'c_big', 0x2000, periph.path, 0xf000),
        'overlap': outcome(ext._board_add_region, m.handle, 'rom', 'c_dup',
                           0x1000, None, FLASH + 0x2000),
        'alias_container': outcome(ext._board_add_region, m.handle, 'rom',
                                   'c_ac', 0x1000, r['flash_alias'].path, 0),
        'alias_no_target': outcome(ext._board_add_region, m.handle, 'alias',
                                   'c_nt', 0x100, None, 0x5800_0000),
        'target_not_alias': outcome(ext._board_add_region, m.handle,
                                    'container', 'c_ta', 0x100, None,
                                    0x5800_0000, None, sram_path),
        'window_outside': outcome(ext._board_add_region, m.handle, 'alias',
                                  'c_wo', 0x100, None, 0x5800_0000, None,
                                  sram_path, 0x1_0000),
    }
    out['c_refused_clean'] = [
        outcome(ext.memory_region_info, f'/machine/{n}[0]')[0]
        for n in ('c_big', 'c_dup', 'c_ac', 'c_nt', 'c_ta', 'c_wo')] + [
        ext.memory_region_overlap(0x5800_0000, 0x1000),
        ext.memory_region_overlap_in(periph.path, 0xf000, 0x1000)]
    # U270: Region.unmap(): the region stays, resolvable and unmapped
    ua = m.add_alias('ua', 0x7300_0000, r['sram'], size=0x100)
    out['unmap'] = [rd(m, 0x7300_0000), outcome(ua.unmap),
                    outcome(m.memory.read, 0x7300_0000, 4)[0], ua.mapped,
                    ua.container, ua.path, ua.alias_of, outcome(ua.unmap)]
    ua_path = ua.path
    # Region.remove() of an unmapped alias, a mapped alias and a mapped
    # container: the wrapper closes, another wrapper goes stale
    out['unmap'] += [outcome(ua.remove), ua.closed,
                     outcome(lambda: ua.path)[0],
                     outcome(ext.memory_region_info, ua_path)[0]]
    ra = m.add_alias('ra', 0x7400_0000, r['sram'], size=0x100)
    stale = Region(m, ra.path)
    rcont = m.add_container('rc', 0x7500_0000, 0x1000)
    out['remove'] = [rd(m, 0x7400_0000), outcome(ra.remove),
                     outcome(m.memory.read, 0x7400_0000, 4)[0], ra.closed,
                     outcome(lambda: stale.size)[0], outcome(rcont.remove),
                     rcont.closed, ext.memory_region_overlap(0x7500_0000,
                                                             0x1000)]
    stale.close()
    # the refusals, each before anything changes
    ram2 = m.add_ram('ram2', 0x7b00_0000, 0x1000)
    tc = m.add_container('tc', 0x7600_0000, 0x100)
    ta = m.add_alias('ta', 0x7700_0000, tc)
    out['remove_refused'] = {
        'ram': outcome(ram2.remove),
        'rom': outcome(r['otp'].remove),
        'c_ram': outcome(ext._board_remove_region, m.handle, ram2.path),
        'children': outcome(periph.remove),
        'aliased': outcome(tc.remove),
        'aliased_unmap': outcome(tc.unmap),
        'c_aliased': outcome(ext._board_remove_region, m.handle, tc.path),
        'c_aliased_unmap': outcome(ext._board_unmap_region, m.handle,
                                   tc.path),
        'system_memory': outcome(m.memory.remove),
        'system_memory_unmap': outcome(m.memory.unmap),
    }
    out['remove_refused_clean'] = [ram2.mapped, r['otp'].mapped,
                                   periph.mapped, tc.mapped, ta.mapped,
                                   rd(m, PERIPH + 0x100)]
    # an unmapped alias still points at its target: refused until the
    # alias goes
    ta.unmap()
    out['alias_target'] = [outcome(tc.remove), tc.closed, outcome(ta.remove),
                           outcome(tc.remove), tc.closed]
    # a device's region is not the machine's to unmap or remove
    blk4 = m.add_register_block(rb.BE_BLOCK, name='blk4', base=0x7800_0000)
    b4 = Region(m, '/machine/blk4/BEBLK[0]')
    out['dev_region'] = [outcome(b4.unmap), outcome(b4.remove),
                         blk4.mmio[0].mapped]
    # U268 + U270: removing the alias of a device's region releases the
    # holder once, and the device can go.  A visible alias first (the
    # flat view also refers to blk4 for it)...
    reg4 = rd(m, 0x7800_0000)
    ext._drain_call_rcu()
    before = rc(blk4.handle)
    a4 = m.add_alias('a4', 0x7900_0000, b4)
    out['dev_remove'] = [rd(m, 0x7900_0000) == reg4,
                         outcome(blk4.destroy)[0],
                         ext._board_alias_holding(m.handle, blk4.handle)]
    a4.remove()
    ext._drain_call_rcu()
    out['dev_remove'] += [rc(blk4.handle) - before,
                          ext._board_alias_holding(m.handle, blk4.handle),
                          ext.sysbus_mmio_info(blk4.handle, 0)['aliased']]
    # ...then one in an unmapped container, which no view renders:
    # exactly one reference, kept by unmap(), dropped once by remove()
    hid = m.add_container('hid', 0x7c00_0000, 0x1000)
    hid.unmap()
    h4 = m.add_alias('h4', 0, b4, container=hid)
    ext._drain_call_rcu()
    counts = [rc(blk4.handle) - before]
    h4.unmap()
    ext._drain_call_rcu()
    counts.append(rc(blk4.handle) - before)
    h4.remove()
    ext._drain_call_rcu()
    counts.append(rc(blk4.handle) - before)
    out['dev_counts'] = counts + [outcome(hid.remove)]
    b4.close()
    out['dev_remove'] += [outcome(blk4.destroy), blk4.closed]
    # for the ready machine
    keep['rdy'] = m.add_alias('rdy', 0x7a00_0000, r['sram'], size=0x100)
    keep['rdyc'] = m.add_container('rdyc', 0x7d00_0000, 0x100)
    # nothing was added by a refusal: the names are still free
    out['after_refusals'] = [
        info(m.add_container('big', 0x5000_0000, 0x100))[:4],
        info(m.add_rom('dup', 0x5000_1000, 0x1000))[:4],
        info(m.add_ram('ram_dup', 0x5000_2000, 0x1000))[:4],
    ]
    dev_region.close()


m = Machine._local(target, build, {}, [])
# the machine-ready reset keeps ROM and RAM contents
out['ready'] = [rd(m, FLASH), rd(m, 0x1000), rd(m, 0x3000_0000),
                rd(m, PERIPH + 0x100), rd(m, 0x5100_0000)]
out['ready_ram'] = [rd(m, PERIPH + 0x2000), rd(m, PERIPH + 0x3000)]
out['ready_sub'] = [rd(m, SUB_RAM + 0x27fc), rd(m, SUB_ROM + 0x7fc),
                    outcome(m.memory.read, SUB_RAM + 0x2800, 1)[0],
                    outcome(m.memory.write, SUB_RAM + 0x2800, b'x')[0],
                    outcome(m.memory.read, SUB_ROM + 0x800, 1)[0]]
# U270 on the ready machine: write_rom, unmap (an alias, the OTP ROM)
# and remove
rdy, rdyc = keep['rdy'], keep['rdyc']
out['ready_u270'] = [outcome(m.memory.write_rom, FLASH + 0x10, b'RDY!'),
                     rd(m, FLASH + 0x10), rd(m, 0x7a00_0000),
                     outcome(rdy.unmap),
                     outcome(m.memory.read, 0x7a00_0000, 4)[0],
                     rdy.container, outcome(rdy.remove), rdy.closed,
                     outcome(rdyc.remove), rdyc.closed,
                     outcome(keep['otp'].unmap), rd(m, FLASH),
                     keep['otp'].mapped]
out['after_hook'] = [outcome(m.add_rom, 'late', 0x6000_0000, 0x1000)[0],
                     outcome(m.add_alias, 'late', 0x6000_0000,
                             keep['sram'])[0],
                     outcome(m.add_container, 'late', 0x6000_0000,
                             0x1000)[0]]
sram = keep['sram']
m.close()
out['after_close'] = [outcome(sram.unmap)[0], outcome(sram.remove)[0]]
print(json.dumps(out))
'''


# U270: the main RAM (ram_size=, ms->ram) as alias target and container,
# in a machine of its own: the alias holds the RAM's memory backend once,
# through unmap(), until remove(); the RAM itself is not the machine's to
# unmap or remove.
RAM_CHILD = r'''
import json, sys
import regblock_build as rb
from pyqemu.board import *
target = sys.argv[1]
out = {}


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return [type(e).__name__, str(e)]
    return 'ok'


def rd(m, addr, n=4):
    return m.memory.read(addr, n).hex()


keep = {}


def build(m):
    ext = m._ext
    rc = ext._refcount
    m.add_cpu(rb.CPU_TYPE)
    ram = m.ram
    keep['ram'] = ram
    out['ram'] = [ram is not None, ram.size, ram.container, ram.ram,
                  ext.memory_region_info(ram.path)['machine_lifetime']]
    # two windows on the same RAM bytes, both ways
    win = m.add_alias('ram_win', 0x2000_0000, ram, offset=0x1000,
                      size=0x1000)
    m.add_alias('ram_twin', 0x2100_0000, ram, offset=0x1000, size=0x100)
    keep['win'] = win
    m.memory.write(0x2000_0000, b'\x12\x34\x56\x78')
    m.memory.write(0x2100_0004, b'\x9a\xbc\xde\xf0')
    out['win'] = [win.alias_of == ram.path, win.alias_offset,
                  rd(m, 0x2000_0000), rd(m, 0x2100_0000),
                  rd(m, 0x2000_0004)]
    # container=m.ram: a ROM inside the main RAM, seen through a window
    rom = m.add_rom('ram_rom', 0x4000, 0x1000, container=ram)
    m.add_alias('rom_win', 0x2200_0000, ram, offset=0x4000, size=0x1000)
    out['ram_container'] = [rom.container == ram.path,
                            outcome(m.memory.write_rom, 0x2200_0000,
                                    b'ROM!'),
                            rd(m, 0x2200_0000),
                            outcome(m.memory.write, 0x2200_0000,
                                    b'XXXX')[0],
                            rd(m, 0x2200_0000)]
    # the main RAM is not the machine's region
    out['ram_refused'] = [
        outcome(ram.unmap), outcome(ram.remove),
        outcome(ext._board_unmap_region, m.handle, ram.path),
        outcome(ext._board_remove_region, m.handle, ram.path)]
    # an alias of the main RAM holds its memory backend: exactly once in
    # an unmapped container (no flat view renders it), through unmap(),
    # until remove()
    backend = ext.memory_region_ref(ram.path)
    hid = m.add_container('hid', 0x3000_0000, 0x1000)
    hid.unmap()
    ext._drain_call_rcu()
    base = rc(backend)
    h = m.add_alias('h', 0, ram, size=0x100, container=hid)
    ext._drain_call_rcu()
    counts = [rc(backend) - base]
    h.unmap()
    ext._drain_call_rcu()
    counts.append(rc(backend) - base)
    h.remove()
    ext._drain_call_rcu()
    counts.append(rc(backend) - base)
    out['holder'] = counts + [h.closed, outcome(hid.remove)]
    ext.object_unref(backend)


m = Machine._local(target, build, {'ram_size': 0x10000}, [])
win = keep['win']
out['ready'] = [rd(m, 0x2000_0000), rd(m, 0x2200_0000), outcome(win.unmap),
                outcome(m.memory.read, 0x2000_0000, 4)[0],
                outcome(win.remove), win.closed, rd(m, 0x2100_0000)]
m.close()
print(json.dumps(out))
'''


# D65: a view (Machine.add_view) is accepted wherever container= is:
# the region helpers, a register block, a device's MMIO map, and as an
# alias target; its base (the system memory at -1) is not an overlap,
# its own regions are; a view without base is empty, and an alias of it
# shows it in the system memory.  Memory.read/write take attrs=.
VIEW_CHILD = r'''
import json, sys
import regblock_build as rb
from pyqemu.board import *
target = sys.argv[1]
out = {}


def outcome(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except BaseException as e:
        return [type(e).__name__, str(e)]
    return 'ok'


def rd(r, addr, n=4):
    try:
        return r.read(addr, n).hex()
    except BaseException as e:
        return type(e).__name__


def build(m):
    m.add_cpu(rb.CPU_TYPE)
    m.add_ram('sram', 0x2000_0000, 0x1_0000)
    v = m.add_view('v')
    e = m.add_view('e', base=None)
    rom = m.add_rom('vrom', 0x2000_0000, 0x1000, container=v)
    c = m.add_container('vc', 0x4000_0000, 0x1_0000, container=v)
    m.add_ram('vram', 0x1000, 0x1000, container=c)
    blk = m.add_register_block(rb.BE_BLOCK, name='vblk', base=0x5000_0000,
                               container=v)
    win = m.add_alias('vwin', 0x3000_0000, rom, container=e)
    dma = Device('pl080', downstream=e)
    m.attach(dma, name='vdma')
    dma.mmio[0].map(0x6000_0000, container=v)
    m.add_alias('eshow', 0x7000_0000, e, size=0x4000_0000)
    out['containers'] = [rom.container, c.container, win.container,
                         dma.mmio[0].container, win.alias_of]
    m.memory.write(0x2000_0000, b'SYS!')
    m.memory.write(0x2000_2000, b'BASE')
    v.write(0x4000_1000, b'VRAM')
    # the view's ROM, loaded through the system memory: eshow shows e,
    # whose vwin shows the ROM
    m.memory.write_rom(0xa000_0000, b'ROM!')
    out['reads'] = [rd(v, 0x2000_0000), rd(v, 0x2000_2000),
                    rd(m.memory, 0x2000_0000), rd(v, 0x4000_1000),
                    rd(m.memory, 0x4000_1000), rd(v, 0x5000_0000),
                    rd(m.memory, 0x5000_0000), rd(e, 0x3000_0000),
                    rd(m.memory, 0xa000_0000), rd(e, 0x2000_0000),
                    rd(v, 0x6000_0000),
                    outcome(v.write, 0x2000_0000, b'XXXX')[0]]
    out['overlap'] = [
        outcome(m.add_ram, 'vdup', 0x2000_0000, 0x1000, container=v)[0],
        outcome(m.add_rom, 'vrom2', 0x8000_0000, 0x1000, container=v),
        outcome(m.add_ram, 'vbig', 0, 0x1000, container=v),
    ]
    out['attrs'] = [m.memory.read(0x2000_0000, 4,
                                  attrs=Attrs(secure=True)).hex(),
                    outcome(m.memory.write, 0x2000_0008, b'ATTR',
                            attrs=Attrs(user=True)),
                    rd(m.memory, 0x2000_0008),
                    outcome(m.memory.read, 0, 4, attrs=1)[0]]


m = Machine._local(target, build, {}, [])
out['ready'] = [rd(m.memory, 0x2000_0000)]
m.close()
print(json.dumps(out))
'''


def run_child(timeout=180, script=None):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', script or CHILD, _target()],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), (
        f'a sanitizer reported an error:\n{proc.stderr}')
    return json.loads(proc.stdout.splitlines()[-1])


def test_memory_map():
    """The stored verify of U256: rom, alias and container nodes."""
    out = run_child()
    info = out['info']
    # [path, name, size, addr, container, ram, readonly, alias_of,
    #  alias_offset, priority]
    sysmem = info['flash'][4]
    assert sysmem is not None
    assert info['flash'] == ['/machine/flash[0]', 'flash', 0x10_0000,
                             FLASH, sysmem, True, True, None, 0, 0]
    assert info['otp'] == ['/machine/otp[0]', 'otp', 0x1000, FLASH,
                           sysmem, True, True, None, 0, 1]
    assert info['flash_alias'] == ['/machine/flash_alias[0]', 'flash_alias',
                                   0x10_0000, 0, sysmem, False, False,
                                   '/machine/flash[0]', 0, 0]
    assert info['sram'][5:7] == [True, False]
    assert info['sram_win'][2:4] == [0x100, 0x3000_0000]
    assert info['sram_win'][7:9] == ['/machine/sram[0]', 0x100]
    assert info['periph'] == ['/machine/periph[0]', 'periph', 0x1_0000,
                              PERIPH, sysmem, False, False, None, 0, 0]
    assert info['inner'][2:5] == [0x1000, 0x8000, '/machine/periph[0]']
    assert info['inner'][7] == '/machine/sram[0]'
    # U269: a RAM node inside the container, base relative, priority 1,
    # and add_ram's overlay over it at priority 2
    assert info['sram2'] == ['/machine/sram2[0]', 'sram2', 0x2000, 0x2000,
                             '/machine/periph[0]', True, False, None, 0, 1]
    assert info['ram3'] == ['/machine/ram3[0]', 'ram3', 0x1000, 0x3000,
                            '/machine/periph[0]', True, False, None, 0, 2]
    assert out['ram_prio'] == ['53325332', '52335233', '00000000',
                               '52335233', '48494445'], out['ram_prio']
    rref = out['ram_refused']
    for key, kind, text in (
            ('overlap', 'ValueError', 'overlaps the region ram3'),
            ('misaligned', 'ValueError', 'base must be a multiple of 0x1000'),
            ('no_fit', 'ValueError', 'does not fit'),
            ('bad_priority', 'TypeError', 'priority must be an int'),
            ('bad_container', 'TypeError', 'container must be a Region'),
            ('alias_container', 'ValueError', 'is an alias'),
            ('owner', 'SchemaError', 'owner must be None')):
        assert rref[key][0] == kind and text in rref[key][1], \
            (key, rref[key])
    # a device's region inside the container, at a relative offset
    assert out['blk'] == ['/machine/periph[0]', '11223344']
    # ROM: loaded through address_space_write_rom(), the OTP wins by
    # priority over the flash it overlays, and the boot alias shows the
    # flash itself (the OTP is not inside the flash)
    assert out['no_ram'] is True
    assert out['load'] == ['ok', 'ok']
    # U270: write_rom() refuses bad arguments, skips the register block
    # (not RAM or ROM) without an error and writes RAM
    assert out['write_rom'] == ['TypeError', 'ValueError', 'ok', True, 'ok',
                                '52414d21'], out['write_rom']
    assert out['rom'] == ['4f545021', '424f4f54', '424f4f54', '00000000']
    # the guest cannot write it, directly or through the alias
    assert out['rom_write'] == ['MemoryAccessError', 'MemoryAccessError',
                                '424f4f54']
    # windows on the RAM, both ways
    assert out['windows'] == ['11223344', 'aabbccdd']
    assert out['back'] == '55667788'
    assert out['beyond_window'] == 'MemoryAccessError'
    assert out['unassigned'] == 'MemoryAccessError'
    # U411: a size that is not a multiple of 4 KiB is the guest's exactly
    # (0x6100_0000/0x6200_0000 are SUB_RAM/SUB_ROM of CHILD)
    assert out['sub_page'] == [
        [0x2800, 0x6100_0000, sysmem, True],
        [0x800, 0x6200_0000, sysmem, True, True],
        '5441494c', '4c', 'MemoryAccessError', 'MemoryAccessError',
        '524f4d54', 'ok', '524f5758', 'MemoryAccessError'], \
        out['sub_page']
    assert out['ready_sub'] == ['5441494c', '524f5758', 'MemoryAccessError',
                                'MemoryAccessError', 'MemoryAccessError'], \
        out['ready_sub']
    # U268: the alias of the device's region, both ways
    assert out['dev_alias'] == [
        [0x4, 0x5100_0000, sysmem, '/machine/blk/BEBLK[0]', 0],
        '11223344', 'deadbeef', 'deadbeef', '01020304', True]
    assert out['destroy_aliased'][0] == 'RuntimeError' and \
        'MMIO region 0 is the target of a mapped alias' in \
        out['destroy_aliased'][1], out['destroy_aliased']
    # the refused destroy changed nothing
    assert out['after_destroy_refused'] == [
        False, True, '/machine/periph[0]', '01020304', '01020304']
    nor = out['nor_alias']
    assert nor[0] == '/machine/nor/pflash-alias[0]' and nor[1:3] == [
        0x1000, False], nor
    assert nor[3][0] == 'RuntimeError' and \
        'the alias nor_alias shows a region' in nor[3][1], nor
    assert nor[4] is True
    # none on the machine for a machine-owned target, and no record
    assert out['ms_rc'][0] == out['ms_rc'][1], out['ms_rc']
    assert out['empty_release'] is False
    # the device target's reference, released exactly once; a
    # machine-target alias holds nothing
    assert out['release'] == [1, True, 0, False, 0, False], out['release']
    # the embedded GIC's region: the parent is held, not the GIC, and
    # the release drops that one reference once
    emb = out['embedded']
    assert emb[0] == 1, emb
    assert out['embedded_release'] == [True, -1, 0, False], \
        out['embedded_release']
    assert emb[1][0] == 'RuntimeError' and \
        'the alias gic_alias shows a region' in emb[1][1], emb
    assert emb[2:] == [True, '/machine/mp/gic/gic_dist[0]', False], emb
    assert out['lifetime'] == [False, True, True]
    dc = out['dev_container']
    for key in ('rom', 'ram', 'container', 'alias', 'register_block',
                'mmio_map'):
        assert dc[key][0] == 'ValueError' and \
            "device's region" in dc[key][1], (key, dc[key])
    assert dc['c_board'][0] == 'QEMUError' and \
        "a device's region is refused" in dc['c_board'][1], dc
    assert dc['c_mmio'][0] == 'ValueError' and \
        'does not live as long as the machine' in dc['c_mmio'][1], dc
    assert out['dev_container_clean'] == [True, False, 0x4]
    ref = out['refused']
    assert ref['cycle'][0] == 'QEMUError' and \
        'contains the container' in ref['cycle'][1], ref
    assert ref['nested_cycle'][0] == 'QEMUError' and \
        'contains the container innerc' in ref['nested_cycle'][1], ref
    assert ref['alias_chain_cycle'][0] == 'QEMUError' and \
        'contains the container innerc' in ref['alias_chain_cycle'][1], ref
    assert ref['system_memory'][0] == 'QEMUError' and \
        'not owned by the machine or a device' in \
        ref['system_memory'][1], ref
    assert ref['alias_container'][0] == 'ValueError' and \
        'is an alias' in ref['alias_container'][1], ref
    assert ref['no_fit'][0] == 'ValueError' and \
        'does not fit' in ref['no_fit'][1], ref
    assert ref['overlap'][0] == 'ValueError' and \
        'overlaps' in ref['overlap'][1], ref
    assert ref['overlap_in'][0] == 'ValueError' and \
        'sram_in_periph' in ref['overlap_in'][1], ref
    assert ref['ram_block_name'][0] == 'QEMUError' and \
        'RAM block sram exists' in ref['ram_block_name'][1], ref
    assert ref['misaligned_rom'][0] == 'ValueError', ref
    assert ref['window_outside'][0] == 'ValueError', ref
    assert ref['window_too_big'][0] == 'ValueError', ref
    assert ref['bad_name'][0] == 'ValueError', ref
    assert ref['bad_target'][0] == 'TypeError', ref
    assert ref['bad_priority'][0] == 'TypeError', ref
    assert ref['empty'][0] == 'ValueError', ref
    assert ref['offset_none'] == ['TypeError', 'offset must be an int'], ref
    assert out['after_refusals'] == [
        ['/machine/big[0]', 'big', 0x100, 0x5000_0000],
        ['/machine/dup[0]', 'dup', 0x1000, 0x5000_1000],
        ['/machine/ram_dup[0]', 'ram_dup', 0x1000, 0x5000_2000]]
    # U270: the C refusals behind the Python checks
    cref = out['c_refused']
    for key, text in (('no_fit', 'does not fit in the container'),
                      ('overlap', 'overlaps the region'),
                      ('alias_container', 'is an alias'),
                      ('alias_no_target', 'only an alias, has a target'),
                      ('target_not_alias', 'only an alias, has a target'),
                      ('window_outside', 'is outside the target')):
        assert cref[key][0] == 'QEMUError' and text in cref[key][1], \
            (key, cref[key])
    assert out['c_refused_clean'] == ['KeyError'] * 6 + [None, None], \
        out['c_refused_clean']
    # U270: unmap() keeps the region; remove() destroys it
    unmap = out['unmap']
    assert unmap[:7] == ['aabbccdd', 'ok', 'MemoryAccessError', False, None,
                         '/machine/ua[0]', '/machine/sram[0]'], unmap
    assert unmap[7][0] == 'ValueError' and 'is not mapped' in unmap[7][1], \
        unmap
    assert unmap[8:] == ['ok', True, 'ValueError', 'KeyError'], unmap
    assert out['remove'] == ['aabbccdd', 'ok', 'MemoryAccessError', True,
                             'KeyError', 'ok', True, None], out['remove']
    rr = out['remove_refused']
    for key, kind, text in (
            ('ram', 'ValueError', 'is RAM or ROM'),
            ('rom', 'ValueError', 'is RAM or ROM'),
            ('c_ram', 'QEMUError', 'is RAM or ROM'),
            ('children', 'QEMUError', 'has subregions'),
            ('aliased', 'ValueError', 'target of a mapped alias'),
            ('aliased_unmap', 'ValueError', 'target of a mapped alias'),
            ('c_aliased', 'QEMUError', 'target of a mapped alias'),
            ('c_aliased_unmap', 'QEMUError', 'target of a mapped alias'),
            ('system_memory', 'QEMUError', 'not one the machine created'),
            ('system_memory_unmap', 'ValueError', 'is not mapped')):
        assert rr[key][0] == kind and text in rr[key][1], (key, rr[key])
    assert out['remove_refused_clean'] == [True, True, True, True, True,
                                           '01020304'], \
        out['remove_refused_clean']
    at = out['alias_target']
    assert at[0][0] == 'QEMUError' and \
        'is the target of an alias' in at[0][1], at
    assert at[1:] == [False, 'ok', 'ok', True], at
    dreg = out['dev_region']
    assert dreg[0][0] == 'QEMUError' and \
        'not one the machine created' in dreg[0][1], dreg
    assert dreg[1][0] == 'QEMUError' and \
        'not one the machine created' in dreg[1][1], dreg
    assert dreg[2] is True, dreg
    # the alias of blk4's region: refused destroy, then released once
    assert out['dev_remove'] == [True, 'RuntimeError', 'a4', 0, None, False,
                                 'ok', True], out['dev_remove']
    assert out['dev_counts'] == [1, 1, 0, 'ok'], out['dev_counts']
    # on the ready machine
    assert out['ready_u270'] == ['ok', '52445921', 'aabbccdd', 'ok',
                                 'MemoryAccessError', None, 'ok', True, 'ok',
                                 True, 'ok', '00000000', False], \
        out['ready_u270']
    assert out['after_close'] == ['RuntimeError', 'RuntimeError'], \
        out['after_close']
    # contents survive the machine-ready reset
    # (the register block's reset shows through its alias too)
    assert out['ready'] == ['4f545021', '424f4f54', '11223344', '11223344',
                            '11223344']
    assert out['ready_ram'] == ['53325332', '52335233'], out['ready_ram']
    assert out['after_hook'] == ['RuntimeError'] * 3


test_memory_map.machine = True


def test_ram_alias():
    """U270: the main RAM (ms->ram) as alias target and container."""
    out = run_child(script=RAM_CHILD)
    assert out['ram'] == [True, 0x10000, None, True, True], out['ram']
    assert out['win'] == [True, 0x1000, '12345678', '12345678',
                          '9abcdef0'], out['win']
    assert out['ram_container'] == [True, 'ok', '524f4d21',
                                    'MemoryAccessError', '524f4d21'], \
        out['ram_container']
    rr = out['ram_refused']
    assert rr[0][0] == 'ValueError' and 'mapped alias' in rr[0][1], rr
    assert rr[1][0] == 'ValueError' and 'mapped alias' in rr[1][1], rr
    for r in rr[2:]:
        assert r[0] == 'QEMUError' and \
            'not one the machine created' in r[1], rr
    # held once, kept through unmap(), released once by remove()
    assert out['holder'] == [1, 1, 0, True, 'ok'], out['holder']
    assert out['ready'] == ['12345678', '524f4d21', 'ok',
                            'MemoryAccessError', 'ok', True, '12345678'], \
        out['ready']


test_ram_alias.machine = True


def test_view_container():
    """D65: a view wherever container= is accepted; attrs= on Memory."""
    out = run_child(script=VIEW_CHILD)
    assert out['containers'] == ['/machine/v[0]'] * 2 + \
        ['/machine/e[0]', '/machine/v[0]', '/machine/vrom[0]'], \
        out['containers']
    assert out['reads'] == ['524f4d21', '42415345', '53595321', '5652414d',
                            'MemoryAccessError', '11223344',
                            'MemoryAccessError', '524f4d21', '524f4d21',
                            'MemoryAccessError', '00000000',
                            'MemoryAccessError'], out['reads']
    ov = out['overlap']
    assert ov[0] == 'ValueError' and ov[1:] == ['ok', 'ok'], ov
    assert out['attrs'] == ['53595321', 'ok', '41545452', 'TypeError'], \
        out['attrs']
    assert out['ready'] == ['53595321'], out['ready']


test_view_container.machine = True


def main():
    global PKGDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--module', default=MODULE)
    args = parser.parse_args()
    PKGDIR, MODULE = args.pkgdir, args.module
    reason = _skip_reason()
    failed = ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith('test_') or not callable(fn):
            continue
        if getattr(fn, 'machine', False) and reason:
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
