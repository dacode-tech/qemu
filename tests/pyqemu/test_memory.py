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
# refused as a container by every helper and by the C backstops.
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
from pyqemu.ir import MemoryNode
target = sys.argv[1]
FLASH, SRAM, PERIPH = 0x0800_0000, 0x2000_0000, 0x4000_0000
out = {}

# A U21 memory map: a flash ROM aliased at 0 (the STM32 boot alias of
# the schema's example A), an OTP ROM over the start of the flash at a
# higher priority, SRAM, a window on the SRAM, and a peripheral
# container.  MemoryNode has no parent field: device MMIO and the
# helpers' container= put regions into a container.
NODES = (
    MemoryNode('flash', 'rom', FLASH, 0x10_0000),
    MemoryNode('flash_alias', 'alias', 0x0, 0x10_0000, alias_of='flash'),
    MemoryNode('otp', 'rom', FLASH, 0x1000, priority=1),
    MemoryNode('sram', 'ram', SRAM, 0x1_0000),
    MemoryNode('sram_win', 'alias', 0x3000_0000, 0x100, alias_of='sram',
               alias_offset=0x100),
    MemoryNode('periph', 'container', PERIPH, 0x1_0000),
)


def build_memory(m, nodes):
    """MemoryNode -> the high-level helpers; priority 0 is not overlap."""
    regions = {}
    for n in nodes:
        prio = n.priority or None
        if n.kind == 'ram':
            assert prio is None
            r = m.add_ram(n.id, n.base, n.size)
        elif n.kind == 'rom':
            r = m.add_rom(n.id, n.base, n.size, priority=prio)
        elif n.kind == 'container':
            r = m.add_container(n.id, n.base, n.size, priority=prio)
        else:
            r = m.add_alias(n.id, n.base, regions[n.alias_of],
                            offset=n.alias_offset, size=n.size,
                            priority=prio)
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
    out['info'] = {k: info(v) for k, v in sorted(keep.items())}
    out['blk'] = [blk.mmio[0].container, rd(m, PERIPH + 0x100)]
    # ROM contents come from the loaders' path, not guest writes
    out['load'] = [ext._address_space_write_rom(FLASH, b'OTP!'),
                   ext._address_space_write_rom(FLASH + 0x1000, b'BOOT')]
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
    }
    # nothing was added by a refusal: the names are still free
    out['after_refusals'] = [
        info(m.add_container('big', 0x5000_0000, 0x100))[:4],
        info(m.add_rom('dup', 0x5000_1000, 0x1000))[:4],
    ]
    dev_region.close()


m = Machine._local(target, build, {}, [])
# the machine-ready reset keeps ROM and RAM contents
out['ready'] = [rd(m, FLASH), rd(m, 0x1000), rd(m, 0x3000_0000),
                rd(m, PERIPH + 0x100), rd(m, 0x5100_0000)]
out['after_hook'] = [outcome(m.add_rom, 'late', 0x6000_0000, 0x1000)[0],
                     outcome(m.add_alias, 'late', 0x6000_0000,
                             keep['sram'])[0],
                     outcome(m.add_container, 'late', 0x6000_0000,
                             0x1000)[0]]
m.close()
print(json.dumps(out))
'''


def run_child(timeout=180):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join([PKGDIR, SRCROOT, TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', CHILD, _target()],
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
    # a device's region inside the container, at a relative offset
    assert out['blk'] == ['/machine/periph[0]', '11223344']
    # ROM: loaded through address_space_write_rom(), the OTP wins by
    # priority over the flash it overlays, and the boot alias shows the
    # flash itself (the OTP is not inside the flash)
    assert out['load'] == [0, 0]
    assert out['rom'] == ['4f545021', '424f4f54', '424f4f54', '00000000']
    # the guest cannot write it, directly or through the alias
    assert out['rom_write'] == ['MemoryAccessError', 'MemoryAccessError',
                                '424f4f54']
    # windows on the RAM, both ways
    assert out['windows'] == ['11223344', 'aabbccdd']
    assert out['back'] == '55667788'
    assert out['beyond_window'] == 'MemoryAccessError'
    assert out['unassigned'] == 'MemoryAccessError'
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
    for key in ('rom', 'container', 'alias', 'register_block', 'mmio_map'):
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
    assert out['after_refusals'] == [
        ['/machine/big[0]', 'big', 0x100, 0x5000_0000],
        ['/machine/dup[0]', 'dup', 0x1000, 0x5000_1000]]
    # contents survive the machine-ready reset
    # (the register block's reset shows through its alias too)
    assert out['ready'] == ['4f545021', '424f4f54', '11223344', '11223344',
                            '11223344']
    assert out['after_hook'] == ['RuntimeError'] * 3


test_memory_map.machine = True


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
