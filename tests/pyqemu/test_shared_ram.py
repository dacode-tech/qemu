#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# M1 shared RAM (D60, D70): the RAM_FD region kind, the memfd handoff of
# Machine.spawn(shared_memory=), migration/snapshot refusal and the
# explicit code flush (stm32mp1-bringup.md section 3).
#
# - pyqemu.shared.SharedMemory/SharedWindow and the shared_memory=
#   option checks, without QEMU;
# - two spawned pyqemu-board children share one memfd that this
#   process (the coordinator) created: A's guest writes a word into
#   shared RAM and rings a link doorbell; on that link barrier B's ISR
#   reads the word through B's alias window and B's guest stores it.
#   B is handed only a window of the memfd: a region larger than it and
#   alias windows outside it are refused (Python and C levels), as are
#   a raw fd range past the file, path= (NotImplementedError until the
#   shared-file wave) and the other bad arguments (shared_build.reader);
# - a spawned child with shared RAM refuses QMP migrate and HMP savevm
#   with the shared RAM's blocker; its build checked flush_code's
#   targets and ranges (shared_build.plain);
# - flush_code: a spawned child's guest runs FUNC from shared RAM; this
#   process patches FUNC in the memfd (another process's write): the
#   stale translation keeps running until the guest's write to a Python
#   peripheral requests PeripheralHandle.flush_code, after which the
#   new code runs (shared_build.flusher);
# - one local machine (fresh child): Machine.local(shared_memory=), the
#   MachineIR shared_memory lowering (an unmapped backing and an alias
#   window), accesses through the window seen in the memfd and back.
#
# Run it with the build tree's pyvenv (protobuf installed and the link
# schema generated for the two-child scenario); on an ASan/UBSan build
# preload the runtime as tests/pyqemu/meson.build does:
#
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#       <build>/pyvenv/bin/python3 tests/pyqemu/test_shared_ram.py \
#       --pkgdir <build>/pyqemu --gendir <build> [--module qemu._qemu_arm]
#
# or with pytest and PYQEMU_PKGDIR / PYQEMU_LINK_GENDIR set.  Without
# PYQEMU_PKGDIR or with a non-Arm module the machine scenarios skip;
# without the protobuf runtime or the schema the linked one skips
# (exit 77 without pytest when anything skipped).

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time
import traceback

try:
    import pytest
except ImportError:  # the meson run
    pytest = None

PKGDIR = os.environ.get('PYQEMU_PKGDIR')
GENDIR = os.environ.get('PYQEMU_LINK_GENDIR')
MODULE = os.environ.get('PYQEMU_MODULE', 'qemu._qemu_arm')
TESTS = os.path.dirname(os.path.abspath(__file__))
SRCROOT = os.path.dirname(os.path.dirname(TESTS))
for _path in (SRCROOT, os.path.join(SRCROOT, 'python'), TESTS):
    if _path not in sys.path:
        sys.path.append(_path)

# pylint: disable=wrong-import-position
import shared_build as sb  # noqa: E402  (pure Python)
from pyqemu import shared  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
TIMEOUT = 120

link = None     # pyqemu.link, once the runtime is known


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _machine_reason():
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    if not hasattr(os, 'memfd_create'):
        return 'no memfd (Linux only)'
    return None


def _link_reason():
    global link  # pylint: disable=global-statement
    reason = _machine_reason()
    if reason is not None:
        return reason
    try:
        import google.protobuf  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    if not GENDIR:
        return 'PYQEMU_LINK_GENDIR (or --gendir) is not set'
    # pylint: disable=import-outside-toplevel
    import pyqemu.link as link_mod
    try:
        link_mod.load_schema(GENDIR)
    except link_mod.SchemaUnavailable as exc:
        return f'no schema: {exc}'
    link = link_mod
    return None


def _mark(fn, attr, reason_fn):
    setattr(fn, attr, True)
    if pytest is not None:
        reason = reason_fn()
        fn = pytest.mark.skipif(reason is not None, reason=str(reason))(fn)
    return fn


def machine(fn):
    return _mark(fn, 'machine', _machine_reason)


def linked(fn):
    return _mark(fn, 'linked', _link_reason)


