#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Clock-synchronized (lockstep) mode with quantization (U47, D5):
# pyqemu.sync.SyncPolicy, the lockstep launch of Machine.spawn, the
# peer time adapter of pyqemu.link.PeerLink and the time master of
# pyqemu.link.Coordinator, over the U216 virtual-clock hook
# (.agents/knowledge/patterns/virtual-clock-hook.md section 8, T1-T8;
# synchronization-design.md sections 3-7).
#
# - policy and validation without QEMU: the quantum (ns or cycles) and
#   its range, the reference frequency, the icount rule (T7), the
#   checks of Machine.spawn before any launch (T7);
# - the time master and the adapter with stub hooks, without QEMU: the
#   claim gate and its timeout, grants and the ledger invariant, a
#   late event, link DOWN, REFUSE of a declared peer without
#   time.lockstep, a GRANT before CLAIM;
# - spawned pyqemu-board peers under -icount shift=N,sleep=off: T1 (k
#   quanta of a counting loop: every WAITING within 2^shift ns of the
#   ledger and the instruction count matches), T2 (two peers, two
#   identical runs give identical WAITING sequences and instruction
#   counts), T3 (QMP answered while WAITING, nothing moves, the child
#   idles), T4 (an idle guest parks exactly at each horizon), T5 (QMP
#   stop/cont and system_reset while WAITING run no instruction and send
#   no WAITING), T8 (link DOWN while WAITING stops the other peer;
#   shutdown while WAITING is clean), the claim gate's deadline from
#   run_until() (D34: spawns before it cost nothing, a declared peer
#   that never comes fails it after the timeout), performance mode (a
#   linked peer is not claimed and survives its link DOWN) and the
#   stored verify: a two-instance run at stated quanta that reports
#   skew and overhead (the LOCKSTEP-NUMBERS line on stderr);
# - spawned peers whose Python peripherals declare LINK_PORTS, served
#   by the G3 port service (U217, D44; U250): T2 (a GPIO line across the
#   link within one quantum, both directions, the receiver's stamp
#   echoed back; every event sent before the WAITING of its quantum)
#   and T3 (a link MMIO read while WAITING answered at the WAITING
#   instant; the device timer it arms at that instant fires only on the
#   next GRANT, before any instruction);
# - hand-built peers (lockstep_build.child_main) for the scenarios that
#   need a scripted coordinator or the test-only hook calls: T6 (grants
#   accumulate, a grant during PARKING resumes without a WAITING), T7 (a
#   second attach, an attach under shift=auto,sleep=off) and T8 (a full
#   grant queue fails the run; a link DOWN before the stop is armed
#   fails the launch; post_grant after detach, the time thread joined
#   before the release).
#
# Run it with the build tree's pyvenv (protobuf installed, e.g. "meson
# compile pyvenv_pyqemu_group", and the schema generated: "meson compile
# pyqemu-link-schema"); on an ASan/UBSan build preload the runtime as
# tests/pyqemu/meson.build does (the children inherit it):
#
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#   PYQEMU_PKGDIR=<build>/pyqemu PYQEMU_LINK_GENDIR=<build> \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_lockstep.py
#
# or without pytest, as the meson "pyqemu" suite does:
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_lockstep.py \
#       --pkgdir <build>/pyqemu --gendir <build> [--module qemu._qemu_arm]
#
# Without the protobuf runtime or a generated schema everything but the
# policy checks skips (exit 77 without pytest); without PYQEMU_PKGDIR or
# with a non-Arm module the machine scenarios skip.

import argparse
import json
import os
import re
import select
import signal
import socket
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
import lockstep_build as lb  # noqa: E402
from pyqemu import sync as psync  # noqa: E402  (pure Python)
from pyqemu.rtc import RTCPolicy  # noqa: E402
from pyqemu.sync import SyncPolicy, check_icount  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
SHIFT = 3
UNIT = 1 << SHIFT
HZ_SHIFT3 = 125_000_000     # icount_shift_for(): 8 ns, shift 3
RUN_TIMEOUT = 120

link = None     # pyqemu.link, once the runtime is known
NUMBERS = {}


def _target():
    return MODULE.split('_qemu_', 1)[-1]


def _link_reason():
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
    return None


def _machine_reason():
    reason = _link_reason()
    if reason:
        return reason
    if not PKGDIR:
        return 'PYQEMU_PKGDIR (the <build>/pyqemu directory) is not set'
    if _target() not in ('arm', 'aarch64'):
        return 'the scenarios use an Arm CPU'
    return None


def _mark(fn, kind):
    fn.kind = kind
    if pytest is not None:
        reason = _link_reason() if kind == 'link' else _machine_reason()
        fn = pytest.mark.skipif(reason is not None,
                                reason=str(reason))(fn)
    return fn


def needs_link(fn):
    return _mark(fn, 'link')


def machine(fn):
    return _mark(fn, 'machine')


def wait_for(pred, timeout=30.0, what='condition'):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError(f'timeout waiting for {what}')
        time.sleep(0.005)


def raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f'{fn.__name__} did not raise {exc_type.__name__}')


def link_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith('link-') and t.is_alive()]


# --- The policy (pure Python) -----------------------------------------------

def test_policy():
    p = SyncPolicy()
    assert p.mode == 'clock_synchronized' and p.lockstep
    assert p.claim_timeout_ms == 5000 and p.skew_policy == 'report'
    assert isinstance(p.rtc, RTCPolicy) and p.rtc.mode == 'emulated'
    r = p.resolve()
    assert r == {'mode': 'clock_synchronized', 'quantum_ns': 1_000_000,
                 'quantum_cycles': 1_000_000, 'reference_hz': 10 ** 9,
                 'reference_source': 'default'}
    # Q2: explicit wins, else the slowest declared core, else 1 GHz
    r = SyncPolicy(quantum_cycles=100_000).resolve(
        [800_000_000, None, 100_000_000])
    assert (r['quantum_ns'], r['reference_hz'], r['reference_source']) == \
        (1_000_000, 100_000_000, 'peers')
    r = SyncPolicy(quantum_cycles=100_000, reference_hz=800_000_000).resolve(
        [100_000_000])
    assert (r['quantum_ns'], r['reference_source']) == (125_000, 'configured')
    # ceiling conversion, applied quantum reported
    r = SyncPolicy(quantum_cycles=1001, reference_hz=1_000_000_000 // 3
                   ).resolve()
    assert r['quantum_ns'] == 3004 and r['quantum_cycles'] != 1001
    # a ns quantum reports its length in reference cycles
    r = SyncPolicy(quantum_ns=1000).resolve([100_000_000])
    assert r['quantum_cycles'] == 100
    # Q1 range, inclusive, before launch
    for ok in (1000, 1_000_000_000):
        assert SyncPolicy(quantum_ns=ok).quantum_ns == ok
    for bad in (999, 1_000_000_001):
        raises(ValueError, SyncPolicy, quantum_ns=bad)
    for bad in (0, -1):
        raises(ValueError, SyncPolicy, quantum_ns=bad)
        raises(ValueError, SyncPolicy, quantum_cycles=bad)
        raises(ValueError, SyncPolicy, reference_hz=bad)
        raises(ValueError, SyncPolicy, claim_timeout_ms=bad)
        raises(ValueError, SyncPolicy, max_skew_ns=bad)
    raises(ValueError, SyncPolicy, quantum_ns=1000, quantum_cycles=10)
    raises(ValueError, SyncPolicy, quantum_cycles=1, reference_hz=10 ** 9)
    raises(ValueError, SyncPolicy, quantum_cycles=10 ** 9, reference_hz=1)
    # a cycle quantum checked at resolve once the peers are known
    p = SyncPolicy(quantum_cycles=10)
    raises(ValueError, p.resolve, [100_000_000])
    assert p.resolve([1_000_000])['quantum_ns'] == 10_000
    for bad in (True, 1.5, '1000'):
        raises(TypeError, SyncPolicy, quantum_ns=bad)
    raises(ValueError, SyncPolicy, 'lockstep')
    raises(ValueError, SyncPolicy, skew_policy='fail')
    raises(TypeError, SyncPolicy, rtc='emulated')
    raises(TypeError, SyncPolicy, 5)
    raises(AttributeError, setattr, p, 'mode', 'performance')
    # equality, embedding the RTC policy
    rtc = RTCPolicy(epoch='2000-01-01')
    a = SyncPolicy(quantum_ns=5000, rtc=rtc)
    assert a == SyncPolicy(quantum_ns=5000, rtc=rtc) and hash(a) == hash(
        SyncPolicy(quantum_ns=5000, rtc=rtc))
    assert a != SyncPolicy(quantum_ns=5000)
    assert a.report()['rtc']['argument'] == 'base=2000-01-01T00:00:00,clock=vm'
    assert SyncPolicy('performance').lockstep is False
    assert [psync.icount_shift_for(h) for h in (
        None, 10 ** 9, 800_000_000, 125_000_000, 100_000_000, 1000)] == \
        [0, 0, 0, 3, 3, 10]
    # D75: cores multiply the declared per-core clock (total peer rate)
    assert psync.icount_shift_for(HZ_SHIFT3, 4) == \
        psync.icount_shift_for(4 * HZ_SHIFT3) == 1
    assert psync.icount_shift_for(HZ_SHIFT3, 2) == 2
    assert psync.icount_shift_for(None, 4) == 0
    raises(TypeError, psync.icount_shift_for, HZ_SHIFT3, True)
    raises(TypeError, psync.icount_shift_for, HZ_SHIFT3, 1.5)
    raises(ValueError, psync.icount_shift_for, HZ_SHIFT3, 0)
    exc = raises(ValueError, psync.icount_shift_for, 10 ** 9, 10 ** 20)
    assert 'too high' in str(exc), exc


