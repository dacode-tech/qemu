#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Performance mode (U46, D5; synchronization-design.md sections 2.1,
# 5.3-5.4, 6, 7 and 14): SyncPolicy("performance"), the per-instance
# pacing check of Machine.spawn (pyqemu.sync.icount_pacing), the
# advisory CLOCK heartbeat of pyqemu.link.PeerLink and the performance
# observer of pyqemu.link.Coordinator.
#
# - policy and validation without QEMU: icount_pacing, the coordinator
#   refusing time.lockstep, declare() and run_until();
# - stub peers without QEMU: two advisory peers with their own clocks at
#   different paces and a GPIO and an MMIO link; no CLAIM, GRANT or
#   WAITING; the coordinator records the CLOCK heartbeats, measures each
#   peer's pace, logs a WARNING for event lateness and for the virtual
#   time spread above max_skew_ns and never fails; a link DOWN detaches
#   one peer (ERR_CLOSED for requests to it) while the other keeps
#   running and reporting; a plain coordinator only counts CLOCKs;
# - spawned pyqemu-board peers (lockstep_build:count): three instances
#   with the host-paced default virtual clock, fixed -icount
#   shift=3,sleep=off and adaptive shift=auto, sharing the captured
#   emulated RTC base; no time.lockstep, no barrier, every peer keeps
#   running at its own measured pace (the PERFORMANCE-NUMBERS line on
#   stderr), one killed peer is reported detached while the others go
#   on; host-clock RTC; spawn refusals before any child runs.
#
# Run it like tests/pyqemu/test_lockstep.py (the build tree's pyvenv
# with protobuf, the generated schema, and on an ASan/UBSan build the
# preloaded runtime of tests/pyqemu/meson.build):
#
#   LD_PRELOAD=$(cc -print-file-name=libasan.so) \
#   ASAN_OPTIONS=detect_leaks=0:abort_on_error=1 \
#   UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
#   PYQEMU_PKGDIR=<build>/pyqemu PYQEMU_LINK_GENDIR=<build> \
#       <build>/pyvenv/bin/python3 -m pytest tests/pyqemu/test_performance.py
#
# or without pytest, as the meson "pyqemu" suite does:
#
#   <build>/pyvenv/bin/python3 tests/pyqemu/test_performance.py \
#       --pkgdir <build>/pyqemu --gendir <build> [--module qemu._qemu_arm]

import argparse
import json
import logging
import os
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
from pyqemu.rtc import RTCPolicy  # noqa: E402  (pure Python)
from pyqemu.sync import SyncPolicy, icount_pacing  # noqa: E402

SANITIZER_REPORTS = ('ERROR: AddressSanitizer', 'ERROR: LeakSanitizer',
                     'runtime error:')
HEARTBEAT_MS = 100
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
        time.sleep(0.01)


def raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f'{fn.__name__} did not raise {exc_type.__name__}')


def link_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith('link-') and t.is_alive()]


