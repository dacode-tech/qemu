#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# D71 (E8 W3 M2): sync semantics of state shared over the link.
#
# - The default, event-mirrored state (test_doorbell_*): two spawned
#   pyqemu-board children with an IPCC-like doorbell (sync_build.Ipcc),
#   each keeping its own flags and mirroring every change as a level
#   event; A's guest raises two channels in turn, B's ISR clears them,
#   A sees each cleared through the mirror.  No guest access waits for
#   the link.  This exercises the pre-existing (U217/U300/U301) event-mirrored
#   link ports as D71's acceptance guard for the default; U358 adds no
#   code on that path.
# - The synchronous blocking proxy for a device explicitly marked so
#   (test_hsem_*; LinkPort(sync=True), the HSEM-like case):
#   - the declarations without QEMU;
#   - one local machine (fresh child): the sync slot itself through the
#     extension: refusal on a thread holding the GIL, failure without a
#     server, block/wake with a hand-run server thread and concurrent
#     accessors, cancellation by close (the waiter wakes with an error;
#     a completion after the close, late or racing with the woken
#     waiter, is stale), one server per epoch (a second open refused, a
#     reopen ends the old server), a retired device.  Not covered: a
#     retirement while an access waits (after machine-ready Python
#     cannot destroy a device; the retirement wakes waiters through
#     the same code as the close);
#   - two spawned children: B owns the HSEM model (served "regs" port),
#     A's "sem" region is the proxy.  The guests take and hand over
#     semaphore 0 through the owner (one owner, a synchronous path: A's
#     one-step lock read returns the lock result, A's signal write is
#     applied before A's next instruction); the proxy never reaches
#     Python on A; a monitor read through the proxy; the deadline
#     (a stalled owner: a bus error, then the proxy recovers); the
#     owner killed under A (a bus error, A keeps running and quits);
#   - the same handover under icount lockstep with the coordinator as
#     time master: no deadlock between a vCPU waiting with the BQL
#     released and the barrier.
#
# Run it as tests/pyqemu/test_link_port.py (same prerequisites, skips
# and sanitizer preload), e.g.
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_link_sync.py \
#       --pkgdir <build>/pyqemu --gendir <build> [-k hsem]

import argparse
import json
import os
import re
import subprocess
import sys
import threading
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
import sync_build as sb  # noqa: E402  (pure Python)
from pyqemu import peripheral as pp  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
TIMEOUT = 120

link = None     # pyqemu.link, once the runtime is known


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _machine_reason():
    global link  # pylint: disable=global-statement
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
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


def machine(fn):
    fn.machine = True
    if pytest is not None:
        reason = _machine_reason()
        fn = pytest.mark.skipif(reason is not None, reason=str(reason))(fn)
    return fn


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc as e:
        return e
    return None


# --- The declarations, without QEMU ----------------------------------------

def test_hsem_sync_port_descriptors():
    p = pp.LinkPort('sem', 'mmio', 'out', region='sem', sync=True,
                    deadline_ms=500)
    assert p.sends and not p.serves and p.sync
    assert not pp.LinkPort('bus', 'mmio', 'out').sync
    assert pp.LinkPort('sem', 'mmio', 'out', region=0, sync=True,
                       deadline_ms=pp.MAX_SYNC_DEADLINE_MS).deadline_ms
    for args, kwargs, exc in (
            (('a', 'mmio', 'out'), {'sync': True}, ValueError),
            (('a', 'mmio', 'in'), {'region': 0, 'sync': True}, ValueError),
            (('a', 'mmio', 'inout'), {'region': 0, 'sync': True},
             ValueError),
            (('a', 'irq', 'out', 1), {'sync': True}, ValueError),
            (('a', 'mmio', 'out'), {'region': 0, 'sync': 1}, TypeError),
            (('a', 'mmio', 'out'), {'deadline_ms': 5}, ValueError),
            (('a', 'mmio', 'out'), {'region': 0, 'sync': True,
                                    'deadline_ms': 0}, ValueError),
            (('a', 'mmio', 'out'), {'region': 0, 'sync': True,
                                    'deadline_ms': 1.5}, TypeError),
            (('a', 'mmio', 'out'), {'region': 0, 'sync': True,
                                    'deadline_ms':
                                    pp.MAX_SYNC_DEADLINE_MS + 1}, ValueError),
            (('a', 'mmio', 'out'), {'region': 1.0, 'sync': True},
             TypeError)):
        assert raises(exc, pp.LinkPort, *args, **kwargs), (args, kwargs)

    class Two(pp.Peripheral):
        REGIONS = (pp.MMIORegion('a', 0x10), pp.MMIORegion('b', 0x10))

        def reset(self, kind):
            pass

    def ports(*decl):
        obj = Two()
        obj.LINK_PORTS = decl
        return pp._link_ports(obj, pp._regions(obj))  # pylint: disable=W0212

    got = ports(pp.LinkPort('x', 'mmio', 'out', region='b', sync=True),
                pp.LinkPort('y', 'mmio', 'in', region='a'))
    assert pp._sync_regions(got) == {1: got[0][0]}  # pylint: disable=W0212
    # one owner per region: proxied or served, never both, once
    assert raises(ValueError, ports,
                  pp.LinkPort('x', 'mmio', 'out', region='a', sync=True),
                  pp.LinkPort('y', 'mmio', 'in', region='a'))
    assert raises(ValueError, ports,
                  pp.LinkPort('y', 'mmio', 'in', region='a'),
                  pp.LinkPort('x', 'mmio', 'out', region='a', sync=True))
    assert raises(ValueError, ports,
                  pp.LinkPort('x', 'mmio', 'out', region=0, sync=True),
                  pp.LinkPort('z', 'mmio', 'out', region='a', sync=True))
    assert raises(ValueError, ports,
                  pp.LinkPort('x', 'mmio', 'out', region=2, sync=True))