def test_check_icount():
    # T7, the launcher's rule (virtual-clock-hook.md section 4)
    assert check_icount('shift=3,sleep=off') == 3
    assert check_icount('sleep=off,shift=10') == 10
    assert check_icount('0,sleep=off') == 0
    assert check_icount('shift=7,sleep=off,align=off') == 7
    for bad, want in ((None, 'no icount'), ('', 'no icount'),
                      ('shift=auto', 'shift=auto'),
                      ('shift=auto,sleep=off', 'shift=auto'),
                      ('shift=3', 'sleep=off'),
                      ('shift=3,sleep=on', 'sleep=off'),
                      ('shift=3,sleep=off,align=on', 'align=on'),
                      ('shift=3,sleep=off,rr=record,rrfile=x',
                       'record/replay'),
                      ('shift=3,sleep=off,rr=replay', 'record/replay'),
                      ('sleep=off', 'fixed shift'),
                      ('shift=11,sleep=off', '0..10'),
                      ('shift=3,sleep=off,shift=4', 'repeated'),
                      ('shift=3,sleep=off,q=1', 'unknown')):
        exc = raises(ValueError, check_icount, bad)
        assert 'lockstep' in str(exc) and want in str(exc), (bad, exc)
    raises(TypeError, check_icount, 3)


# --- Stub hooks: the time master and the adapter without QEMU ---------------

class FakeVClock:
    """
    The _VClock surface over a model that parks at once: a grant moves
    the horizon and the "guest" stands there ``skew`` ns later at the
    next wake (or never, with ``stuck``).
    """

    def __init__(self, claim_vtime=5000, skew=0):
        self.lock = threading.Lock()
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        self.claim = claim_vtime
        self.horizon = claim_vtime
        self.skew = skew
        self.stuck = False
        self.grants = self.ledger = self.waits = self.parks = 0
        self.wait_vtime = -1
        self.wait_grants = 0
        self.state = 'running'
        self.vtime = claim_vtime
        self.detached = False
        self.limit = None           # queue-full model: refuse past it
        self.posted = []

    def _wake(self):
        os.write(self.w, b'x')

    def park(self):
        with self.lock:
            if self.stuck or self.detached:
                return
            self.vtime = self.horizon + (self.skew if self.grants else 0)
            if (self.vtime, self.grants) != (self.wait_vtime,
                                             self.wait_grants):
                self.waits += 1
            self.wait_vtime, self.wait_grants = self.vtime, self.grants
            self.parks += 1
            self.state = 'waiting'
        self._wake()

    def post_grant(self, advance_ns):
        with self.lock:
            if self.detached:
                return False
            if self.limit is not None and len(self.posted) >= self.limit:
                self.state = 'failed'
                return False
            self.posted.append(advance_ns)
            self.grants += 1
            self.ledger += advance_ns
            self.horizon += advance_ns
            self.state = 'running'
        self.park()
        return True

    def snapshot(self):
        with self.lock:
            return {'state': self.state, 'shift': 3,
                    'claim_vtime_ns': self.claim, 'horizon_ns': self.horizon,
                    'ledger_ns': self.ledger, 'grants': self.grants,
                    'wait_vtime_ns': self.wait_vtime,
                    'wait_grants': self.wait_grants, 'waits': self.waits,
                    'parks': self.parks,
                    'fail_reason': 'full' if self.state == 'failed' else ''}

    def now(self):
        with self.lock:
            return self.vtime

    def wake_fd(self):
        return self.r

    def wake_clear(self):
        try:
            return bool(os.read(self.r, 4096))
        except BlockingIOError:
            return False

    def detach(self):
        with self.lock:
            self.detached = True
            self.state = 'detached'
        self._wake()


class Stub:
    """A coordinator with stub peers over socketpair transports."""

    def __init__(self, policy=None, **kwargs):
        self.fails = []
        self.policy = policy or SyncPolicy(quantum_ns=10_000,
                                           claim_timeout_ms=5000)
        self.coord = link.Coordinator(sync=self.policy,
                                      on_fail=self.fails.append, **kwargs)
        self.peers = []

    def peer(self, peer_id, vclock=None, start=True, **kwargs):
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        peer = link.PeerLink(p_end, peer_id, vclock=vclock, **kwargs)
        self.peers.append(peer)
        if start:
            peer.start(5)
        return peer

    def close(self):
        self.coord.close()
        for peer in self.peers:
            peer.close()
        wait_for(lambda: not link_threads(), 10, 'link threads to end')


@needs_link
def test_stub_lockstep():
    # claim gate, grants, the ledger invariant, status and run_until with
    # a partial last grant; WELCOME carries the applied quantum
    stub = Stub(time_limit_ns=0)
    try:
        stub.coord.declare('a', cpu_hz=HZ_SHIFT3)
        stub.coord.declare('b')
        va, vb = FakeVClock(5000), FakeVClock(777)
        a = stub.peer('a', va)
        assert a.quantum_ns == 10_000 and 'time.lockstep' in a.caps
        assert stub.coord.time_status()['state'] == 'claiming'
        b = stub.peer('b', vb)
        # an undeclared plain peer is admitted and never claimed
        c = stub.peer('c')
        assert 'time.lockstep' not in c.caps and c.time_status() is None
        st = stub.coord.run_until(35_000, timeout=10)
        assert st['state'] == 'held' and st['failure'] is None
        assert st['rounds'] == 4 and st['partial_grants'] == 1
        assert st['virtual_ns'] == st['barrier_virtual_ns'] == 35_000
        assert st['reference_hz'] == HZ_SHIFT3
        assert st['reference_source'] == 'peers'
        pa, pb = st['peers']['a'], st['peers']['b']
        assert (pa['base_vtime_ns'], pb['base_vtime_ns']) == (5000, 777)
        assert pa['virtual_ns'] == 40_000 and pb['virtual_ns'] == 35_777
        assert pa['grants'] == 4 and pa['grant_ledger_ns'] == 35_000
        assert set(st['peers']) == {'a', 'b'}
        assert va.posted == [10_000, 10_000, 10_000, 5_000]
        ta = a.time_status()
        assert ta['claimed'] and ta['waiting'] and \
            ta['grants_received'] == 4 and ta['grant_ledger_ns'] == 35_000
        assert ta['waiting_sent'] == 5      # CLAIM's + one per grant
        assert stub.coord.session('c').stats['time_dropped'] == 0
        assert not stub.fails
        # free running past the target is refused backwards
        raises(ValueError, stub.coord.run_until, 1000)
        # declarations are frozen once a peer was admitted
        raises(link.LinkError, stub.coord.declare, 'z')
    finally:
        stub.close()


@needs_link
def test_declare_cores():
    # D75: declare(cores=N) makes the total peer rate hz*cores the basis
    # of the default shift; cores=1 is unchanged, cores without a clock
    # falls back to the reference frequency, bad cores are refused
    coord = link.Coordinator(sync=SyncPolicy(quantum_ns=10_000))
    try:
        master = coord._time  # pylint: disable=protected-access
        coord.declare('one', cpu_hz=HZ_SHIFT3)
        coord.declare('four', cpu_hz=HZ_SHIFT3, cores=4)
        coord.declare('nohz', cores=4)
        st = coord.time_status()['peers']
        assert st['one']['cores'] == 1
        assert st['one']['total_hz'] == HZ_SHIFT3
        assert st['four']['cores'] == 4
        assert st['four']['total_hz'] == 4 * HZ_SHIFT3
        assert st['nohz']['cores'] == 4 and st['nohz']['total_hz'] is None
        # omitting cores keeps a declared count; an explicit cores= can
        # still change it before the freeze
        coord.declare('four', cpu_hz=HZ_SHIFT3)
        coord.declare('four')
        assert coord.time_status()['peers']['four']['cores'] == 4
        coord.declare('four', cpu_hz=HZ_SHIFT3, cores=2)
        assert coord.time_status()['peers']['four']['total_hz'] == \
            2 * HZ_SHIFT3
        coord.declare('four', cpu_hz=HZ_SHIFT3, cores=4)
        for bad in (0, -1, 1.5, '2', True, False, None):
            raises(ValueError, coord.declare, 'bad', HZ_SHIFT3, bad)
            raises(ValueError, coord.declare, 'bad', cores=bad)
        raises(ValueError, master.default_shift, 'missing')
        # cores=1 unchanged; cores=4 -> 500 MHz total -> shift 1;
        # no clock -> reference_hz (the slowest declared core) -> shift 3
        assert master.default_shift('one') == 3
        assert master.default_shift('four') == 1
        assert master.default_shift('four', cores=1) == 3
        assert master.default_shift('four', cores=2) == 2
        assert master.default_shift('nohz') == 3
        raises(ValueError, master.default_shift, 'four', cores=True)
        raises(ValueError, master.default_shift, 'four', cores=0)
        # declarations are frozen now; an idempotent declare still works,
        # including an omitted cores= on a peer declared with cores=4
        coord.declare('one', cpu_hz=HZ_SHIFT3)
        coord.declare('four')
        coord.declare('four', cpu_hz=HZ_SHIFT3)
        assert coord.time_status()['peers']['four']['cores'] == 4
        raises(link.LinkError, coord.declare, 'new')
        raises(link.LinkError, coord.declare, 'four', HZ_SHIFT3, 2)
        raises(link.LinkError, coord.declare, 'one', HZ_SHIFT3 * 2)
        # launch records the machine's CPU count (spawn's cpus=) with the
        # shift it computed for that count
        shift = master.default_shift('four', cores=2)
        master.launch('four', shift, cores=2)
        peer = coord.time_status()['peers']['four']
        assert peer['cores'] == 2
        assert peer['total_hz'] == 2 * HZ_SHIFT3
        assert peer['icount_shift'] == 2
        raises(ValueError, master.launch, 'one', 3, cores=True)
    finally:
        coord.close()