class Records(logging.Handler):
    """The WARNING records of pyqemu.link.coordinator."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages = []
        self.logger = logging.getLogger('pyqemu.link.coordinator')

    def emit(self, record):
        self.messages.append(record.getMessage())

    def __enter__(self):
        self.logger.addHandler(self)
        return self

    def __exit__(self, *exc):
        self.logger.removeHandler(self)


# --- The policy (pure Python) -----------------------------------------------

def test_icount_pacing():
    host = {'pacing': 'host', 'icount': None, 'icount_shift': None}
    assert icount_pacing(None) == host
    for value, pacing, shift in (
            ('shift=3', 'icount', 3), ('3', 'icount', 3),
            ('shift=0,sleep=off', 'icount', 0),
            ('sleep=on,shift=10,align=on', 'icount', 10),
            ('shift=7,align=off,sleep=off', 'icount', 7),
            ('shift=auto', 'icount_auto', None),
            ('shift=auto,sleep=on,align=off', 'icount_auto', None),
            # QEMU's short-form flags and boolean words
            ('shift=3,sleep', 'icount', 3),
            ('shift=3,nosleep', 'icount', 3),
            ('shift=4,sleep=no,align=false', 'icount', 4),
            ('shift=auto,sleep=yes', 'icount_auto', None)):
        assert icount_pacing(value) == {'pacing': pacing, 'icount': value,
                                        'icount_shift': shift}, value
    for bad, want in (('sleep=off', 'needs shift'),
                      ('shift=auto,sleep=off', 'shift=auto'),
                      ('shift=auto,nosleep', 'shift=auto'),
                      ('shift=3,align,nosleep', 'incompatible'),
                      ('shift=auto,align=on', 'shift=auto'),
                      ('shift=3,align=on,sleep=off', 'incompatible'),
                      ('shift=11', '0..10'), ('shift=-1', '0..10'),
                      ('shift=0x3', '0..10'),
                      ('shift=3,sleep=maybe', 'on or off'),
                      ('shift=3,rr=record,rrfile=x', 'record/replay'),
                      ('shift=3,rrsnapshot=s', 'record/replay'),
                      ('shift=3,q=1', 'unknown'),
                      ('shift=3,shift=4', 'repeated')):
        exc = raises(ValueError, icount_pacing, bad)
        assert str(exc).startswith('performance:') and want in str(exc), \
            (bad, exc)
    raises(TypeError, icount_pacing, 3)
    raises(TypeError, icount_pacing, '')
    p = SyncPolicy('performance', max_skew_ns=1000)
    assert p.mode == 'performance' and not p.lockstep
    assert p.report()['mode'] == 'performance'
    assert p.report()['max_skew_ns'] == 1000


# --- Stub peers: the observer without QEMU ----------------------------------

class PacedClock:
    """A virtual clock at ``rate`` virtual ns per host ns from ``start``."""

    def __init__(self, rate, start=0):
        self.rate = rate
        self.start = start
        self.t0 = time.monotonic()

    def __call__(self):
        return self.start + int((time.monotonic() - self.t0) * 1e9 *
                                self.rate)


@needs_link
def test_stub_advisory():
    # pylint: disable=too-many-locals,too-many-statements
    policy = SyncPolicy('performance', max_skew_ns=1_000_000,
                        rtc=RTCPolicy(epoch='2000-01-01'))
    raises(ValueError, link.Coordinator, sync=policy,
           caps={'port.gpio': 1, 'time.lockstep': 1})
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS)
    coord.connect('a', 'gpio', 'b', 'gpio')
    coord.connect('a', 'regs', 'b', 'bus')
    events = []
    peers = []
    try:
        raises(link.LinkError, coord.declare, 'a')
        raises(link.LinkError, coord.run_until, 1000)
        st = coord.time_status()
        assert st['mode'] == 'performance' and st['state'] == 'idle'
        assert st['peers'] == {} and st['virtual_to_host_ratio'] is None
        # a is slow and 2 s behind; b is fast: a's events reach b late
        clocks = {'a': PacedClock(0.5), 'b': PacedClock(2.0, 2_000_000_000)}
        ports = {
            'a': [link.Port('gpio', 'gpio', 'out', 1),
                  link.Port('regs', 'mmio', 'in', read=lambda a, s: 0x55,
                            write=lambda a, s, v: None)],
            'b': [link.Port('gpio', 'gpio', 'in', 1,
                            event=lambda *e: events.append(e)),
                  link.Port('bus', 'mmio', 'out')],
        }
        with Records() as log:
            for pid in ('a', 'b'):
                c_end, p_end = link.socketpair()
                coord.attach(c_end)
                peer = link.PeerLink(p_end, pid, ports[pid],
                                     clock=clocks[pid],
                                     heartbeat_ms=HEARTBEAT_MS)
                peers.append(peer.start(5))
            a, b = peers
            for peer in peers:
                assert 'time.lockstep' not in peer.caps
                assert peer.quantum_ns == 0 and peer.time_status() is None
            for level in (True, False, True):
                a.set_level('gpio', 0, level)
            assert b.mmio_read('bus', 0, 4) == 0x55
            wait_for(lambda: len(events) == 3, 10, 'the GPIO events')
            # every event stamped by a is in b's past
            assert all(e[2] < clocks['b']() for e in events)
            wait_for(lambda: all(
                coord.session(p).stats['clock'] >= 8 for p in 'ab'),
                     20, 'CLOCK heartbeats')
            st = coord.time_status()
        assert st['mode'] == 'performance' and not st['barrier_active']
        assert st['state'] == 'running' and st['failure'] is None
        assert st['quantum_ns'] is None and st['virtual_ns'] is None
        assert st['rounds'] == st['barriers'] == 0
        assert (st['reference_hz'], st['reference_source']) == \
            (10 ** 9, 'default')
        pa, pb = st['peers']['a'], st['peers']['b']
        for p, rate in ((pa, 0.5), (pb, 2.0)):
            assert p['attached'] and p['down_reason'] is None
            assert p['pacing'] is None      # not launched by Machine.spawn
            assert p['host_ns'] > 0 and p['elapsed_ns'] > 0
            assert abs(p['virtual_to_host_ratio'] - rate) < 0.15 * rate, p
            assert p['effective_hz'] == p['virtual_to_host_ratio'] * 10 ** 9
        assert pb['events_late'] == 3 and pb['max_lateness_ns'] > 2e9
        assert pa['events_late'] == 0
        assert st['events_late'] == 3
        # skew: b leads by its 2 s start plus the pace difference
        assert pb['skew_ns'] > 2e9 and pa['skew_ns'] == 0
        assert st['skew_ns']['max'] >= pb['skew_ns']
        assert st['skew_ns']['peer_spread_max'] > 2e9
        assert st['virtual_to_host_ratio'] == pa['virtual_to_host_ratio']
        # hand-built peers: the policy's RTC was never applied to them
        assert st['rtc'] == {'mode': 'emulated', 'start': 946684800,
                             'spread_s': None}
        assert pa['rtc_s'] is None and pb['rtc_s'] is None
        # one lateness WARNING per growth of the max past the threshold,
        # one spread WARNING; no failure
        assert any('events up to' in m and 'late' in m for m in log.messages)
        assert sum('apart' in m for m in log.messages) == 1, log.messages
        assert all(m.startswith('performance:') for m in log.messages)
        # no barrier: no CLAIM, GRANT or WAITING either way
        for peer in peers:
            assert peer.stats['time_dropped'] == 0
            sess = coord.session(peer.peer_id)
            assert sess.stats['waiting'] == 0
            assert sess.stats['time_dropped'] == 0
        # advisory link DOWN: a goes, b keeps running and reporting
        a.close('test: a stops')
        wait_for(lambda: not coord.time_status()['peers']['a']['attached'],
                 10, 'a detached')
        before = coord.session('b').stats['clock']
        exc = raises(link.ClosedError, b.mmio_read, 'bus', 0, 4)
        assert 'not attached' in str(exc)
        wait_for(lambda: coord.session('b').stats['clock'] >= before + 3,
                 10, 'b still reporting')
        st = coord.time_status()
        assert st['peers']['a']['down_reason'] is not None
        assert st['peers']['b']['attached'] and not b.is_down
        assert st['state'] == 'running' and st['failure'] is None
    finally:
        coord.close()
        for peer in peers:
            peer.close()
    wait_for(lambda: not link_threads(), 10, 'link threads to end')
    # a plain coordinator only counts an advisory peer's CLOCKs
    plain = link.Coordinator(heartbeat_ms=HEARTBEAT_MS)
    try:
        c_end, p_end = link.socketpair()
        plain.attach(c_end)
        q = link.PeerLink(p_end, 'q', heartbeat_ms=HEARTBEAT_MS).start(5)
        wait_for(lambda: plain.session('q').stats['clock'] >= 2, 10,
                 'CLOCKs')
        assert plain.session('q').stats['time_dropped'] == 0
        assert plain.time_status() is None
        q.close()
    finally:
        plain.close()
    wait_for(lambda: not link_threads(), 10, 'link threads to end')


class ManualClock:
    """Host-paced virtual time plus a settable forward offset."""

    def __init__(self, offset=0):
        self.offset = offset
        self.t0 = time.monotonic()

    def __call__(self):
        return int((time.monotonic() - self.t0) * 1e9) + self.offset + 1


def stub_peer(coord, peer_id, ports=(), **kwargs):
    c_end, p_end = link.socketpair()
    sess = coord.attach(c_end)
    kwargs.setdefault('heartbeat_ms', HEARTBEAT_MS)
    return sess, link.PeerLink(p_end, peer_id, ports, **kwargs)


def clocks_of(coord, peer_id):
    sess = coord.session(peer_id)
    return 0 if sess is None else sess.stats['clock']


@needs_link
def test_stub_windows():
    # pylint: disable=too-many-locals,too-many-statements
    # the pace window and its lifetime: no heartbeat, a configured
    # reference frequency, history=, a new session of a peer id, the
    # pacing record of a session, unclocked (0) stamps, and the spread
    # WARNING re-arming once the spread fell back below the threshold
    policy = SyncPolicy('performance', reference_hz=100_000_000,
                        max_skew_ns=50_000_000)
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS)
    coord.connect('z', 'gpio', 'x', 'gpio')
    events = []
    peers = []
    try:
        # heartbeat_ms=0: no CLOCK, so no pace (None, never 0)
        _, quiet = stub_peer(coord, 'quiet', heartbeat_ms=0,
                             clock=ManualClock())
        peers.append(quiet.start(5))
        # a session Machine.spawn would have registered
        sess, x = stub_peer(
            coord, 'x', [link.Port('gpio', 'gpio', 'in', 1,
                                   event=lambda *e: events.append(e))],
            clock=ManualClock())
        coord._time.register_pacing(  # pylint: disable=protected-access
            sess, icount_pacing('shift=3,sleep'))
        peers.append(x.start(5))
        # an unclocked sender (the default clock 0)
        _, z = stub_peer(coord, 'z', [link.Port('gpio', 'gpio', 'out', 1)])
        peers.append(z.start(5))
        ycl = ManualClock(offset=100_000_000)
        _, y = stub_peer(coord, 'y', clock=ycl)
        xcl = x.clock
        with Records() as log:
            peers.append(y.start(5))
            z.set_level('gpio', 0, True)
            wait_for(lambda: events, 10, 'the GPIO event')
            # a long window first, so a 100 ms jump of x moves its
            # measured pace (and the estimate) only a little
            wait_for(lambda: all(clocks_of(coord, p) >= 15
                                 for p in ('x', 'y', 'z')), 20, 'CLOCKs')
            st = coord.time_status()
            assert sum('apart' in m for m in log.messages) == 1, \
                log.messages
            # x catches up: the spread falls below, the WARNING re-arms
            xcl.offset += 100_000_000
            base = clocks_of(coord, 'x')
            wait_for(lambda: clocks_of(coord, 'x') >= base + 4, 20, 'CLOCKs')
            assert sum('apart' in m for m in log.messages) == 1
            xcl.offset += 100_000_000
            base = clocks_of(coord, 'x')
            wait_for(lambda: sum('apart' in m for m in log.messages) == 2,
                     20, 'the second spread WARNING')
            # the unclocked event was not timed: no lateness WARNING
            assert not any('late' in m for m in log.messages), log.messages
        assert (st['reference_hz'], st['reference_source']) == \
            (100_000_000, 'configured')
        e = st['peers']['quiet']
        assert e['attached'] and e['virtual_ns'] is None
        assert e['virtual_to_host_ratio'] is None and \
            e['effective_hz'] is None and e['host_ns'] is None
        e = st['peers']['z']
        assert e['virtual_ns'] is None and e['virtual_to_host_ratio'] is None
        e = st['peers']['x']
        assert (e['pacing'], e['icount'], e['icount_shift']) == \
            ('icount', 'shift=3,sleep', 3)
        assert e['rtc_s'] == policy.rtc.start + e['virtual_ns'] // 10 ** 9
        assert e['events_late'] == 0 and e['max_lateness_ns'] == 0
        assert abs(e['effective_hz'] - e['virtual_to_host_ratio'] * 1e8) < 1
        assert st['peers']['y']['pacing'] is None
        assert st['peers']['y']['rtc_s'] is None
        # history= changes nothing in performance mode
        hist = coord.time_status(history=True)
        assert set(hist) == set(st) and all(
            'history' not in v for v in hist['peers'].values())
        # a new session of x: a new window, and no pacing record (it
        # was the old session's)
        old = coord.time_status()['peers']['x']
        x.close('test: x reconnects')
        wait_for(lambda: not coord.time_status()['peers']['x']['attached'],
                 10, 'x detached')
        c_end, p_end = link.socketpair()
        coord.attach(c_end)
        x2 = x.reconnect(p_end)
        peers.append(x2)
        wait_for(lambda: coord.time_status()['peers']['x'][
            'virtual_to_host_ratio'] is not None, 20, 'the new window')
        new = coord.time_status()['peers']['x']
        assert new['attached'] and new['down_reason'] is None
        assert new['base_vtime_ns'] > old['virtual_ns']
        assert new['pacing'] is None and new['rtc_s'] is None
        assert coord.time_status()['failure'] is None
    finally:
        coord.close()
        for peer in peers:
            peer.close()
    wait_for(lambda: not link_threads(), 10, 'link threads to end')


@needs_link
def test_lockstep_plain_peer_clock():
    # a plain peer's heartbeat CLOCKs at a lockstep coordinator are
    # recorded under "others", never dropped, and claim nothing
    coord = link.Coordinator(sync=SyncPolicy(quantum_ns=10_000),
                             heartbeat_ms=HEARTBEAT_MS)
    try:
        _, p = stub_peer(coord, 'p', clock=ManualClock())
        p.start(5)
        assert 'time.lockstep' in coord.caps and \
            'time.lockstep' not in p.caps
        wait_for(lambda: clocks_of(coord, 'p') >= 2, 10, 'CLOCKs')
        st = coord.time_status()
        assert st['mode'] == 'clock_synchronized' and st['peers'] == {}
        assert st['others'] == {'p': {'events_late': 0,
                                      'max_lateness_ns': 0,
                                      'events_dropped': 0}}
        assert st['state'] == 'idle' and st['failure'] is None
        assert coord.session('p').stats['time_dropped'] == 0
        p.close()
    finally:
        coord.close()
    wait_for(lambda: not link_threads(), 10, 'link threads to end')


# --- Spawned peers ----------------------------------------------------------

def board():
    # pylint: disable=import-outside-toplevel
    import pyqemu.board
    return pyqemu.board


def spawn(coord, peer_id, **opts):
    return board().Machine.spawn(_target(), 'lockstep_build:count',
                                 link=coord, peer_id=peer_id,
                                 pythonpath=[PKGDIR, TESTS], **opts)


def check_exit(p, code=0):
    assert p.exitcode == code, (p.exitcode, p.output)
    assert not any(r in (p.output or '') for r in SANITIZER_REPORTS), \
        p.output
    assert 'stopping the machine' not in (p.output or '')


def no_extension():
    assert not [n for n in sys.modules if n.startswith('qemu._qemu_')]


@machine
def test_spawn_validation():
    # every refusal comes before a child runs
    policy = SyncPolicy('performance')
    coord = link.Coordinator(sync=policy)
    plain = link.Coordinator()
    try:
        for icount in ('shift=auto,sleep=off', 'shift=11', 'sleep=off',
                       'shift=3,rr=record,rrfile=/dev/null'):
            exc = raises(ValueError, spawn, coord, 'a', icount=icount)
            assert str(exc).startswith('performance:'), exc
        raises(TypeError, spawn, coord, 'a', icount=3)
        exc = raises(ValueError, spawn, plain, 'a', sync=policy)
        assert 'performance' in str(exc)
        raises(ValueError, spawn, coord, 'a',
               sync=SyncPolicy('performance', max_skew_ns=5))
        raises(ValueError, spawn, coord, 'a',
               rtc=RTCPolicy(epoch='2000-01-01'))
        assert coord.session('a') is None
        assert coord.time_status()['peers'] == {}
        no_extension()
    finally:
        coord.close()
        plain.close()


def qmp_vtime(p):
    """The guest's instruction counter (r0) as a progress probe."""
    out = p.qmp('human-monitor-command',
                **{'command-line': 'info registers'})
    return int(out.split('R00=', 1)[1].split()[0], 16)