# --- Two spawned children ---------------------------------------------------

def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def spawn(coord, peer_id, build, **opts):
    opts.setdefault('launch_timeout', TIMEOUT)
    opts.setdefault('shutdown_timeout', TIMEOUT)
    return board().Machine.spawn(_target(), f'sync_build:{build}',
                                 link=coord, peer_id=peer_id,
                                 pythonpath=[PKGDIR, TESTS], **opts)


def xp_raw(p, addr):
    return p.qmp('human-monitor-command',
                 **{'command-line': f'xp /1wx {addr:#x}'})


def xp(p, addr):
    """One 32-bit word at the guest physical addr, over QMP."""
    out = xp_raw(p, addr)
    m = re.search(r':\s*(0x[0-9a-f]+)', out)
    assert m, out
    return int(m.group(1), 16)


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


def link_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith('link-') and t.is_alive()]


def kill_all(coord, *procs):
    for p in procs:
        if p is not None:
            p.kill()
    coord.close()


@machine
def test_doorbell_event_mirrored():
    # D71's default: IPCC-like flags mirrored by level events; A's
    # guest polls only its own state, which the mirror updates
    coord = link.Coordinator()
    coord.connect('a', 'ipcc.tx', 'b', 'ipcc.rx')
    coord.connect('b', 'ipcc.clr', 'a', 'ipcc.ack')
    a = b = None
    try:
        b = spawn(coord, 'b', 'ipcc_b')
        coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'ipcc_a')
        coord.wait_peer('a', 10)
        wait_for(lambda: xp(a, sb.RESULT) == sb.MAGIC, what="A's guest")
        wait_for(lambda: xp(b, sb.RESULT) >= 2, what="B's ISR")
        base = sb.BASE
        # both channels were cleared on both sides, B interrupted twice
        assert xp(a, base + 0x08) == 0 and xp(b, base + 0x0c) == 0
        assert xp(b, base + 0x10) == 2
        assert xp(b, sb.RESULT) == 2
        # the handshake's events: B got tx up/down twice, A clr up/down
        wait_for(lambda: xp(a, base + 0x14) == 4, what="A's events")
        assert xp(b, base + 0x14) == 4
        assert xp(a, base + 0x18) == 1 and xp(b, base + 0x18) == 1
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        assert 'link port service' not in a.output + b.output
        assert 'raised' not in a.output + b.output
    finally:
        kill_all(coord, a, b)
    assert not link_threads(), link_threads()


def check_handover(a, b):
    """The HSEM handover's results: A's one-step lock took semaphore 0
    for core 2 (the link's), B's attempt then saw it held by core 2, A
    saw B take it after A freed it; the owner holds the final state."""
    lock = sb.LOCK
    assert xp(a, sb.RESULT + 4) == lock | sb.CORE_LINK
    assert xp(b, sb.RESULT + 4) == lock | sb.CORE_LINK
    assert xp(a, sb.RESULT + 8) == lock | sb.CORE_LOCAL
    assert xp(b, sb.RESULT + 8) == lock | sb.CORE_LOCAL
    # B's model: 0 held by B, 1 by A (its signal), 2 by B (its signal)
    assert xp(b, sb.BASE + 0xc0) == 4                   # LOCKS
    assert xp(b, sb.BASE + 0xc4) >= 1                   # B's failed try
    assert xp(b, sb.BASE + 0xc8) >= 5                   # A's accesses
    # A's proxy never reached Python
    assert xp(a, sb.CTL_BASE) == 0