@needs_link
def test_stub_failures():
    # 1. claim timeout (D34): the deadline starts at run_until(); a
    # declared peer that never attaches fails the run then, after
    # claim_timeout_ms, and time before run_until() costs nothing
    stub = Stub(SyncPolicy(quantum_ns=10_000, claim_timeout_ms=300))
    try:
        stub.coord.declare('a')
        stub.coord.declare('ghost')
        a = stub.peer('a', FakeVClock())
        time.sleep(0.6)                 # twice the timeout: no gate yet
        assert not stub.fails and not a.is_down
        assert stub.coord.time_status()['state'] == 'claiming'
        t0 = time.monotonic()
        exc = raises(link.LockstepError, stub.coord.run_until, 10_000)
        elapsed = time.monotonic() - t0
        assert 0.29 <= elapsed < 3.0, elapsed
        assert 'claim timeout: ghost' in exc.reason
        assert a.wait_down(5)
        assert 'lockstep run failed: claim timeout' in a.down_reason
        wait_for(lambda: stub.fails, 5, 'on_fail')
        assert len(stub.fails) == 1
    finally:
        stub.close()
    # 1b. no declared peer attaches at all: run_until(timeout=None)
    # fails after the timeout instead of waiting for ever
    stub = Stub(SyncPolicy(quantum_ns=10_000, claim_timeout_ms=200))
    try:
        stub.coord.declare('ghost')
        t0 = time.monotonic()
        exc = raises(link.LockstepError, stub.coord.run_until, 10_000)
        assert 0.19 <= time.monotonic() - t0 < 3.0
        assert 'claim timeout: ghost' in exc.reason
    finally:
        stub.close()
    # 1c. nothing declared: refused at once
    stub = Stub()
    try:
        raises(link.LinkError, stub.coord.run_until, 10_000, 1)
    finally:
        stub.close()
    # 2. link DOWN of one participant: BYE to the other, on_fail once
    stub = Stub()
    try:
        stub.coord.declare('a')
        stub.coord.declare('b')
        a = stub.peer('a', FakeVClock())
        b = stub.peer('b', FakeVClock())
        wait_for(lambda: stub.coord.time_status()['state'] == 'running')
        b.close('test kill')
        assert a.wait_down(5)
        wait_for(lambda: stub.fails, 5, 'on_fail')
        assert len(stub.fails) == 1 and 'peer b link DOWN' in stub.fails[0]
        assert stub.coord.time_status()['state'] == 'failed'
    finally:
        stub.close()
    # 3. the ledger invariant: a peer parks 9 ns past its horizon while
    # its shift (unknown here: tolerance 1024 ns) would allow it, then
    # one that parks 2000 ns past it breaks the ledger
    for skew, broken in ((9, False), (2000, True)):
        stub = Stub(time_limit_ns=0)
        try:
            stub.coord.declare('a')
            stub.peer('a', FakeVClock(skew=skew))
            if broken:
                exc = raises(link.LockstepError, stub.coord.run_until,
                             20_000, 10)
                assert 'breaks the ledger' in exc.reason
            else:
                st = stub.coord.run_until(20_000, 10)
                assert st['skew_ns']['max'] == 9
        finally:
            stub.close()
    # 4. a late event: a CLOCK over quantum + tolerance fails the run
    stub = Stub(time_limit_ns=0)
    try:
        stub.coord.declare('a')
        a = stub.peer('a', FakeVClock())
        wait_for(lambda: stub.coord.time_status()['state'] == 'held')
        env = link.wire.make(a.pb, 'MSG_CLOCK')
        env.clock.events_late = 1
        env.clock.max_lateness_ns = 10_000 + 1024 + 1
        a.send(env)
        assert a.wait_down(5)
        wait_for(lambda: stub.fails, 5, 'on_fail')
        assert 'late' in stub.fails[0]
    finally:
        stub.close()
    # 5. a declared peer without time.lockstep is refused and fails the
    # run; a vclock peer against a plain coordinator fails its start
    stub = Stub()
    try:
        stub.coord.declare('a')
        exc = raises(link.Refused, stub.peer, 'a')
        assert exc.code == 'ERR_UNSUPPORTED'
        assert 'did not negotiate time.lockstep' in stub.fails[0]
    finally:
        stub.close()
    plain = link.Coordinator()
    try:
        c_end, p_end = link.socketpair()
        plain.attach(c_end)
        peer = link.PeerLink(p_end, 'a', vclock=FakeVClock())
        exc = raises(link.LinkDown, peer.start, 5)
        assert 'did not negotiate time.lockstep' in str(exc)
        peer.close()
        # a plain coordinator drops time messages and offers no quantum
        c_end, p_end = link.socketpair()
        plain.attach(c_end)
        q = link.PeerLink(p_end, 'q').start(5)
        assert q.quantum_ns == 0 and 'time.lockstep' not in q.caps
        q.send(link.wire.make(q.pb, 'MSG_WAITING'))
        wait_for(lambda: plain.session('q').stats['time_dropped'] == 1)
        q.close()
    finally:
        plain.close()
    # 6. a peer that receives GRANT before CLAIM ends its session, and a
    # refused grant (a full queue) BYEs with the reason
    stub = Stub(time_limit_ns=0)
    try:
        stub.coord.declare('a')
        va = FakeVClock()
        va.limit = 1
        a = stub.peer('a', va)
        wait_for(lambda: stub.coord.time_status()['state'] == 'held')
        exc = raises(link.LockstepError, stub.coord.run_until, 20_000, 10)
        assert 'refused by the hook' in exc.reason, exc.reason
        assert a.time_status()['failure'].startswith('lockstep: grant')
    finally:
        stub.close()
    # 7. a hook that fails on its own: the time thread BYEs
    stub = Stub(time_limit_ns=0)
    try:
        stub.coord.declare('a')
        va = FakeVClock()
        a = stub.peer('a', va)
        wait_for(lambda: stub.coord.time_status()['state'] == 'held')
        with va.lock:
            va.state = 'failed'
        va._wake()  # pylint: disable=protected-access
        assert a.wait_down(5)
        wait_for(lambda: stub.fails, 5, 'the run to fail')
        assert 'virtual-clock hook failed: full' in stub.fails[0]
    finally:
        stub.close()
    # 8. a declared peer whose authenticated session goes DOWN before
    # its admission (HELLO, no PORTS) fails the run
    stub = Stub()
    try:
        stub.coord.declare('a')
        mine, theirs = socket.socketpair()
        stub.coord.attach(link.SocketTransport(mine, private=True))
        hello = link.wire.make(link.load_schema(), 'MSG_HELLO', seq=1)
        hello.hello.major = 1
        hello.hello.peer_id = 'a'
        hello.hello.auth.scheme = 'none'
        hello.hello.caps.add(name='time.lockstep', version=1)
        theirs.sendall(link.wire.encode(hello))
        wait_for(lambda: stub.coord.session('a') is None and
                 any(s.peer_id == 'a' for s in
                     stub.coord._sessions),  # pylint: disable=W0212
                 5, 'the HELLO')
        theirs.close()
        wait_for(lambda: stub.fails, 5, 'the run to fail')
        assert 'peer a link DOWN before its admission' in stub.fails[0]
    finally:
        stub.close()
    # 9. a vclock without the hook's methods is a TypeError up front
    c_end, p_end = link.socketpair()
    try:
        exc = raises(TypeError, link.PeerLink, p_end, 'x', vclock=object())
        assert 'vclock has no' in str(exc)
    finally:
        c_end.close()
        p_end.close()
    a_end, b_end = link.socketpair()
    raw = link.Coordinator(sync=SyncPolicy(quantum_ns=10_000))
    try:
        raw.attach(a_end)
        peer = link.PeerLink(b_end, 'u', vclock=FakeVClock()).start(5)
        # 'u' is undeclared: never claimed; a GRANT forged on its session
        sess = raw.session('u')
        env = link.wire.make(peer.pb, 'MSG_GRANT')
        env.grant.advance_ns = 1000
        sess.send(env)
        assert peer.wait_down(5)
        assert 'GRANT before CLAIM' in peer.down_reason
        assert sess.wait_down(5)
        assert 'GRANT before CLAIM' in sess.down_reason
        peer.close()
    finally:
        raw.close()
    wait_for(lambda: not link_threads(), 10, 'link threads to end')