def raises(exc, fn, *args, contains=None, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc as e:
        return contains is None or contains in str(e)
    return False


# --- Without QEMU ----------------------------------------------------------

def test_shared_memory_object():
    page = shared.PAGE_SIZE
    for bad, exc in ((0, ValueError), (-page, ValueError), (page + 1,
                                                             ValueError),
                     (1.0, TypeError), (True, TypeError)):
        assert raises(exc, shared.SharedMemory, 'x', bad), bad
    for bad in ('', 'a/b', 3):
        assert raises(ValueError, shared.SharedMemory, bad, page), bad
    shm = shared.SharedMemory('t', 4 * page)
    fd = shm.fd
    assert os.fstat(fd).st_size == 4 * page
    assert shm.read(0, 8) == bytes(8)
    shm.write(page - 2, b'\x01\x02\x03\x04')
    assert shm.read(page - 2, 4) == b'\x01\x02\x03\x04'
    assert raises(ValueError, shm.read, 4 * page - 2, 4)
    assert raises(ValueError, shm.write, -1, b'x')
    w = shm.window(page, 2 * page)
    assert (w.name, w.offset, w.size, w.fd) == ('t', page, 2 * page, fd)
    assert shm.window().size == 4 * page
    assert shm.window(page).size == 3 * page
    assert raises(ValueError, shm.window, 3 * page, 2 * page,
                  contains='outside')
    assert raises(ValueError, shm.window, 1, page)
    assert raises(ValueError, shm.window, 0, 0)
    # sealed against resizing, not against writes
    assert raises(PermissionError, os.ftruncate, fd, page)
    assert raises(PermissionError, os.ftruncate, fd, 8 * page)
    assert os.fstat(fd).st_size == 4 * page
    # the constructor validates too
    for args, exc in ((('', 3, 0, page), ValueError),
                      (('x', -1, 0, page), ValueError),
                      (('x', 3, 1, page), ValueError),
                      (('x', 3, 0, 0), ValueError),
                      (('x', 3.0, 0, page), TypeError)):
        assert raises(exc, shared.SharedWindow, *args), args
    assert raises(ValueError, shared.SharedWindow, 't', -1, 0, 8 * page,
                  memory=shm, contains='outside')
    # the spawn option, checked before anything is launched
    # pylint: disable=import-outside-toplevel,protected-access
    from pyqemu import board
    assert [x.name for x in board._shared_windows([shm])] == ['t']
    assert board._shared_windows(None) == []
    assert raises(TypeError, board._shared_windows, shm)
    assert raises(TypeError, board._shared_windows, [3])
    assert raises(ValueError, board._shared_windows, [shm, w],
                  contains='twice')
    assert w._config() == {'name': 't', 'fd': fd, 'offset': page,
                           'size': 2 * page}
    assert raises(TypeError, board.Machine.spawn, 'arm', 'm:f',
                  shared_memory=3)
    shm.close()
    shm.close()
    assert shm.closed
    assert raises(ValueError, lambda: shm.fd)
    assert raises(ValueError, lambda: w.fd)
    assert raises(ValueError, board._shared_windows, [shm])
    assert raises(OSError, os.fstat, fd)
    # the child's window over an inherited copy, closed once
    shm = shared.SharedMemory('u', page)
    copy = os.dup(shm.fd)
    inh = shared.SharedWindow._inherited({'name': 'u', 'fd': copy,
                                          'offset': 0, 'size': page})
    assert inh.fd == copy
    inh._close_inherited()
    inh._close_inherited()
    assert raises(ValueError, lambda: inh.fd, contains='inside build')
    assert raises(OSError, os.fstat, copy)
    assert raises(ValueError, shared.SharedWindow._inherited,
                  {'name': 'u', 'fd': 3, 'offset': 1, 'size': page})
    with shm:
        pass
    assert shm.closed


# --- Spawned children -------------------------------------------------------

def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def spawn(build, **opts):
    return board().Machine.spawn(_target(), f'shared_build:{build}',
                                 pythonpath=[PKGDIR, TESTS],
                                 launch_timeout=TIMEOUT,
                                 shutdown_timeout=TIMEOUT, **opts)


def xp(p, addr):
    """One 32-bit word at the guest physical addr, read over QMP."""
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /1wx {addr:#x}'})
    return int(re.search(r':\s*(0x[0-9a-f]+)', out).group(1), 16)


def wait_for(pred, timeout=TIMEOUT, what='condition'):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError(f'timeout waiting for {what}')
        time.sleep(0.02)


def check_exit(p, code=0):
    assert p.exitcode == code, (p.exitcode, p.output)
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output


def checks(p, n):
    return [xp(p, sb.CHECKS + 4 * i) for i in range(n)]


def word(shm, off):
    return struct.unpack('<I', shm.read(off, 4))[0]


@linked
def test_two_children_share_memfd():
    coord = link.Coordinator()
    coord.connect('a', 'br.irq', 'b', 'br.irq')
    a = b = None
    shm = shared.SharedMemory('shm', sb.SHM_SIZE)
    try:
        # B is handed only [0, B_PERMIT) of the memfd
        b = spawn('reader', link=coord, peer_id='b',
                  shared_memory=[shm.window(0, sb.B_PERMIT)])
        coord.wait_peer('b', 10)
        a = spawn('writer', link=coord, peer_id='a', shared_memory=[shm])
        coord.wait_peer('a', 10)
        assert checks(b, 8) == [1] * 8, (checks(b, 8), b.output)
        wait_for(lambda: xp(a, sb.RESULT) == sb.MAGIC, what="A's guest")
        # the link barrier: B's ISR ran on A's doorbell and read the
        # shared word A's guest stored before ringing
        wait_for(lambda: xp(b, sb.RESULT) == 1, what="B's ISR")
        assert xp(b, sb.RESULT + 4) == sb.DATA
        assert xp(b, sb.B_WIN + sb.DATA_OFF) == sb.DATA
        assert xp(a, sb.A_BASE + sb.DATA_OFF) == sb.DATA
        assert word(shm, sb.DATA_OFF) == sb.DATA
        # and the other way: this process writes, both children see it
        shm.write(0x200, struct.pack('<I', 0x1234_5678))
        assert xp(a, sb.A_BASE + 0x200) == 0x1234_5678
        assert xp(b, sb.B_WIN + 0x200) == 0x1234_5678
        # B's shared RAM block is its permitted window only
        blocks = b.qmp('human-monitor-command',
                       **{'command-line': 'info ramblock'})
        row = next(line.split() for line in blocks.splitlines()
                   if line.split()[:1] == ['shm'])
        assert int(row[-3], 16) == sb.B_PERMIT, blocks
        # the coordinator's memfd may close: the children keep mapping
        shm.close()
        assert xp(b, sb.B_WIN + sb.DATA_OFF) == sb.DATA
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
    finally:
        for p in (a, b):
            if p is not None:
                p.kill()
        coord.close()
        shm.close()


@machine
def test_migration_and_snapshot_refused():
    p = None
    with shared.SharedMemory('shm', sb.SHM_SIZE) as shm:
        try:
            p = spawn('plain', shared_memory=[shm])
            assert checks(p, 6) == [1] * 6, (checks(p, 6), p.output)
            try:
                p.qmp('migrate', uri='exec:cat > /dev/null')
            except board().MachineError as exc:
                assert 'shared RAM (shm)' in str(exc), str(exc)
            else:
                raise AssertionError('migrate was not refused')
            out = p.qmp('human-monitor-command',
                        **{'command-line': 'savevm snap0'})
            assert 'shared RAM (shm)' in out, out
            assert p.qmp('query-status')['status'] == 'running'
            info = p.qmp('query-migrate')
            assert info.get('status') in (None, 'none', 'setup', 'failed'), \
                info
            p.close()
            check_exit(p)
        finally:
            if p is not None:
                p.kill()


@machine
def test_flush_code():
    p = None
    with shared.SharedMemory('shm', sb.SHM_SIZE) as shm:
        shm.write(0, sb.FUNC)
        try:
            p = spawn('flusher', shared_memory=[shm])
            wait_for(lambda: xp(p, sb.RESULT) == sb.MAGIC1,
                     what='the first call')
            assert xp(p, sb.RESULT + 4) == 1
            # another process's write: QEMU's code tracking never sees it
            shm.write(0, sb.FUNC_PATCH)
            shm.write(sb.GO_OFF, struct.pack('<I', 1))
            wait_for(lambda: xp(p, sb.RESULT) == sb.MAGIC2,
                     what='the flushed call')
            # the guest's memory view has the patch, the stale
            # translation ran until the flush at the release point
            assert xp(p, sb.A_BASE) == 0xe3a00002
            assert xp(p, sb.RESULT + 8) == 1, 'no stale translation?'
            assert xp(p, sb.RESULT + 12) == 2, 'the flush did not apply'
            assert xp(p, sb.BASE) == 1          # one flush request
            p.close()
            check_exit(p)
            assert 'flush_code' not in p.output, p.output
        finally:
            if p is not None:
                p.kill()


LOCAL = r'''
import json, struct, sys, dataclasses
from pyqemu.board import Machine
from pyqemu.shared import SharedMemory
from pyqemu.construct import construct_from_ir
from pyqemu.ir import MachineIR, MemoryNode, SharedRAM, DeviceNode
target = sys.argv[1]
shm = SharedMemory('ipc', 0x10000)
other = SharedMemory('other', 0x1000)
out = {}
ir = MachineIR('shared-ir', target, shared_memory=(SharedRAM('ipc', 0x8000),),
    memory=(MemoryNode('sram', 'ram', 0, 0x1000),
            MemoryNode('ipc_win', 'alias', 0x7000_0000, 0x4000,
                       alias_of='ipc', alias_offset=0x1000)),
    devices=(DeviceNode('cpu0', role='cpu', impl='qom',
                        qom_type='cortex-a15-arm-cpu'),))
def build(m):
    c = construct_from_ir(m, ir)
    out['regions'] = sorted(c.regions)
    out['backing_mapped'] = c.regions['ipc'].mapped
    out['win_size'] = c.regions['ipc_win'].size
    out['shared'] = sorted(m.shared_memory)
    c.regions['ipc_win'].flush_code()
m = Machine.local(target, build, shared_memory=[shm.window(0x2000),
                                                other])
m.memory.write(0x7000_0010, b'\xaa\xbb\xcc\xdd')
# the window starts at alias_offset 0x1000 of the backing, which starts
# at offset 0x2000 of the memfd
out['memfd'] = shm.read(0x3010, 4).hex()
shm.write(0x3020, b'\x11\x22\x33\x44')
out['guest'] = m.memory.read(0x7000_0020, 4).hex()
m.close()
shm.close()
other.close()
print(json.dumps(out))
'''


def run_child(body, timeout=180):
    env = dict(os.environ)
    env['PYTHONPATH'] = os.pathsep.join(
        [PKGDIR, SRCROOT, os.path.join(SRCROOT, 'python'), TESTS])
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    proc = subprocess.run([sys.executable, '-c', body, _target()],
                          env=env, cwd=PKGDIR, check=False,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=timeout)
    assert proc.returncode == 0, (
        f'child exited with {proc.returncode}:\n{proc.stderr}')
    assert not any(r in proc.stderr for r in SANITIZER_REPORTS), proc.stderr
    return json.loads(proc.stdout.splitlines()[-1])


@machine
def test_local_ir_lowering():
    out = run_child(LOCAL)
    assert out['regions'] == ['ipc', 'ipc_win', 'sram'], out
    assert out['backing_mapped'] is False
    assert out['win_size'] == 0x4000
    assert out['shared'] == ['ipc', 'other']
    assert out['memfd'] == 'aabbccdd'
    assert out['guest'] == '11223344'


FLUSHES = r'''
import json, sys
from pyqemu.board import (Machine, MMIORegion, AccessSize, Peripheral,
                          PeripheralAccessError, Attrs)
from pyqemu.shared import SharedMemory
target = sys.argv[1]
shm = SharedMemory('shm', 0x10000)
out = {}
class Twice(Peripheral):
    REGIONS = (MMIORegion('ctl', 0x10, valid=AccessSize(4, 4),
                          impl=AccessSize(4, 4)),)
    def reset(self, kind):
        pass
    def write(self, region, offset, value, size, attrs):
        # two refused flushes, then a valid one, in one callback
        self.handle.flush_code(self.sram, 0, 0x1000)
        self.handle.flush_code(self.sram, 0x1000, 0x1000)
        self.handle.flush_code(self.shm)
p = Twice()
def build(m):
    p.sram = m.add_ram('sram', 0, 0x10000)
    p.shm = m.add_shared_ram('shm', 0x2000_0000, 0x10000, fd=shm)
    out['dev'] = m.add_peripheral(p, name='tw', base=0x4000_0000)
m = Machine.local(target, build, shared_memory=[shm])
dev = out.pop('dev')
m.memory.write(0x4000_0000, b'\x01\x00\x00\x00')
b = dev._binding
out['errors'] = b.errors
out['last'] = b.last_error
out['pending'] = len(p.handle._flushes)
# a Region without a known size needs an explicit size
try:
    p.handle.flush_code(p.sram)
    out['infer'] = None
except ValueError as e:
    out['infer'] = str(e)
p.handle._flushes.clear()
# a handle-backed raw binding without flushes= is refused
try:
    m._ext._peripheral_bind(dev.handle, p, [], PeripheralAccessError,
                            Attrs, unstamped=[])
    out['bind'] = None
except ValueError as e:
    out['bind'] = str(e)
m.close()
shm.close()
print(json.dumps(out))
'''


@machine
def test_refused_flushes_in_one_callback():
    out = run_child(FLUSHES)
    # both refused flushes recorded, no abort on the second (a fresh
    # Error per flush), the valid one ran, the list was drained
    assert out['errors'] == 2, out
    assert 'flush_code' in out['last'] and 'not shared RAM' in out['last']
    assert out['pending'] == 0
    assert 'positive size' in out['infer'], out
    assert 'flushes=' in out['bind'], out


ONLY_MIGRATABLE = r'''
import json, sys
from pyqemu.board import Machine
from pyqemu.shared import SharedMemory
target = sys.argv[1]
shm = SharedMemory('shm', 0x10000)
out = {}
def build(m):
    try:
        m.add_shared_ram('shm', 0x2000_0000, 0x10000, fd=shm)
        out['error'] = None
    except Exception as e:
        out['error'] = [type(e).__name__, str(e)]
    # the duplicate was closed: only this process's memfd remains
    import os
    n = 0
    for f in os.listdir('/proc/self/fd'):
        try:
            n += os.readlink(f'/proc/self/fd/{f}').startswith(
                '/memfd:pyqemu-shm')
        except OSError:
            pass    # the listing's own descriptor
    out['fds'] = n
m = Machine._local(target, build, {}, ['-only-migratable'],
                   {'shm': shm.window()})
m.close()
shm.close()
print(json.dumps(out))
'''


@machine
def test_only_migratable_refuses_shared_ram():
    out = run_child(ONLY_MIGRATABLE)
    assert out['error'][0] == 'QEMUError', out
    assert '--only-migratable' in out['error'][1], out
    assert 'shared RAM (shm)' in out['error'][1], out
    assert out['fds'] == 1, out


# --- Without pytest (the meson suite) --------------------------------------

def main():
    global PKGDIR, GENDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--gendir', default=GENDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    parser.add_argument('--group', choices=('all', 'standalone', 'linked'),
                        default='all',
                        help='standalone: every scenario but the linked '
                             'one (no protobuf needed); linked: only it')
    args = parser.parse_args()
    PKGDIR, GENDIR, MODULE = args.pkgdir, args.gendir, args.module
    reasons = {'machine': _machine_reason()}
    if args.group != 'standalone':
        reasons['linked'] = _link_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn) and
             (args.only is None or args.only in name) and
             (args.group == 'all' or
              getattr(fn, 'linked', False) == (args.group == 'linked'))]
    failed = skipped = passed = 0
    for name, fn in tests:
        reason = next((reasons[k] for k in reasons
                       if getattr(fn, k, False) and reasons[k]), None)
        if reason:
            skipped += 1
            print(f'SKIP {name}: {reason}')
            continue
        t0 = time.monotonic()
        try:
            fn()
            passed += 1
            print(f'PASS {name} ({time.monotonic() - t0:.1f} s)')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
        sys.stdout.flush()
    if failed:
        return 1
    # 77 (meson SKIP) only when nothing ran: a skipped scenario must not
    # hide the ones that passed; the skips are printed above
    return 77 if skipped and not passed else 0


if __name__ == '__main__':
    sys.exit(main())