@machine
def test_hsem_sync_proxy():
    coord = link.Coordinator()
    coord.connect('a', 'hsem.sem', 'b', 'hsem.regs')
    a = b = None
    try:
        b = spawn(coord, 'b', 'hsem_b', build_args={'slow_s': 3.0})
        coord.wait_peer('b', 10)
        a = spawn(coord, 'a', 'hsem_a', build_args={'deadline_ms': 1500})
        coord.wait_peer('a', 10)
        wait_for(lambda: xp(a, sb.RESULT) == sb.MAGIC, what="A's guest")
        wait_for(lambda: xp(b, sb.RESULT) == sb.MAGIC, what="B's guest")
        check_handover(a, b)
        # a monitor read through the proxy (A's main loop, no GIL): the
        # owner's state, synchronously
        assert xp(a, sb.BASE) == sb.LOCK | sb.CORE_LOCAL
        linked = xp(b, sb.BASE + 0xc8)
        assert xp(a, sb.BASE + 0x4) == sb.LOCK | sb.CORE_LINK
        assert xp(b, sb.BASE + 0xc8) == linked + 1
        # the deadline: the owner stalls 3 s in SLOW, A's 1.5 s deadline
        # expires: a bus error, without waiting for the owner
        t0 = time.monotonic()
        out = xp_raw(a, sb.BASE + 0xd0)
        assert 'Cannot access memory' in out, out
        assert time.monotonic() - t0 < 2.9
        # the proxy recovers (the late answer is dropped by the link)
        time.sleep(1.6)
        assert xp(a, sb.BASE + 0x8) == sb.LOCK | sb.CORE_LOCAL
        assert a.qmp('query-status')['status'] == 'running'
        # the owner goes away: A's proxy accesses fail, A keeps running
        b.kill()
        wait_for(lambda: 'Cannot access memory' in
                 xp_raw(a, sb.BASE), 30, 'a failed proxy access')
        assert a.qmp('query-status')['status'] == 'running'
        assert xp(a, sb.CTL_BASE) == 0
        a.close()
        check_exit(a)
        assert 'link sync proxy' not in a.output
    finally:
        kill_all(coord, a, b)
    assert not link_threads(), link_threads()


@machine
def test_hsem_sync_lockstep():
    # the handover under icount lockstep: A's vCPU waits with the BQL
    # released inside a quantum while the coordinator holds the barrier;
    # the owner serves on its reader thread, parked or running
    # pylint: disable=import-outside-toplevel
    from pyqemu.sync import SyncPolicy
    fails = []
    coord = link.Coordinator(
        sync=SyncPolicy(quantum_ns=100_000, claim_timeout_ms=20_000),
        time_limit_ns=0, on_fail=fails.append)
    coord.connect('a', 'hsem.sem', 'b', 'hsem.regs')
    coord.declare('a', cpu_hz=100_000_000)
    coord.declare('b', cpu_hz=100_000_000)
    a = b = None
    try:
        b = spawn(coord, 'b', 'hsem_b')
        a = spawn(coord, 'a', 'hsem_a')
        target = 0
        end = time.monotonic() + TIMEOUT
        while not (xp(a, sb.RESULT) == sb.MAGIC and
                   xp(b, sb.RESULT) == sb.MAGIC):
            assert time.monotonic() < end, 'lockstep handover timed out'
            target += 1_000_000
            coord.run_until(target, TIMEOUT)
        st = coord.time_status()
        assert st['barriers'] >= 1
        check_handover(a, b)
        # the end of the run: the link goes DOWN, which stops both
        coord.close()
        a.close()
        b.close()
        check_exit(a)
        check_exit(b)
        assert not fails, fails
        assert 'link sync proxy' not in a.output
    finally:
        kill_all(coord, a, b)
    assert not link_threads(), link_threads()


# --- The sync slot on one local machine ------------------------------------