class _LazyVClock(FakeVClock):
    """
    FakeVClock whose quanta run late: a grant only resumes (state
    running, a wake, as the hook's resume does), and the quantum runs
    -- ``on_grant`` (once: a guest queuing a port event) and the park --
    inside the next snapshot().  So a whole quantum falls between the
    time thread's wake_clear() and its snapshot(): the interleaving in
    which a flush done at the wake would miss the event.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_grant = None
        self.pending = False

    def post_grant(self, advance_ns):
        with self.lock:
            if self.detached:
                return False
            self.posted.append(advance_ns)
            self.grants += 1
            self.ledger += advance_ns
            self.horizon += advance_ns
            self.state = 'running'
            self.pending = True
        self._wake()
        return True

    def snapshot(self):
        with self.lock:
            run, self.pending = self.pending, False
        if run:
            hook, self.on_grant = self.on_grant, None
            if hook is not None:
                hook()
            self.park()
        return super().snapshot()


class _SlowSender:
    """A PeerLink whose set_level takes ``delay`` s to reach the wire."""

    def __init__(self, peer, delay):
        self._peer = peer
        self._delay = delay

    def __getattr__(self, name):
        return getattr(self._peer, name)

    def set_level(self, *args, **kwargs):
        time.sleep(self._delay)
        return self._peer.set_level(*args, **kwargs)


def _ordered_run(flush, delay=0.3):
    """
    The U250 ordering with the real G3 port service (pyqemu.board.
    _PortService) and stub hooks: in a's first quantum (stamp 5000 ns),
    run between the time thread's wake and its snapshot (_LazyVClock),
    its peripheral queues a level event, whose send takes ``delay`` s;
    a parks at once.  With ``flush`` the time thread waits for the send
    before the WAITING (before_waiting=service.flush, as _ChildLink
    does); without it the WAITING goes first and the run moves on.
    Returns b's lateness counters once the event arrived (or 'late' if
    the coordinator already failed the run on it: the control only).
    """
    # pylint: disable=import-outside-toplevel,protected-access
    import types
    from pyqemu.board import _PortService
    from pyqemu.peripheral import LinkPort, PeripheralHandle
    q = 10_000
    stub = Stub(time_limit_ns=0)
    service = None
    try:
        stub.coord.declare('a')
        stub.coord.declare('b')
        stub.coord.connect('a', 'src.gpio', 'b', 'sink.gpio')
        got = []
        lp = LinkPort('gpio', 'gpio', 'out', 1)
        handle = PeripheralHandle('src', 0, (lp,))
        periph = types.SimpleNamespace(handle=handle)
        machine = types.SimpleNamespace(
            _ext=types.SimpleNamespace(_in_peripheral_callback=lambda: 0),
            _linked=[('src', types.SimpleNamespace(closed=False), periph,
                      handle, ((lp, None),))])
        service = _PortService(machine, 'a')
        va, vb = _LazyVClock(5000), FakeVClock(5000)
        va.on_grant = lambda: handle.set_level('gpio', 0, True)
        c_end, p_end = link.socketpair()
        stub.coord.attach(c_end)
        a = link.PeerLink(p_end, 'a', service.ports, vclock=va,
                          before_waiting=service.flush if flush else None)
        stub.peers.append(a)
        a.start(5)
        service.start(a)
        service.peer = _SlowSender(a, delay)
        b = stub.peer('b', vb, ports=[link.Port(
            'sink.gpio', 'gpio', 'in', 1,
            event=lambda line, level, vt: got.append(vt))])
        try:
            st = stub.coord.run_until(3 * q, 30)
            assert st['failure'] is None
        except link.LockstepError as exc:
            # the control on a slow host: the coordinator saw it late
            assert not flush and ' late' in exc.reason, exc.reason
            return q, 1, 'late'
        wait_for(lambda: got, 10, 'the event at b')
        assert got == [5000] and handle.stats['sent'] == 1
        ts = b.time_status()
        return q, ts['events'], ts['max_lateness_ns']
    finally:
        if service is not None:
            service.stop()
            service.join(5)
        stub.close()


@needs_link
def test_stub_events_before_waiting():
    # U250: an event a peripheral queued in a quantum reaches the
    # coordinator before that quantum's WAITING, however slow its send:
    # b sees it before its next GRANT, at most one quantum late.  The
    # same run without the time thread's flush is the control: the
    # WAITING overtakes the event, which reaches b quanta later
    q, events, late = _ordered_run(flush=True)
    assert (events, late) == (1, q), late
    q, events, late = _ordered_run(flush=False)
    assert events == 1 and (late == 'late' or late > q), late
    # the flush never spins on an operation that cannot be handed off:
    # a malformed one is handed off when serving it raises, and after
    # the service thread died flush() returns at once
    # pylint: disable=import-outside-toplevel,protected-access
    import types
    from pyqemu.board import _PortService
    from pyqemu.peripheral import LinkPort, PeripheralHandle
    lp = LinkPort('gpio', 'gpio', 'out', 1)
    handle = PeripheralHandle('src', 0, (lp,))
    service = _PortService(types.SimpleNamespace(
        _ext=types.SimpleNamespace(_in_peripheral_callback=lambda: 0),
        _linked=[('src', types.SimpleNamespace(closed=False),
                  types.SimpleNamespace(handle=handle), handle,
                  ((lp, None),))]), 'x')

    class Dying:
        is_down = False
        clock = staticmethod(lambda: 0)

        @staticmethod
        def set_level(*args, **kwargs):
            raise SystemExit('the service thread dies')
    try:
        service.start(Dying())
        assert service.post(handle, ('level',))         # malformed
        t0 = time.monotonic()
        service.flush()
        assert time.monotonic() - t0 < 1.0
        assert handle.stats['failed'] == 1 and service.alive
        handle.set_level('gpio', 0, True)               # kills it
        wait_for(lambda: not service.alive, 5, 'the thread to end')
        assert service.post(handle, ('level', 'gpio', 0, True, 0))
        t0 = time.monotonic()
        service.flush()
        assert time.monotonic() - t0 < 1.0
    finally:
        service.stop()
        service.join(5)


# --- Spawned peers ----------------------------------------------------------

def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def spawn(coord, peer_id, build='count', **opts):
    return board().Machine.spawn(_target(), f'lockstep_build:{build}',
                                 link=coord, peer_id=peer_id,
                                 pythonpath=[PKGDIR, TESTS], **opts)


def regs(p):
    out = p.qmp('human-monitor-command',
                **{'command-line': 'info registers'})
    r0 = int(re.search(r'R00=([0-9a-f]+)', out).group(1), 16)
    pc = int(re.search(r'R15=([0-9a-f]+)', out).group(1), 16)
    return r0, pc


def cpu_seconds(pid):
    with open(f'/proc/{pid}/stat', encoding='ascii') as f:
        fields = f.read().rsplit(')', 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')


def check_exit(p, code=0):
    assert p.exitcode == code, (p.exitcode, p.output)
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output


def no_extension():
    assert not [n for n in sys.modules if n.startswith('qemu._qemu_')]


def lockstep_coord(quantum_ns=100_000, claim_timeout_ms=5000, **kwargs):
    fails = []
    policy = SyncPolicy(quantum_ns=quantum_ns,
                        claim_timeout_ms=claim_timeout_ms)
    coord = link.Coordinator(sync=policy, time_limit_ns=0,
                             on_fail=fails.append, **kwargs)
    return coord, fails


@machine
def test_spawn_validation():
    # T7 and the launch rules: every refusal comes before a child runs
    coord, _ = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        M = board().Machine
        for icount in ('shift=auto', 'shift=auto,sleep=off', 'shift=3',
                       'shift=3,sleep=on', 'shift=3,sleep=off,align=on',
                       'shift=3,sleep=off,rr=record,rrfile=/dev/null'):
            exc = raises(ValueError, spawn, coord, 'a', icount=icount)
            assert 'lockstep' in str(exc), exc
        raises(ValueError, M.spawn, _target(), 'lockstep_build:count',
               sync=SyncPolicy())                   # no link
        raises(ValueError, spawn, coord, 'nobody')  # not declared
        raises(ValueError, spawn, coord, None)      # no peer id
        raises(ValueError, M.spawn, _target(), 'lockstep_build:count',
               peer_id='a')
        raises(ValueError, spawn, coord, 'a', sync=SyncPolicy())
        raises(ValueError, spawn, coord, 'a',
               rtc=RTCPolicy(epoch='2000-01-01'))
        raises(TypeError, spawn, coord, 'a', sync='lockstep')
        raises(TypeError, spawn, object(), 'a')
        # an option refused after the sync checks freezes nothing
        raises(TypeError, spawn, coord, 'a', build_args=[1])
        raises(TypeError, spawn, coord, 'a', icount=3)
        coord.declare('b')      # still open: no launch was registered
        plain = link.Coordinator()
        try:
            raises(ValueError, spawn, plain, 'a', sync=SyncPolicy())
        finally:
            plain.close()
        # a cycle quantum out of range at the declared reference clock
        bad = link.Coordinator(sync=SyncPolicy(quantum_cycles=10))
        try:
            bad.declare('a', cpu_hz=100_000_000)
            exc = raises(ValueError, spawn, bad, 'a')
            assert 'outside' in str(exc)
        finally:
            bad.close()
        assert coord.session('a') is None
        no_extension()
    finally:
        coord.close()


@machine
def test_spawn_cores_shift():
    # D75: Machine.spawn passes the machine's effective CPU count as the
    # peer's cores, so a 4-core 125 MHz peer shifts from its 500 MHz
    # total rate (shift 1) and runs one barrier under 4-vCPU RR; an
    # explicit icount= still wins, and a spawn's effective count (1 by
    # default) supersedes a declared cores=4
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a', 'count4', cpus=4) as a:
            assert a.icount == 'shift=1,sleep=off'
            peer = coord.time_status()['peers']['a']
            assert peer['cores'] == 4
            assert peer['total_hz'] == 4 * HZ_SHIFT3
            assert peer['icount_shift'] == 1
            st = coord.run_until(100_000, RUN_TIMEOUT)
            peer = st['peers']['a']
            assert st['state'] == 'held' and st['barriers'] == 1
            assert peer['claimed'] and peer['grants'] == 1
            assert 100_000 <= peer['elapsed_ns'] < 100_000 + 2
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3, cores=4)
        with spawn(coord, 'a', 'count4', cpus=4,
                   icount='shift=2,sleep=off') as a:
            assert a.icount == 'shift=2,sleep=off'
            peer = coord.time_status()['peers']['a']
            assert peer['cores'] == 4 and peer['icount_shift'] == 2
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3, cores=4)
        with spawn(coord, 'a', 'count4', cpus=4) as a:
            assert a.icount == 'shift=1,sleep=off'
            peer = coord.time_status()['peers']['a']
            assert peer['cores'] == 4
            assert peer['total_hz'] == 4 * HZ_SHIFT3
            assert peer['icount_shift'] == 1
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3, cores=4)
        with spawn(coord, 'a') as a:
            assert a.icount == 'shift=3,sleep=off'
            peer = coord.time_status()['peers']['a']
            assert peer['cores'] == 1
            assert peer['total_hz'] == HZ_SHIFT3
            assert peer['icount_shift'] == 3
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()


@machine
def test_t1_quanta():
    # T1: a busy counting loop at shift 3 under k quanta of 100_003 ns
    # (not a multiple of 2^shift): each WAITING within one instruction
    # of the ledger, and I_k * 2^shift in [D_k, D_k + 2^shift)
    q = 100_003
    coord, fails = lockstep_coord(q)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a') as a:
            assert a.icount == 'shift=3,sleep=off'
            base = None
            for k in range(1, 7):
                st = coord.run_until(k * q, RUN_TIMEOUT)
                peer = st['peers']['a']
                base = peer['base_vtime_ns']
                d_k = peer['virtual_ns'] - base
                assert k * q <= d_k < k * q + UNIT, (k, d_k)
                r0, pc = regs(a)
                insns = lb.instructions(r0, pc)
                assert d_k <= insns * UNIT < d_k + UNIT, (k, insns, d_k)
                assert insns * UNIT == d_k      # busy: no warp
            st = coord.time_status(history=True)
            hist = st['peers']['a']['history']
            assert tuple(hist[0]) == (0, base) and len(hist) == 7
            for grants, vtime in hist[1:]:
                assert grants * q <= vtime - base < grants * q + UNIT
            assert st['skew_ns']['max'] < UNIT
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()


def two_peer_run(hz_a, hz_b, q, until, build='count'):
    coord, fails = lockstep_coord(q)
    try:
        coord.declare('a', cpu_hz=hz_a)
        coord.declare('b', cpu_hz=hz_b)
        with spawn(coord, 'a', build) as a, spawn(coord, 'b', build) as b:
            st = coord.run_until(until, RUN_TIMEOUT)
            st = coord.time_status(history=True)
            out = {'status': st, 'regs': [regs(a), regs(b)],
                   'icount': [a.icount, b.icount]}
            coord.close()
        check_exit(a)
        check_exit(b)
        assert not fails, fails
        return out
    finally:
        coord.close()


@machine
def test_t2_determinism():
    # T2: two peers of different declared clocks (100 MHz: shift 3,
    # 800 MHz: shift 0) with no cross traffic; two identical runs give
    # identical WAITING sequences and instruction counts
    runs = [two_peer_run(100_000_000, 800_000_000, 100_000, 1_000_000)
            for _ in range(2)]
    for run in runs:
        assert run['icount'] == ['shift=3,sleep=off', 'shift=0,sleep=off']
        st = run['status']
        assert st['reference_hz'] == 100_000_000
        assert st['rounds'] == 10 and st['barriers'] == 10
        for pid in ('a', 'b'):
            assert st['peers'][pid]['elapsed_ns'] >= 1_000_000
    first, second = runs
    for pid in ('a', 'b'):
        h1 = [tuple(x) for x in first['status']['peers'][pid]['history']]
        h2 = [tuple(x) for x in second['status']['peers'][pid]['history']]
        b1 = first['status']['peers'][pid]['base_vtime_ns']
        b2 = second['status']['peers'][pid]['base_vtime_ns']
        assert [(g, v - b1) for g, v in h1] == [(g, v - b2) for g, v in h2]
    assert first['regs'] == second['regs']
    # the 800 MHz peer runs 8x the instructions of the 100 MHz one
    (ra, pa), (rb, pb) = first['regs']
    assert lb.instructions(rb, pb) == 8 * lb.instructions(ra, pa)


@machine
def test_t3_waiting_spawned():
    # T3 (QMP side): while WAITING, query-status answers at once, nothing
    # moves and the child idles
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a') as a:
            st = coord.run_until(300_000, RUN_TIMEOUT)
            before = regs(a)
            waits = coord.session('a').stats['waiting']
            t0 = time.monotonic()
            assert a.qmp('query-status')['status'] == 'running'
            latency = time.monotonic() - t0
            assert latency < 2.0, latency
            time.sleep(0.3)
            cpu0 = cpu_seconds(a.pid)
            time.sleep(1.0)
            cpu = cpu_seconds(a.pid) - cpu0
            assert cpu < 0.25, cpu
            assert regs(a) == before
            assert coord.session('a').stats['waiting'] == waits
            assert coord.time_status()['peers']['a']['virtual_ns'] == \
                st['peers']['a']['virtual_ns']
            NUMBERS['t3_qmp_latency_s'] = round(latency, 4)
            NUMBERS['t3_child_cpu_s_per_s'] = cpu
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()


@machine
def test_t4_idle():
    # T4: an idle guest (WFI; its one timer at 16 us is due past the
    # first horizon of 10 us) parks exactly at every horizon, before and
    # after the timer, and with no timer left
    coord, fails = lockstep_coord(10_000)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a', 'wfi') as a:
            st = coord.run_until(60_000, RUN_TIMEOUT)
            st = coord.time_status(history=True)
            peer = st['peers']['a']
            base = peer['base_vtime_ns']
            assert [v - base for _, v in peer['history']] == \
                list(range(0, 60_001, 10_000))
            assert st['skew_ns']['max'] == 0
            coord.close()
        check_exit(a)
        assert 'icount sleep disabled and no active timers' not in a.output
        assert not fails
    finally:
        coord.close()


@machine
def test_t5_foreign_resume():
    # T5: stop/cont and system_reset while WAITING run no instruction
    # and send no second WAITING; the next grant still meets the ledger
    q = 100_000
    coord, fails = lockstep_coord(q)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a') as a:
            coord.run_until(q, RUN_TIMEOUT)
            sess = coord.session('a')
            waits = sess.stats['waiting']
            before = regs(a)
            assert before != (0, 0)
            assert a.qmp('stop') == {}
            assert a.qmp('query-status')['status'] == 'paused'
            assert a.qmp('cont') == {}
            time.sleep(0.5)
            assert a.qmp('query-status')['status'] == 'running'
            assert regs(a) == before
            assert a.qmp('system_reset') == {}
            time.sleep(0.5)
            assert regs(a) == (0, 0)        # reset, then no instruction
            time.sleep(0.3)
            assert regs(a) == (0, 0)
            assert sess.stats['waiting'] == waits
            st = coord.run_until(2 * q, RUN_TIMEOUT)
            peer = st['peers']['a']
            assert q * 2 <= peer['elapsed_ns'] < 2 * q + UNIT
            # exactly one quantum of the counting loop since the reset
            assert lb.instructions(*regs(a)) == q // UNIT
            coord.close()
        check_exit(a)
        assert not fails
    finally:
        coord.close()


@machine
def test_t8_link_down_and_shutdown():
    # T8: a peer killed while WAITING fails the run and stops the other;
    # shutdown while WAITING (coordinator closed first) is clean, and a
    # peer quitting on its own fails a running lockstep
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.declare('b', cpu_hz=HZ_SHIFT3)
        a = spawn(coord, 'a')
        b = spawn(coord, 'b')
        try:
            coord.run_until(200_000, RUN_TIMEOUT)
            proc = a._proc     # pylint: disable=protected-access
            b.kill()
            wait_for(lambda: fails, 10, 'the run to fail')
            assert 'peer b link DOWN' in fails[0], fails
            proc.wait(30)      # a stops by itself
            exc = raises(link.LockstepError, coord.run_until, 300_000, 5)
            assert 'peer b' in exc.reason
        finally:
            a.close()
            b.close()
        check_exit(a)
        assert 'lockstep link DOWN, stopping the machine' in a.output
        assert 'lockstep run failed: peer b link DOWN' in a.output
        assert len(fails) == 1
    finally:
        coord.close()
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a') as a:
            coord.run_until(100_000, RUN_TIMEOUT)
        check_exit(a)
        wait_for(lambda: fails, 10, 'the run to fail')
        assert 'peer a link DOWN: bye received: machine stopped' in fails[0]
    finally:
        coord.close()
    coord, fails = lockstep_coord()
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        with spawn(coord, 'a') as a:
            coord.run_until(100_000, RUN_TIMEOUT)
            coord.close()
            a._proc.wait(30)   # pylint: disable=protected-access
        check_exit(a)
        assert 'bye received: coordinator closing' in a.output
        assert not fails
    finally:
        coord.close()


@machine
def test_performance_spawn():
    # performance mode keeps the plumbing consistent: a linked peer is
    # not claimed, its icount passes through (shift=auto is legal here),
    # WELCOME has no quantum and a link DOWN does not stop the machine
    coord = link.Coordinator(sync=SyncPolicy('performance'))
    try:
        with spawn(coord, 'a', icount='shift=auto') as a:
            assert a.icount == 'shift=auto' and not a.sync.lockstep
            sess = coord.wait_peer('a', 10)
            assert 'time.lockstep' not in sess.caps
            st = coord.time_status()
            assert st['mode'] == 'performance' and not st['barrier_active']
            # U46: the peer is observed, never claimed
            assert set(st['peers']) == {'a'} and st['quantum_ns'] is None
            assert st['peers']['a']['pacing'] == 'icount_auto'
            assert sess.stats['waiting'] == 0
            coord.close()
            time.sleep(0.5)
            assert a.qmp('query-status')['status'] == 'running'
        check_exit(a)
        assert 'stopping the machine' not in a.output
    finally:
        coord.close()


@machine
def test_claim_gate_starts_at_run_until():
    # D34: spawning peers one after the other, with pauses longer than
    # claim_timeout_ms, before run_until() does not trip the gate; a
    # declared peer that is never spawned fails run_until() once the
    # timeout has passed from its start, and stops the spawned peer
    coord, fails = lockstep_coord(claim_timeout_ms=1000)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.declare('b', cpu_hz=HZ_SHIFT3)
        a = spawn(coord, 'a')
        time.sleep(1.5)
        b = spawn(coord, 'b')
        time.sleep(1.5)
        with a, b:
            st = coord.run_until(200_000, RUN_TIMEOUT)
            assert st['failure'] is None and st['barriers'] == 2
            coord.close()
        check_exit(a)
        check_exit(b)
        assert not fails
    finally:
        coord.close()
    coord, fails = lockstep_coord(claim_timeout_ms=1000)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.declare('ghost')
        a = spawn(coord, 'a')
        try:
            time.sleep(1.5)
            assert not fails
            t0 = time.monotonic()
            exc = raises(link.LockstepError, coord.run_until, 100_000)
            elapsed = time.monotonic() - t0
            assert 0.99 <= elapsed < 10, elapsed
            assert 'claim timeout: ghost' in exc.reason
            a._proc.wait(30)   # pylint: disable=protected-access
        finally:
            a.close()
        check_exit(a)
        assert 'lockstep run failed: claim timeout: ghost' in a.output
    finally:
        coord.close()


def free_rate(seconds=2.0):
    """Virtual ns per host second of the counting loop under the same
    icount without lockstep (no sync, no hook)."""
    with board().Machine.spawn(_target(), 'lockstep_build:count',
                               icount='shift=3,sleep=off',
                               pythonpath=[PKGDIR, TESTS]) as p:
        time.sleep(0.5)
        t0 = time.monotonic()
        i0 = lb.instructions(*regs(p))
        time.sleep(seconds)
        i1 = lb.instructions(*regs(p))
        t1 = time.monotonic()
    check_exit(p)
    return (i1 - i0) * UNIT / (t1 - t0)


@machine
def test_two_instance_skew_overhead():
    # The stored verify: two spawned instances in lockstep at a stated
    # quantum report the observed skew and the barrier overhead
    free = free_rate()
    NUMBERS['free_running_virtual_ns_per_s'] = round(free)
    for q, until in ((100_000, 20_000_000), (1_000_000, 50_000_000)):
        run = two_peer_run(HZ_SHIFT3, HZ_SHIFT3, q, until)
        st = run['status']
        assert st['failure'] is None
        assert st['barriers'] == until // q
        assert st['skew_ns']['max'] < UNIT
        assert st['skew_ns']['peer_spread_max'] < UNIT
        for pid in ('a', 'b'):
            assert until <= st['peers'][pid]['elapsed_ns'] < until + UNIT
        lat = st['barrier_latency_ns']
        NUMBERS[f'q{q}'] = {
            'quantum_ns': st['quantum_ns'], 'virtual_ns': st['virtual_ns'],
            'barriers': st['barriers'], 'host_ms': st['host_ns'] / 1e6,
            'virtual_to_host_ratio': st['virtual_to_host_ratio'],
            'effective_hz': st['effective_hz'],
            'lockstep_virtual_ns_per_s': st['virtual_to_host_ratio'] * 1e9,
            'overhead_vs_free': 1 - st['virtual_to_host_ratio'] * 1e9 / free,
            'barrier_latency_us': {k: None if v is None else v / 1e3
                                   for k, v in lat.items() if k != 'count'},
            'skew_max_ns': st['skew_ns']['max'],
            'peer_spread_max_ns': st['skew_ns']['peer_spread_max'],
            'peer_spread_mean_ns': st['skew_ns']['peer_spread_mean'],
            'wait_host_ms': {p: v['wait_host_ns'] / 1e6
                             for p, v in st['peers'].items()},
            'rtc_spread_s': st['rtc']['spread_s'],
        }
    print('LOCKSTEP-NUMBERS ' + json.dumps(NUMBERS, sort_keys=True),
          file=sys.stderr)


# --- Spawned link-port peers (U250) -----------------------------------------

def xp_words(p, addr, n):
    """n 32-bit words at the guest physical addr, over QMP (HMP xp: RAM,
    or registers through a device's read callback)."""
    out = p.qmp('human-monitor-command',
                **{'command-line': f'xp /{n}wx {addr:#x}'})
    words = []
    for line in out.splitlines():
        if ':' in line:
            words += [int(w, 16) for w in line.split(':', 1)[1].split()]
    assert len(words) == n, out
    return words


def periph(p):
    """The registers of a lockstep_build._Records peripheral."""
    keys = ('count', 'order', 'sent', 'dropped', 'queued', 'sends')
    return dict(zip(keys, xp_words(p, lb.PERIPH_BASE, len(keys))))


def records(p, n, table=lb.RECORDS):
    """The first n vtime records of a lockstep_build._Records (the
    senders' stamps; with table=lb.APPLIED the application times)."""
    if not n:
        return []
    w = xp_words(p, lb.PERIPH_BASE + table, 2 * n)
    return [w[i] | w[i + 1] << 32 for i in range(0, 2 * n, 2)]


def lateness(stamps, applied):
    """(events_late, max_lateness_ns) as D46 counts them: an event is
    late when it was applied after its stamp; an early one (a future
    stamp, applied on receipt) is not counted."""
    late = [a - s for s, a in zip(stamps, applied) if a > s]
    return len(late), max(late, default=0)


@machine
def test_t2_gpio_across():
    # T2 (U250): a GPIO line from a's guest (a Python peripheral write,
    # its LINK_PORTS "gpio" out) to b's Python peripheral (its "gpio" in
    # port) is received within one quantum (plus one instruction) of
    # its stamp, early or late (b's receipt time minus a's stamp, both
    # signs bounded); b echoes each event from its link_event callback,
    # so the echo carries b's virtual time at the receipt back to a
    # (only the a->b crossing is timed; the echoes are counted).  No
    # event is lost, none is dropped, the stamps are the guest's store
    # instants.  Both peers are Machine.spawn children served by the G3
    # port service: no hand-built peer, no test-only hook.  The race
    # U250 fixed (an event sent after its quantum's WAITING) shows here
    # only now and then (about 1 run in 4 to 5 on base 1198e3f158);
    # test_stub_events_before_waiting is its deterministic test
    q = 100_000
    coord, fails = lockstep_coord(q)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.declare('b', cpu_hz=HZ_SHIFT3)
        coord.connect('a', 'src.gpio', 'b', 'sink.gpio')
        coord.connect('b', 'sink.echo', 'a', 'src.echo')
        with spawn(coord, 'a', 'gpio_src') as a, \
                spawn(coord, 'b', 'gpio_sink') as b:
            st = coord.run_until(2_000_000, RUN_TIMEOUT)
            assert st['failure'] is None
            base = st['peers']['a']['base_vtime_ns']

            def settled():
                # both peers WAITING: the queued events and the echoes
                # are still delivered (served under each child's BQL)
                pa, pb = periph(a), periph(b)
                return pa['sends'] == pa['sent'] == pb['count'] == \
                    pb['sends'] == pb['sent'] == pa['count']
            wait_for(settled, 30, 'the events and their echoes')
            pa, pb = periph(a), periph(b)
            stamps = records(b, pb['count'])
            applied = records(b, pb['count'], lb.APPLIED)
            recv = records(a, pa['count'])
            status = coord.time_status()
            coord.close()
        check_exit(a)
        check_exit(b)
        assert not fails, fails
        n = len(stamps)
        assert n >= 50, n
        assert len(recv) == n
        for p in (pa, pb):
            assert p['dropped'] == 0 and p['queued'] == p['sent']
            assert p['order'] == 1, p
        # the sender's stamps: the store instants of a busy guest, one
        # every GPIO_PERIOD instructions, inside the granted time
        period = lb.GPIO_PERIOD * UNIT
        assert all(y - x == period for x, y in zip(stamps, stamps[1:])), \
            stamps[:4]
        assert stamps[0] - base == period
        assert stamps[-1] <= base + 2_000_000 + UNIT
        diffs = [r - s for s, r in zip(stamps, recv)]
        assert max(abs(d) for d in diffs) <= q + UNIT, (min(diffs),
                                                        max(diffs))
        # U301: each event was applied (link_event's applied_ns) no
        # later than the echo it sent from that callback was stamped
        assert all(0 < x <= r for x, r in zip(applied, recv)), \
            (applied[:4], recv[:4])
        # what b's adapter reported (U250: a's events are sent before
        # the WAITING of the quantum they were stamped in, so none
        # reaches b after its next GRANT)
        late = status['peers']['b']
        assert late['max_lateness_ns'] <= q + UNIT
        NUMBERS['t2_gpio'] = {'events': n, 'max_ns': max(diffs),
                              'min_ns': min(diffs),
                              'events_late': late['events_late'],
                              'max_lateness_ns': late['max_lateness_ns'],
                              'first_stamp_rel_ns': stamps[0] - base}
    finally:
        coord.close()


@machine
def test_t3_link_read_while_waiting():
    # T3 (link side, U250): a link MMIO read while WAITING is served by
    # the spawned child's Python peripheral (G3 port service) at once,
    # stamped with the WAITING instant; registers and the WAITING count
    # do not move.  The read raises the peripheral's IRQ output into
    # the nRF51 RNG's tep_start, which arms the RNG's QEMU_CLOCK_VIRTUAL
    # timer due at that instant: it fires only on the next GRANT, before
    # any instruction (Q8 (a)), and its interrupt reaches the guest's
    # ISR at the WAITING position and CNTVCT.  The serving peer is a
    # spawned G3 child; the requester "cpu" is a PeerLink client stub
    # in this process (undeclared, so never claimed: a lockstep
    # coordinator refuses to spawn an undeclared peer, and a declared
    # one would be parked like the target).  The latency bound (2 s) is
    # loose for slow hosts; the measured value goes to NUMBERS
    q = 100_000
    coord, fails = lockstep_coord(q)
    req = None
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.connect('cpu', 'bus', 'a', 'tp.regs')
        with spawn(coord, 'a', 'timer_target') as a:
            c_end, p_end = link.socketpair()
            coord.attach(c_end)
            req = link.PeerLink(p_end, 'cpu',
                                [link.Port('bus', 'mmio', 'out')])
            req.start(30)
            st = coord.run_until(q, RUN_TIMEOUT)
            wait_vt = st['peers']['a']['virtual_ns']
            sess = coord.session('a')
            waits = sess.stats['waiting']
            before = regs(a)
            assert before[0] > 0 and before[1] in (lb.TIMER_LOOP,
                                                   lb.TIMER_LOOP + 4)
            assert xp_words(a, lb.RESULT, 1) == [0]
            lat = []
            for addr in (0x10, 0x20, 0x30):
                env = link.wire.make(req.pb, 'MSG_MMIO_READ_REQ',
                                     port=req.bound['bus'])
                env.mmio_read_req.addr = addr
                env.mmio_read_req.size = 4
                t0 = time.monotonic()
                rsp, _ = req.request(env, deadline_ms=10_000)
                lat.append(time.monotonic() - t0)
                assert rsp.mmio_read_rsp.value == addr
                assert rsp.vtime_ns == wait_vt
                time.sleep(0.2)
            assert max(lat) < 2.0, lat
            NUMBERS['t3_link_read_latency_s'] = round(max(lat), 4)
            time.sleep(0.3)
            # still WAITING: nothing ran, the timer armed at wait_vt by
            # the first read has not fired (VALRDY clear, no ISR)
            assert xp_words(a, lb.PERIPH_BASE, 1) == [3]
            assert xp_words(a, lb.RNG_BASE + 0x100, 1) == [0]
            assert xp_words(a, lb.RESULT, 1) == [0]
            assert regs(a) == before
            assert sess.stats['waiting'] == waits
            assert coord.time_status()['peers']['a']['virtual_ns'] == wait_vt
            coord.run_until(2 * q, RUN_TIMEOUT)
            count, r0, lr, lo, hi = xp_words(a, lb.RESULT, 5)
            coord.close()
        check_exit(a)
        assert not fails
        # the timer fired on the GRANT: the ISR ran once, interrupting
        # the loop exactly where it stood WAITING (lr - 4 is the
        # interrupted PC), and read CNTVCT (16 ns ticks) two
        # instructions after the WAITING instant (the vector's branch,
        # then the mrrc itself)
        assert count == 1
        assert (r0, lr - 4) == before, ((r0, lr), before)
        cnt_ns = (lo | hi << 32) * 16
        at = wait_vt + 2 * UNIT
        NUMBERS['t3_timer_cntvct_minus_wait_ns'] = cnt_ns - wait_vt
        assert at - 16 < cnt_ns <= at, (cnt_ns, wait_vt)
    finally:
        coord.close()
        if req is not None:
            req.close()


@machine
def test_u301_late_events_reported():
    # U301 (D46) on two spawned peers: lateness is measured when an event is
    # applied, under the receiver's BQL, not when the link reader received
    # it. a's guest toggles a GPIO line LimitedSrc.LIMIT times (one store
    # every GPIO_PERIOD instructions, from the start of the first 10 ms
    # quantum). b runs the counting loop (its link threads read a virtual
    # clock that moves only when an icount slice ends, so it lags while b
    # runs) and its HoldSink records each event's stamp and link_event's
    # applied_ns; on the first event it makes its service thread hold b's
    # BQL for HOLD_S. The event the reader receives during the hold would be
    # timed at the lagging clock at receipt, but it is applied after b's
    # vCPU finished the quantum, at its boundary, so its lateness is larger
    # (the largest of the run, as it has the earliest stamp of the events
    # applied there). b's reported events_late and max_lateness_ns (its
    # CLOCK before its next WAITING) must be what the recorded application
    # times give; with the pre-U301 counting at receipt, max_lateness_ns
    # comes out smaller (measured: 3 of 3 runs fail). Every check is exact
    # or bounded by one quantum
    q = 10_000_000
    n = lb.LimitedSrc.LIMIT
    coord, fails = lockstep_coord(q)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.declare('b', cpu_hz=HZ_SHIFT3)
        coord.connect('a', 'src.gpio', 'b', 'sink.gpio')
        with spawn(coord, 'a', 'late_src') as a, \
                spawn(coord, 'b', 'hold_sink') as b:
            # all events are stamped in the first quantum and applied by
            # b before its second GRANT (U250); the CLOCK before b's
            # WAITING at 2q carries every one of them
            st = coord.run_until(2 * q, RUN_TIMEOUT)
            assert st['failure'] is None
            base = st['peers']['a']['base_vtime_ns']
            base_b = st['peers']['b']['base_vtime_ns']
            wait_for(lambda: periph(b)['count'] == n, 30, "b's events")
            pa, pb = periph(a), periph(b)
            holds = xp_words(b, lb.PERIPH_BASE + 0x18, 1)[0]
            stamps = records(b, n)
            applied = records(b, n, lb.APPLIED)
            peer_b = coord.time_status()['peers']['b']
            coord.close()
        check_exit(a)
        check_exit(b)
        assert not fails, fails
        assert pa['sends'] == pa['sent'] == n and pa['dropped'] == 0
        assert pb['count'] == n and pb['order'] == 1 and holds == 1
        period = lb.GPIO_PERIOD * UNIT
        assert stamps == [base + period * (i + 1) for i in range(n)], \
            stamps[:4]
        assert stamps[-1] < base + q
        # each event applied in b's first quantum, in order: while b
        # ran, at the clock as of the end of its last icount slice
        # (stale), from the hold on at its first boundary
        boundary = base_b + q
        assert applied == sorted(applied), applied
        assert base_b <= applied[0] and applied[-1] < boundary + UNIT, \
            sorted(set(applied))
        late, worst = lateness(stamps, applied)
        diffs = [x - s for s, x in zip(stamps, applied)]
        assert late == sum(d > 0 for d in diffs)
        assert worst == max([d for d in diffs if d > 0], default=0)
        assert max(abs(d) for d in diffs) <= q + UNIT, diffs
        # what b reported: exactly the application times' counts; the
        # early ones (applied before their stamp) not counted
        assert (peer_b['events_late'], peer_b['max_lateness_ns']) == \
            (late, worst), (peer_b, late, worst)
        # the hold: the events from then on were applied at the
        # boundary, after their stamps, so some are late
        assert applied[-1] >= boundary and late >= 1, sorted(set(applied))
        NUMBERS['u301_late'] = {'events': n, 'events_late': late,
                                'max_lateness_ns': worst,
                                'early': sum(d < 0 for d in diffs),
                                'min_diff_ns': min(diffs)}
    finally:
        coord.close()


@machine
def test_u301_event_while_waiting():
    # U301, Q8 (a) for a received link event on two spawned peers: with
    # both WAITING, a QMP read of a's PokeSrc POKE register (a's main
    # loop, a's clock stopped) toggles a's "gpio" line, stamped at a's
    # WAITING instant; b's EventTimer receives it while WAITING, so it
    # is applied at b's wait_vtime (link_event's applied_ns) and raises
    # its IRQ output into the nRF51 RNG's tep_start, arming the RNG
    # timer at that instant.  The timer must not fire while b WAITs
    # (VALRDY clear, no ISR, registers and WAITING count unchanged, a
    # second event served at the same instant too); it fires on the next
    # GRANT before any instruction: the ISR interrupts b's loop at the
    # WAITING PC and r0, and reads CNTVCT two instructions later
    q = 100_000
    coord, fails = lockstep_coord(q)
    try:
        coord.declare('a', cpu_hz=HZ_SHIFT3)
        coord.declare('b', cpu_hz=HZ_SHIFT3)
        coord.connect('a', 'src.gpio', 'b', 'et.gpio')
        with spawn(coord, 'a', 'poke_src') as a, \
                spawn(coord, 'b', 'event_timer') as b:
            st = coord.run_until(q, RUN_TIMEOUT)
            wait_a = st['peers']['a']['virtual_ns']
            wait_b = st['peers']['b']['virtual_ns']
            sess = coord.session('b')
            waits = sess.stats['waiting']
            before = regs(b)
            assert before[0] > 0 and before[1] in (lb.TIMER_LOOP,
                                                   lb.TIMER_LOOP + 4)
            assert xp_words(b, lb.RESULT, 1) == [0]
            for k in (1, 2):
                # rising edge (starts the RNG), then falling edge
                assert xp_words(a, lb.PERIPH_BASE + lb.POKE, 1) == [k % 2]
                wait_for(lambda k=k: periph(b)['count'] == k, 30,
                         f'event {k} at b')
            time.sleep(0.3)
            # still WAITING: the timer armed at wait_b has not fired
            assert xp_words(b, lb.RNG_BASE + 0x100, 1) == [0]
            assert xp_words(b, lb.RESULT, 1) == [0]
            assert regs(b) == before
            assert sess.stats['waiting'] == waits
            peers = coord.time_status()['peers']
            assert peers['b']['virtual_ns'] == wait_b
            assert peers['a']['virtual_ns'] == wait_a
            stamps = records(b, 2)
            applied = records(b, 2, lb.APPLIED)
            assert stamps == [wait_a, wait_a], (stamps, wait_a)
            assert applied == [wait_b, wait_b], (applied, wait_b)
            coord.run_until(2 * q, RUN_TIMEOUT)
            count, r0, lr, lo, hi = xp_words(b, lb.RESULT, 5)
            peer_b = coord.time_status()['peers']['b']
            coord.close()
        check_exit(a)
        check_exit(b)
        assert not fails, fails
        assert count == 1
        assert (r0, lr - 4) == before, ((r0, lr), before)
        cnt_ns = (lo | hi << 32) * 16
        at = wait_b + 2 * UNIT
        assert at - 16 < cnt_ns <= at, (cnt_ns, wait_b)
        # both peers stand at the same instant (one base, one ledger):
        # the events were applied exactly at their stamps, on time, and
        # b (which received nothing else) reported no late event
        assert wait_a == wait_b and stamps == applied
        assert (peer_b['events_late'], peer_b['max_lateness_ns']) == (0, 0)
        NUMBERS['u301_wait'] = {'wait_a': wait_a, 'wait_b': wait_b,
                                'cntvct_minus_wait_ns': cnt_ns - wait_b}
    finally:
        coord.close()


# --- Hand-built peers -------------------------------------------------------

class Child:
    """A lockstep_build.child_main peer on one end of a socketpair."""

    def __init__(self, cfg, coord=None):
        self.ours, theirs = socket.socketpair()
        cfg = dict(cfg, target=_target(), gendir=GENDIR)
        cfg.setdefault('icount', 'shift=3,sleep=off')
        env = dict(os.environ)
        env['PYTHONPATH'] = os.pathsep.join(
            [PKGDIR, SRCROOT, TESTS, os.path.join(SRCROOT, 'python')])
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        # pylint: disable=consider-using-with
        self.proc = subprocess.Popen(
            [sys.executable, '-c',
             'import lockstep_build as lb; lb.child_main()',
             json.dumps(cfg), str(theirs.fileno())],
            env=env, cwd=PKGDIR, pass_fds=(theirs.fileno(),),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        theirs.close()
        self.session = None
        if coord is not None:
            self.session = coord.attach(
                link.SocketTransport(self.ours, private=True))

    def result(self, timeout=120, code=0):
        out, err = self.proc.communicate(timeout=timeout)
        assert self.proc.returncode == code, (self.proc.returncode, err)
        assert not any(r in err for r in SANITIZER_REPORTS), err
        data = json.loads(out.splitlines()[-1]) if code == 0 else None
        return data, err

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()


def check_teardown(out):
    # T8: post_grant after detach is refused; the time thread was joined
    # before the release
    assert out['post_grant_after_detach'] is False
    assert out['time_thread_alive'] is False
    assert out['released'] is True


class RawCoordinator:
    """A scripted coordinator end (test_link.py's Raw): it frames and
    numbers, nothing else."""

    def __init__(self, sock):
        self.sock = sock
        self.seq = 0
        self.pb = link.load_schema()
        sock.settimeout(60)

    def send(self, name, **body):
        env = link.wire.make(self.pb, name)
        for key, value in body.items():
            setattr(link.wire.body(env, name), key, value)
        self.seq += 1
        env.seq = self.seq
        self.sock.sendall(link.wire.encode(env))

    def recv(self, timeout=60):
        self.sock.settimeout(timeout)
        frame = link.wire.decode(
            self.pb, lambda n: self.sock.recv(n, socket.MSG_WAITALL))
        return frame[0] if frame else None

    def handshake(self):
        hello, ports = self.recv(), self.recv()
        assert hello.type == self.pb.MSG_HELLO and \
            ports.type == self.pb.MSG_PORTS
        assert {c.name for c in hello.hello.caps} >= {'time.lockstep'}
        env = link.wire.make(self.pb, 'MSG_WELCOME')
        env.welcome.major = 1
        env.welcome.caps.add(name='time.lockstep', version=1)
        env.welcome.quantum_ns = 40_000
        self.seq += 1
        env.seq = self.seq
        self.sock.sendall(link.wire.encode(env))

    def waiting(self, timeout=60):
        while True:
            env = self.recv(timeout)
            assert env is not None, 'end of stream'
            name = link.wire.type_name(self.pb, env)
            if name == 'MSG_WAITING':
                return env.waiting.vtime_ns
            assert name in ('MSG_CLOCK', 'MSG_PING'), name

    def quiet(self, seconds):
        """No WAITING within ``seconds``."""
        try:
            vt = self.waiting(seconds)
        except socket.timeout:
            return True
        raise AssertionError(f'unexpected WAITING at {vt}')


@machine
def test_t6_grants_running_parking():
    # T6: grants accumulate (two back to back, a small one while a large
    # one runs) and a grant applied between the boundary and the park
    # resumes without a WAITING and without a false failure
    kid = Child({'peer_id': 'a', 'program': 'count', 'hold_park': True,
                 'heartbeat_ms': 0})
    raw = RawCoordinator(kid.ours)
    try:
        raw.handshake()
        raw.send('MSG_CLAIM')
        v0 = raw.waiting()
        # let the child complete its first park and arm the hold
        time.sleep(1.0)
        # the park after 40_000 ns is held (PARKING); no WAITING
        raw.send('MSG_GRANT', advance_ns=40_000)
        assert raw.quiet(1.0)
        raw.send('MSG_GRANT', advance_ns=60_000)
        v1 = raw.waiting()
        assert v0 + 100_000 <= v1 < v0 + 100_000 + UNIT
        # accumulation while running: the boundary moves
        raw.send('MSG_GRANT', advance_ns=2_000_000)
        raw.send('MSG_GRANT', advance_ns=1_000)
        v2 = raw.waiting()
        if v2 < v1 + 2_001_000:     # applied apart: a park in between
            assert v1 + 2_000_000 <= v2 < v1 + 2_000_000 + UNIT
            v2 = raw.waiting()
        assert v1 + 2_001_000 <= v2 < v1 + 2_001_000 + UNIT
        raw.send('MSG_BYE', reason='test done')
        out, err = kid.result()
        held, now = out['held']
        h1 = v0 + 40_000
        assert held['state'] == 'parking' and held['grants'] == 2
        assert held['horizon_ns'] == h1 + 60_000 and held['guard_ns'] == h1
        assert h1 <= now < h1 + UNIT
        later, now2 = out['held_later']
        assert later['state'] == 'parking' and now2 == now
        final = out['final']
        assert final['fail_reason'] == '' and final['state'] == 'waiting'
        assert final['waits'] in (3, 4)     # v0, v1, v2 (+ intermediate)
        assert out['time_status']['waiting_sent'] == final['waits']
        assert 'bye received: test done' in out['stop_reason']
        assert 'stopping the machine' in err
        check_teardown(out)
    finally:
        kid.kill()


@machine
def test_t7_attach_refused():
    # T7 at the attach: a child that bypasses the launcher's check with
    # shift=auto,sleep=off (which QEMU accepts) gets a lockstep error
    kid = Child({'peer_id': 'a', 'program': 'count',
                 'icount': 'shift=auto,sleep=off'})
    try:
        _, err = kid.result(code=1)
        assert 'RuntimeError: lockstep: cannot attach the virtual-clock ' \
            'hook' in err, err
        assert 'fixed shift' in err
    finally:
        kid.kill()


@machine
def test_t7_second_attach():
    # T7: a second attach of the hook to a machine that has one is
    # refused (the machine's thread, before the run)
    kid = Child({'peer_id': 'a', 'program': 'count', 'heartbeat_ms': 0,
                 'second_attach': True})
    raw = RawCoordinator(kid.ours)
    try:
        raw.handshake()
        raw.send('MSG_CLAIM')
        raw.waiting()
        raw.send('MSG_BYE', reason='test done')
        out, _ = kid.result()
        assert 'already has a virtual-clock hook' in out['second_attach']
        check_teardown(out)
    finally:
        kid.kill()


@machine
def test_t8_down_before_arm():
    # T8: a link that goes DOWN between the handshake and the arming of
    # the stop (here a BYE right after WELCOME, before any CLAIM) must
    # not leave a child that reports ready and parks for good
    kid = Child({'peer_id': 'a', 'program': 'count', 'heartbeat_ms': 0,
                 'down_before_arm': True})
    raw = RawCoordinator(kid.ours)
    try:
        raw.handshake()
        # after PeerLink.start returned (it checks DOWN itself); the
        # child's wrapper then waits for the DOWN, whatever the delay
        time.sleep(1.0)
        raw.send('MSG_BYE', reason='run failed at once')
        _, err = kid.result(timeout=60, code=1)
        assert 'LinkDown: lockstep: link DOWN before the run: bye ' \
            'received: run failed at once' in err, err
    finally:
        kid.kill()


@machine
def test_t8_full_queue():
    # T8: more grants than the hook's queue (64) before the main loop
    # applies any: the hook refuses the 65th, the peer BYEs with the
    # reason and stops its machine
    kid = Child({'peer_id': 'a', 'program': 'count', 'heartbeat_ms': 0,
                 'sleep_before_run': 1.5})
    raw = RawCoordinator(kid.ours)
    try:
        raw.handshake()
        raw.send('MSG_CLAIM')
        raw.waiting()
        for _ in range(65):
            raw.send('MSG_GRANT', advance_ns=1000)
        while True:
            env = raw.recv()
            assert env is not None
            if env.type == raw.pb.MSG_BYE:
                break
        assert 'refused by the hook' in env.bye.reason, env.bye.reason
        out, _ = kid.result()
        # the stop may come before the main loop applies the queue
        assert out['final']['state'] in ('running', 'failed')
        assert out['time_status']['grants_received'] == 64
        assert out['stop_reason'].startswith('lockstep: grant')
        check_teardown(out)
    finally:
        kid.kill()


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
    reasons = {'link': _link_reason(), 'machine': _machine_reason()}
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith('test_') and callable(fn) and
             (args.only is None or args.only in name)]
    failed = skipped = 0
    for name, fn in tests:
        reason = reasons.get(getattr(fn, 'kind', None))
        if reason:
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