@machine
def test_performance_three_instances():
    # pylint: disable=too-many-locals
    # The stored verify: three instances in performance mode, each with
    # its own pacing, no cross-instance barrier, a measured pace each;
    # one killed instance is detached while the others keep running
    policy = SyncPolicy('performance', max_skew_ns=10 ** 12)
    fails = []
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS,
                             on_fail=fails.append)
    try:
        pacing = {'host': None, 'fixed': 'shift=3,sleep=off',
                  'auto': 'shift=auto'}
        procs = {}
        try:
            for pid, icount in pacing.items():
                opts = {} if icount is None else {'icount': icount}
                procs[pid] = spawn(coord, pid, **opts)
            for pid, p in procs.items():
                assert p.icount == pacing[pid] and not p.sync.lockstep
                assert p.rtc == policy.rtc
                assert p.rtc.argument == procs['host'].rtc.argument
                sess = coord.wait_peer(pid, 10)
                assert 'time.lockstep' not in sess.caps
            # measure over a window of host time
            time.sleep(1.0)
            t0 = time.monotonic()
            progress0 = {pid: qmp_vtime(p) for pid, p in procs.items()}
            time.sleep(3.0)
            progress1 = {pid: qmp_vtime(p) for pid, p in procs.items()}
            host_s = time.monotonic() - t0
            st = coord.time_status()
            assert st['mode'] == 'performance' and not st['barrier_active']
            assert st['state'] == 'running' and st['failure'] is None
            assert st['rounds'] == 0 and st['quantum_ns'] is None
            want = {'host': ('host', None), 'fixed': ('icount', 3),
                    'auto': ('icount_auto', None)}
            for pid, p in procs.items():
                e = st['peers'][pid]
                assert (e['pacing'], e['icount_shift']) == want[pid], e
                assert e['icount'] == pacing[pid]
                assert e['attached'] and e['virtual_ns'] > 0
                assert e['virtual_to_host_ratio'] > 0, e
                assert e['host_ns'] > 2e9, e
                assert e['effective_hz'] == \
                    e['virtual_to_host_ratio'] * 10 ** 9
                # every guest kept executing: no barrier holds any back
                assert progress1[pid] > progress0[pid], pid
                sess = coord.session(pid)
                assert sess.stats['waiting'] == 0
                assert sess.stats['clock'] >= 20
                assert p.qmp('query-status')['status'] == 'running'
                assert e['rtc_s'] == policy.rtc.start + \
                    e['virtual_ns'] // 10 ** 9
            # the default virtual clock follows the host clock while the
            # VM runs
            assert 0.8 < st['peers']['host']['virtual_to_host_ratio'] < 1.2
            # fixed icount paces by instructions, not by the host clock:
            # 2 instructions per loop iteration of 2^3 ns each
            insn_rate = 2 * 8 * (progress1['fixed'] - progress0['fixed']) \
                / host_s / 1e9
            fixed = st['peers']['fixed']['virtual_to_host_ratio']
            assert abs(fixed - insn_rate) < 0.15 * insn_rate, \
                (fixed, insn_rate)
            assert st['rtc']['mode'] == 'emulated'
            assert st['rtc']['start'] == policy.rtc.start
            NUMBERS['window'] = 'first to latest CLOCK per peer'
            NUMBERS['heartbeat_ms'] = HEARTBEAT_MS
            NUMBERS['peers'] = {
                pid: {'pacing': e['pacing'], 'icount': e['icount'],
                      'virtual_to_host_ratio':
                      round(e['virtual_to_host_ratio'], 4),
                      'effective_hz': round(e['effective_hz']),
                      'host_ms': round(e['host_ns'] / 1e6),
                      'virtual_ms': round(e['elapsed_ns'] / 1e6),
                      'guest_loop_iterations_per_s': round(
                          (progress1[pid] - progress0[pid]) / host_s),
                      'skew_ms': round(e['skew_ns'] / 1e6, 3)}
                for pid, e in st['peers'].items()}
            NUMBERS['composition'] = {
                'virtual_to_host_ratio':
                round(st['virtual_to_host_ratio'], 4),
                'effective_hz': round(st['effective_hz']),
                'peer_spread_max_ms':
                round(st['skew_ns']['peer_spread_max'] / 1e6, 3),
                'rtc_spread_s': st['rtc']['spread_s']}
            # advisory link DOWN: kill one instance
            procs['auto'].kill()
            wait_for(lambda: not coord.time_status()[
                'peers']['auto']['attached'], 20, 'auto detached')
            clocks = {pid: coord.session(pid).stats['clock']
                      for pid in ('host', 'fixed')}
            time.sleep(1.0)
            st = coord.time_status()
            assert st['peers']['auto']['down_reason'] is not None
            assert st['state'] == 'running' and st['failure'] is None
            for pid in ('host', 'fixed'):
                assert st['peers'][pid]['attached']
                assert coord.session(pid).stats['clock'] > clocks[pid]
                assert procs[pid].qmp('query-status')['status'] == \
                    'running'
            coord.close()
            time.sleep(0.5)
            for pid in ('host', 'fixed'):
                assert procs[pid].qmp('query-status')['status'] == \
                    'running'
        finally:
            for p in procs.values():
                p.close()
        for pid in ('host', 'fixed'):
            check_exit(procs[pid])
        assert not fails
    finally:
        coord.close()
    print('PERFORMANCE-NUMBERS ' + json.dumps(NUMBERS, sort_keys=True),
          file=sys.stderr)


@machine
def test_performance_host_rtc():
    # the host-clock RTC option plumbs through performance mode
    policy = SyncPolicy('performance', rtc=RTCPolicy('host'))
    coord = link.Coordinator(sync=policy, heartbeat_ms=HEARTBEAT_MS)
    try:
        with spawn(coord, 'h') as h:
            assert h.rtc.argument == 'base=utc,clock=host'
            wait_for(lambda: coord.session('h') is not None and
                     coord.session('h').stats['clock'] >= 3, 30, 'CLOCKs')
            st = coord.time_status()
            assert st['rtc'] == {'mode': 'host', 'start': None,
                                 'spread_s': None}
            assert st['peers']['h']['rtc_s'] is None
            assert st['peers']['h']['pacing'] == 'host'
            coord.close()
        check_exit(h)
    finally:
        coord.close()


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