def run_child(body, timeout=180):
    """One local machine in a fresh child; its last stdout line is JSON."""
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
def test_hsem_slot_local():
    out = run_child(r'''
import json, sys, threading, time
import sync_build as sb
from pyqemu.board import *
target = sys.argv[1]
out = {}
devs = {}


def build(m):
    m.add_cpu(sb.CPU_TYPE)
    m.add_ram('sram', 0, 0x1_0000)
    devs['p'] = m.add_peripheral(sb.HsemProxy(), name='hsem', base=sb.BASE)
    gone = m.add_peripheral(sb.HsemProxy(), name='gone',
                            base=sb.BASE + 0x2000)
    devs['gone'] = m._ext.object_ref(gone.handle)
    gone.destroy()


m = Machine.local(target, build)
ext = m._ext
dev = devs['p']
h = dev.handle
stats = lambda: ext._peripheral_sync_stats(h)


def unlocked(fn):
    # run fn on this thread with the BQL released (the GIL is held, as
    # by any Python thread; accessors run on their own threads)
    return ext._without_bql(fn)


def access(addr, is_write=False, value=0):
    # an access from a thread without the BQL and the GIL: the
    # hand-off releases the GIL, takes the BQL, dispatches
    st, res, data = ext._peripheral_link_dispatch(h, 0, addr, 4, is_write,
                                                  value)
    return [st, res, data]


def in_thread(fn, *args):
    box = []
    t = threading.Thread(target=lambda: box.append(fn(*args)))
    t.start()
    return t, box


# 1. the machine's thread holds the GIL: refused at once, nothing posted
out['gil'] = list(ext._peripheral_dispatch(h, 0, 0, 4, False))
# 2. no server: fails at once
def no_server():
    t, box = in_thread(access, 0x10)
    t.join(10)
    return box[0]
out['no_server'] = unlocked(no_server)
out['stats1'] = stats()

# 3. a server thread (a fake owner: a dict) and four accessors
mem = {}
served = []
def server(mode, epoch, log=None):
    log = served if log is None else log
    while True:
        req = ext._peripheral_sync_take(h, epoch)
        if req is None:
            log.append('closed')
            return
        seq, region, addr, size, is_write, data = req
        log.append(seq)
        if mode == 'hold':
            hold.set()
            release.wait(10)
            log.append(ext._peripheral_sync_complete(h, seq, 0, 7))
            continue
        if is_write:
            mem[addr] = data
            ext._peripheral_sync_complete(h, seq, 0)
        elif addr == 0xfc:
            ext._peripheral_sync_complete(h, seq, 1)    # a bus error
        else:
            ext._peripheral_sync_complete(h, seq, 0, mem.get(addr, 0))

def start(mode, epoch, log=None):
    t = threading.Thread(target=server, args=(mode, epoch, log))
    t.start()
    return t

epoch = ext._peripheral_sync_open(h)
out['epochs'] = [epoch]
try:
    ext._peripheral_sync_open(h)
    out['double_open'] = 'opened'
except Exception as e:
    out['double_open'] = type(e).__name__
srv = start('serve', epoch)
def served_ok():
    r = [access(0x20, True, 0x12345678), access(0x20)]
    r.append(access(0xfc))
    def worker(k):
        for i in range(25):
            access(0x40 + 4 * k, True, i)
        return access(0x40 + 4 * k)
    ts = [in_thread(worker, k) for k in range(4)]
    for t, _ in ts:
        t.join(30)
    r.append([box[0] for _, box in ts])
    return r
out['served'] = unlocked(served_ok)
out['stats2'] = stats()

# 4. cancellation: the server holds a request, a close wakes the
# accessor (MEMTX_ERROR) and the server; the completion is stale.
# late: completed after the accessor freed the slot; race: completed
# right after the close, before or while the woken accessor runs (the
# outcome must not depend on which comes first)
ext._peripheral_sync_close(h)
srv.join(10)
def cancel(race):
    t, box = in_thread(access, 0x20)
    hold.wait(10)
    time.sleep(0.2)
    waiting = stats()['waiters']
    ext._peripheral_sync_close(h)       # no BQL needed
    if race:
        release.set()
    t.join(10)
    release.set()
    srv.join(10)
    return [box[0], waiting, t.is_alive(), srv.is_alive()]
for case in ('late', 'race'):
    hold, release = threading.Event(), threading.Event()
    served.clear()
    out['epochs'].append(ext._peripheral_sync_open(h))
    srv = start('hold', out['epochs'][-1])
    out['cancel_' + case] = unlocked(lambda: cancel(case == 'race'))
    out['served_' + case] = list(served)
out['stats3'] = stats()

# 5. a reopen before the old server saw the close: the old server's
# take ends (its epoch is over), the new one serves
old_log = []
out['epochs'].append(ext._peripheral_sync_open(h))
old = start('serve', out['epochs'][-1], old_log)
time.sleep(0.2)                         # old blocks in its take
ext._peripheral_sync_close(h)
out['epochs'].append(ext._peripheral_sync_open(h))
new_log = []
new = start('serve', out['epochs'][-1], new_log)
def reopened():
    old.join(10)
    r = access(0x20)
    return [r, old.is_alive()]
out['reopen'] = unlocked(reopened)
ext._peripheral_sync_close(h)
unlocked(lambda: new.join(10))
out['reopen_logs'] = [old_log, new_log[1:], new.is_alive()]
out['stats4'] = stats()

# 6. a retired device: the slot cannot be opened, nothing waits
gone = devs.pop('gone')
try:
    ext._peripheral_sync_open(gone)
    out['retired'] = 'opened'
except Exception as e:
    out['retired'] = type(e).__name__
out['retired_stats'] = ext._peripheral_sync_stats(gone)
ext.object_unref(gone)
out['ctl'] = ext._peripheral_dispatch(h, 1, 0, 4, False)[1]
m.close()
print(json.dumps(out))
''')
    MEMTX_ERROR, MEMTX_ACCESS_ERROR = 1, 4
    assert out['gil'] == [MEMTX_ACCESS_ERROR, 0]
    assert out['no_server'] == ['ok', MEMTX_ERROR, 0]
    s1 = out['stats1']
    assert (s1['refused'], s1['failed'], s1['posted']) == (1, 1, 0)
    assert s1['serving'] is False
    write, read, bus_error, workers = out['served']
    assert write == ['ok', 0, 0x12345678]
    assert read == ['ok', 0, 0x12345678]
    assert bus_error == ['ok', MEMTX_ERROR, 0]
    assert workers == [['ok', 0, 24]] * 4
    s2 = out['stats2']
    assert s2['posted'] == s2['completed'] == 3 + 4 * 26
    assert (s2['waiters'], s2['failed'], s2['serving']) == (0, 1, True)
    assert out['double_open'] == 'QEMUError'  # one server at a time
    for case in ('late', 'race'):
        result, waiting, alive, srv_alive = out['cancel_' + case]
        assert result == ['ok', MEMTX_ERROR, 0], case
        assert waiting == 1 and not alive and not srv_alive, case
        # the server took request n, its completion after the close was
        # refused (stale), then its next take saw the close
        assert out['served_' + case][1:] == [False, 'closed'], case
    s3 = out['stats3']
    assert s3['stale'] == 2 and s3['waiters'] == 0
    assert s3['serving'] is False
    # every open is a new epoch
    epochs = out['epochs']
    assert epochs == sorted(set(epochs)) and len(epochs) == 5
    reopen, old_alive = out['reopen']
    assert reopen == ['ok', 0, 0x12345678] and not old_alive
    old_log, new_log, new_alive = out['reopen_logs']
    assert old_log == ['closed']            # never took a request
    assert new_log == ['closed'] and not new_alive
    s4 = out['stats4']
    assert s4['waiters'] == 0 and s4['epoch'] == epochs[-1]
    assert out['retired'] == 'QEMUError'
    assert out['retired_stats']['serving'] is False
    assert out['ctl'] == 0                  # the proxy never reached Python


# --- Without pytest (the meson suite) --------------------------------------

def main():
    global PKGDIR, GENDIR, MODULE  # pylint: disable=global-statement
    parser = argparse.ArgumentParser()
    parser.add_argument('--pkgdir', default=PKGDIR)
    parser.add_argument('--gendir', default=GENDIR)
    parser.add_argument('--module', default=MODULE)
    parser.add_argument('-k', dest='only', default=None)
    args = parser.parse_args()
    PKGDIR, GENDIR, MODULE = args.pkgdir, args.gendir, args.module
    reason = _machine_reason()
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn) and
             (args.only is None or args.only in name)]
    if not tests:
        print(f'no test matches -k {args.only!r}')
        return 2
    failed = skipped = 0
    for name, fn in tests:
        if getattr(fn, 'machine', False) and reason:
            skipped += 1
            print(f'SKIP {name}: {reason}')
            continue
        t0 = time.monotonic()
        try:
            fn()
            print(f'PASS {name} ({time.monotonic() - t0:.1f} s)')
        except Exception:  # pylint: disable=broad-except
            failed += 1
            print(f'FAIL {name}')
            traceback.print_exc()
        sys.stdout.flush()
    if failed:
        return 1
    return 77 if skipped else 0


if __name__ == '__main__':
    sys.exit(main())
