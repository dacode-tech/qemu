#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The vSwitch, stage 1 of D47 (pyqemu U326): the L2 forwarding core of
# pyqemu.link.switch (P3) and the coordinator's Ethernet segment medium
# (P2, pyqemu.link.coordinator.EthSegment), with stub peers whose "eth"
# ports attach to the segment over the existing point-to-point stream
# port (as test_link.py's test_can_eth does for a plain link):
#
# - the core alone: learning, unicast, flooding, filtering, invalid
#   frames, the table bound, the rate bound, aging, port flush;
# - a segment without a policy and in performance mode: frames forwarded
#   on receipt, 802.1Q frames passed through untouched with one learning
#   table (V0), counters, MAC aging on (an injected) host time, the
#   entries of a port flushed at DOWN, reconnect and RESET, backpressure
#   drops counted per target, composition errors;
# - a segment under a clock_synchronized policy with stub virtual-clock
#   peers (D-strict): a quantum's frames forwarded at the barrier in
#   (stamp, segment port index) order, not in arrival order; every frame
#   stamped in quantum k delivered before GRANT k+1, at most one quantum
#   late, and the run does not fail; MAC aging on virtual time.
#
# The core cases are pure Python and always run; the others need the
# protobuf runtime and the generated schema module (meson passes the
# build directory with --gendir; without it the test runs protoc itself)
# and are skipped without them, like pyqemu-link.
#
# Usage: test_vswitch.py [--gendir <build>] [--protoc <protoc>]
#                        [unittest args]

"""The vSwitch core and the coordinator Ethernet segment (pyqemu U326)."""

import argparse
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SRCDIR = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))
sys.path[:0] = [SRCDIR, os.path.join(SRCDIR, 'python')]

# pylint: disable=wrong-import-position
from pyqemu.link import switch  # noqa: E402  (pure Python)

WAIT = 5.0

# pylint: disable=invalid-name,missing-function-docstring
link = pb = SyncPolicy = None
SKIP_REASON = 'not set up'


def setup(gendir, protoc):
    """Import pyqemu.link and load the schema; return a skip reason."""
    # pylint: disable=import-outside-toplevel
    global link, pb, SyncPolicy  # pylint: disable=global-statement
    try:
        import google.protobuf  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    try:
        import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no qemu.qmp for the pyqemu package: {exc}'
    import pyqemu.link as link_mod
    from pyqemu.sync import SyncPolicy as policy
    if gendir is None:
        protoc = protoc or shutil.which('protoc')
        if protoc is None:
            return 'no --gendir and no protoc'
        gendir = tempfile.mkdtemp(prefix='pyqemu-u326-gen-')
        atexit.register(shutil.rmtree, gendir)
        subprocess.run([protoc, '-I', SRCDIR, f'--python_out={gendir}',
                        os.path.join(SRCDIR, 'pyqemu', 'link',
                                     'link.proto')], check=True)
    link, SyncPolicy = link_mod, policy
    pb = link.load_schema(gendir)
    return None


def needs_link(cls):
    """Run ``cls`` only once the link runtime is set up."""
    orig = cls.setUp

    def setUp(self):
        if link is None:
            self.skipTest(SKIP_REASON)
        orig(self)
    cls.setUp = setUp
    return cls


def wait_for(predicate, timeout=WAIT):
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            return False
        time.sleep(0.002)
    return True


def link_threads():
    return [t for t in threading.enumerate()
            if t.name.startswith('link-') and t.is_alive()]


def mac(n):
    """A locally administered unicast MAC, as QEMU's 52:54:00:..."""
    return bytes([0x52, 0x54, 0, 0, 0, n])


BCAST = b'\xff' * 6
MCAST = bytes([0x01, 0x00, 0x5e, 0, 0, 1])


def frame(dst, src, body=b'', vid=None):
    """An Ethernet frame (60 bytes at least), 802.1Q-tagged with
    ``vid``."""
    tag = b'' if vid is None else b'\x81\x00' + vid.to_bytes(2, 'big')
    data = dst + src + tag + b'\x08\x00' + body
    return data + bytes(max(0, 60 - len(data)))


# --- The P3 core -------------------------------------------------------------

class CoreTest(unittest.TestCase):
    """switch.ForwardingCore alone."""

    def core(self, ports=3, **kwargs):
        core = switch.ForwardingCore(**kwargs)
        for port in range(ports):
            core.add_port(port)
            core.set_port(port, True)
        return core

    def test_learning_flooding(self):
        core = self.core()
        # unknown unicast floods to every other port, never back
        v = core.process(0, frame(mac(2), mac(1)), 10)
        self.assertEqual(v, ('flood', (1, 2)))
        self.assertEqual(core.lookup(mac(1)), 0)
        # the answer is known unicast: one port only
        v = core.process(1, frame(mac(1), mac(2)), 20)
        self.assertEqual(v, ('unicast', (0,)))
        self.assertEqual(core.process(0, frame(mac(2), mac(1)), 30),
                         ('unicast', (1,)))
        # broadcast and multicast flood even from known sources
        self.assertEqual(core.process(0, frame(BCAST, mac(1)), 40),
                         ('flood', (1, 2)))
        self.assertEqual(core.process(2, frame(MCAST, mac(3)), 50),
                         ('flood', (0, 1)))
        # a destination learnt on the ingress port is filtered
        self.assertEqual(core.process(0, frame(mac(1), mac(4)), 60),
                         ('filtered', ()))
        c0 = core.port_counters(0)
        self.assertEqual((c0['rx'], c0['flooded'], c0['unicast'],
                          c0['filtered'], c0['learnt']), (4, 2, 1, 1, 2))
        self.assertEqual(len(core), 4)

    def test_invalid(self):
        core = self.core(max_frame=100)
        for data in (frame(BCAST, BCAST), frame(mac(2), MCAST),
                     bytes(13), frame(mac(2), mac(1)) + bytes(41)):
            self.assertEqual(core.process(0, data, 1), ('invalid', ()))
        self.assertEqual(core.port_counters(0)['dropped_invalid'], 4)
        self.assertEqual(len(core), 0)     # a multicast source never learnt
        # the shortest valid frame is a bare header
        self.assertEqual(core.process(0, frame(mac(2), mac(1))[:14], 1).kind,
                         'flood')
        # a port that is down neither receives nor is an egress
        core.set_port(2, False)
        self.assertEqual(core.process(2, frame(BCAST, mac(3)), 2).kind,
                         'down')
        self.assertEqual(core.port_counters(2)['dropped_down'], 1)
        self.assertEqual(core.process(0, frame(BCAST, mac(1)), 2).egress,
                         (1,))
        # an input-only port (a monitor) is an egress; an output-only
        # one is not
        core.set_port(2, True, sink=False)
        self.assertEqual(core.process(0, frame(BCAST, mac(1)), 3).egress,
                         (1,))

    def test_bounds(self):
        core = self.core(max_entries=2, rate_frames=3, rate_window_ns=100)
        core.process(0, frame(BCAST, mac(1)), 0)
        core.process(1, frame(BCAST, mac(2)), 0)
        # the table is full: a new MAC is not learnt, its traffic floods
        self.assertEqual(core.process(2, frame(BCAST, mac(3)), 0).kind,
                         'flood')
        self.assertIsNone(core.lookup(mac(3)))
        self.assertEqual(core.counters['learn_full'], 1)
        self.assertEqual(core.process(0, frame(mac(3), mac(1)), 1).kind,
                         'flood')
        # rate: 3 frames per 100 ns window per port
        self.assertEqual(core.process(0, frame(BCAST, mac(1)), 2).kind,
                         'flood')
        self.assertEqual(core.process(0, frame(BCAST, mac(1)), 3).kind,
                         'rate')
        self.assertEqual(core.process(1, frame(BCAST, mac(2)), 3).kind,
                         'flood')
        self.assertEqual(core.process(0, frame(BCAST, mac(1)), 100).kind,
                         'flood')
        self.assertEqual(core.port_counters(0)['dropped_rate'], 1)
        with self.assertRaises(ValueError):
            switch.ForwardingCore(max_entries=0)
        with self.assertRaises(ValueError):
            switch.ForwardingCore(rate_frames=0)

    def test_aging_flush_move(self):
        core = self.core(aging_ns=1000)
        core.process(0, frame(BCAST, mac(1)), 0)
        core.process(1, frame(BCAST, mac(2)), 500)
        self.assertEqual(core.process(2, frame(mac(1), mac(3)), 999).kind,
                         'unicast')
        # mac(1) ages at 1000; mac(2) (500) and mac(3) (999) do not
        self.assertEqual(core.process(2, frame(mac(1), mac(3)), 1000).kind,
                         'flood')
        self.assertEqual(core.port_counters(0)['aged'], 1)
        self.assertEqual(core.lookup(mac(2)), 1)
        # the core's time never goes back: an earlier stamp is "now"
        self.assertEqual(core.age(10), 0)
        self.assertEqual(core.age(1500), 1)       # mac(2)
        # a station that moves follows its source port
        core.process(0, frame(BCAST, mac(3)), 1600)
        self.assertEqual(core.lookup(mac(3)), 0)
        self.assertEqual(core.port_counters(0)['moved'], 1)
        # flush: port down (set_port) or explicit
        core.process(1, frame(BCAST, mac(5)), 1600)
        self.assertEqual(core.flush_port(0), 1)
        core.set_port(1, False)
        self.assertEqual(len(core), 0)
        self.assertEqual(core.port_counters(1)['flushed'], 1)


# --- The D50 public spelling -------------------------------------------------

class ExportTest(unittest.TestCase):
    """The U326 spelling exported per D50 (U330)."""

    def test_exports(self):
        # pylint: disable=import-outside-toplevel
        import pyqemu.link as link_mod
        from pyqemu.link import Coordinator, EthSegment
        self.assertIn('EthSegment', link_mod.__all__)
        self.assertIs(link_mod.Coordinator, Coordinator)
        self.assertIs(link_mod.EthSegment, EthSegment)
        self.assertIs(EthSegment,
                      sys.modules['pyqemu.link.coordinator'].EthSegment)
        for name in ('add_segment', 'segment'):
            self.assertTrue(callable(getattr(Coordinator, name)))
        for name in ('attach', 'status', 'mac_table'):
            self.assertTrue(callable(getattr(EthSegment, name)))
        for name in ('ForwardingCore', 'Verdict', 'PORT_COUNTERS'):
            self.assertTrue(hasattr(switch, name))
        for name in ('BRIDGE_CAPS', 'Fault', 'FaultTransport', 'SimBridge',
                     'SimPort', 'Simulator'):
            self.assertNotIn(name, link_mod.__all__)

    def test_switch_peer_export(self):
        # pylint: disable=import-outside-toplevel
        import pyqemu.link as link_mod
        from pyqemu.link import SwitchPeer
        self.assertIn('SwitchPeer', link_mod.__all__)
        self.assertIs(link_mod.SwitchPeer, SwitchPeer)
        self.assertIs(SwitchPeer, switch.SwitchPeer)
        for name in ('ForwardingCore', 'Verdict', 'PORT_COUNTERS'):
            self.assertNotIn(name, link_mod.__all__)

    def test_no_provisional_wording(self):
        # pylint: disable=import-outside-toplevel
        from pyqemu.link import Coordinator, EthSegment, coordinator
        for doc in (switch.__doc__, coordinator.__doc__,
                    Coordinator.add_segment.__doc__,
                    Coordinator.segment.__doc__, EthSegment.__doc__):
            self.assertNotIn('provisional', (doc or '').lower())
            self.assertNotIn('not re-exported', (doc or '').lower())
        self.assertNotIn('not exported', switch.__doc__.lower())


# --- The P2 segment: forward on receipt --------------------------------------

class Station:
    """A stub peer's eth port: records each frame it receives."""

    def __init__(self, name, direction='inout'):
        self.name = name
        self.direction = direction
        self.got = []
        self.cond = threading.Condition()
        self.vclock = None      # lockstep: the receiver's grants

    def on_frame(self, data, vtime_ns):
        with self.cond:
            grants = None if self.vclock is None else self.vclock.grants
            self.got.append((data, vtime_ns, grants))
            self.cond.notify_all()

    def ports(self):
        return [link.Port('eth0', 'eth', self.direction,
                          event=self.on_frame)]

    def wait(self, count, timeout=WAIT):
        with self.cond:
            return self.cond.wait_for(lambda: len(self.got) >= count,
                                      timeout)

    def frames(self):
        with self.cond:
            return [d for d, _, _ in self.got]


class HostClock:
    """An injected host clock (ns)."""

    def __init__(self):
        self.ns = 0
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.ns


@needs_link
class SegmentTest(unittest.TestCase):
    """A segment of three stub peers, forwarding on receipt."""

    policy = None

    def setUp(self):
        sync = None if self.policy is None else SyncPolicy(self.policy)
        self.coord = link.Coordinator(sync=sync)
        self.clock = HostClock()
        self.seg = self.coord.add_segment('lan', aging_ns=1_000_000,
                                          host_clock=self.clock)
        self.links = []
        self.st = {}
        self.peer = {}
        for i, name in enumerate(('a', 'b', 'c')):
            self.assertEqual(self.seg.attach(name, 'eth0'), i)
        for name in ('a', 'b', 'c'):
            self.st[name] = Station(name)
            self.peer[name] = self.start(name)

    def start(self, name):
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        peer = link.PeerLink(p_end, name, self.st[name].ports(),
                             clock=lambda: 4242)
        self.links.append(peer)
        return peer.start(WAIT)

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def port(self, name):
        return self.seg.status()['ports'][ord(name) - ord('a')]

    def settle(self):
        """Every frame sent so far was forwarded: a broadcast from each
        peer reaches the others (one FIFO per source session)."""
        before = {n: len(s.got) for n, s in self.st.items()}
        for i, name in enumerate(('a', 'b', 'c')):
            self.peer[name].stream_send('eth0', frame(BCAST, mac(0x10 + i)))
        for name, station in self.st.items():
            self.assertTrue(station.wait(before[name] + 2))

    def test_learning_unicast_flood(self):
        a, b, c = (self.peer[n] for n in 'abc')
        st = self.seg.status()
        self.assertEqual((st['mode'], st['clock']), ('receipt', 'host'))
        self.assertTrue(all(p['up'] for p in st['ports']))
        # a -> unknown mac(2): flooded to b and c, with a's stamp
        f1 = frame(mac(2), mac(1), b'one')
        a.stream_send('eth0', f1)
        self.assertTrue(self.st['b'].wait(1) and self.st['c'].wait(1))
        self.assertEqual(self.st['b'].got[0][:2], (f1, 4242))
        # b -> mac(1) is known: a only
        f2 = frame(mac(1), mac(2), b'two')
        b.stream_send('eth0', f2)
        self.assertTrue(self.st['a'].wait(1))
        self.assertEqual(self.st['a'].frames(), [f2])
        # c -> mac(2) is known now: b only
        f3 = frame(mac(2), mac(3), b'three')
        c.stream_send('eth0', f3)
        self.assertTrue(self.st['b'].wait(2))
        self.settle()
        self.assertEqual(self.st['c'].frames()[0], f1)
        self.assertNotIn(f2, self.st['c'].frames())
        self.assertNotIn(f3, self.st['a'].frames())
        pa, pb_, pc = self.port('a'), self.port('b'), self.port('c')
        self.assertEqual((pa['rx'], pa['flooded'], pa['learnt']), (2, 2, 2))
        self.assertEqual((pb_['unicast'], pc['unicast']), (1, 1))
        self.assertEqual((pa['tx'], pb_['tx'], pc['tx']), (3, 4, 3))
        self.assertEqual(pb_['tx_bytes'], 4 * 60)
        table = {e['mac']: e['peer'] for e in self.seg.mac_table()}
        self.assertEqual(table[switch.mac_str(mac(1))], 'a')
        self.assertEqual(table[switch.mac_str(mac(3))], 'c')
        self.assertGreater(self.clock.calls, 0)    # host time ages

    def test_v0_tagged(self):
        # 802.1Q frames pass through byte for byte, one learning table
        a, b = self.peer['a'], self.peer['b']
        t10 = frame(mac(2), mac(1), b'vlan10', vid=10)
        t20 = frame(BCAST, mac(1), b'vlan20', vid=20)
        prio = frame(mac(1), mac(2), b'prio', vid=0x2000)  # PCP 1, VID 0
        a.stream_send('eth0', t10)
        a.stream_send('eth0', t20)
        self.assertTrue(self.st['b'].wait(2))
        b.stream_send('eth0', prio)
        self.assertTrue(self.st['a'].wait(1))
        self.settle()
        self.assertEqual(self.st['b'].frames()[:2], [t10, t20])
        self.assertEqual(self.st['a'].frames()[0], prio)
        # mac(1) on VLAN 10 and 20 is one entry; the reply crossed VLANs
        self.assertEqual(sum(e['mac'] == switch.mac_str(mac(1))
                             for e in self.seg.mac_table()), 1)
        self.assertEqual(self.port('b')['unicast'], 1)

    def test_invalid_counted(self):
        a = self.peer['a']
        a.stream_send('eth0', frame(BCAST, MCAST))      # multicast source
        a.stream_send('eth0', bytes(13))                 # runt
        self.settle()
        self.assertEqual(self.port('a')['dropped_invalid'], 2)
        self.assertEqual([len(f) for f in self.st['b'].frames()], [60, 60])
        self.assertFalse(self.coord.session('a').is_down)

    def test_host_aging(self):
        a, c = self.peer['a'], self.peer['c']
        a.stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(self.st['c'].wait(1))
        self.clock.ns = 999_999
        c.stream_send('eth0', frame(mac(1), mac(3)))
        self.assertTrue(self.st['a'].wait(1))
        self.assertEqual(self.port('c')['unicast'], 1)
        # past aging_ns (1 ms of host time): mac(1) aged, flooded again
        self.clock.ns = 1_000_000 + 999_999
        c.stream_send('eth0', frame(mac(1), mac(3), b'again'))
        self.assertTrue(self.st['b'].wait(2))
        self.assertEqual(self.port('a')['aged'], 1)
        self.assertEqual(self.port('c')['flooded'], 1)

    def test_down_reconnect_reset_flush(self):
        a, b = self.peer['a'], self.peer['b']
        a.stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(self.st['b'].wait(1))
        self.assertEqual(len(self.seg.mac_table()), 1)
        # DOWN: a's entries flushed, a's port down (no egress)
        a.close()
        self.assertTrue(wait_for(lambda: self.coord.session('a') is None))
        self.assertEqual(self.seg.mac_table(), [])
        self.assertEqual(self.port('a')['flushed'], 1)
        self.assertFalse(self.port('a')['up'])
        b.stream_send('eth0', frame(mac(1), mac(2)))
        self.assertTrue(self.st['c'].wait(2))
        self.assertEqual(self.port('b')['flooded'], 1)
        # reconnect: a new session of a, its port up with no entry
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        a2 = a.reconnect(p_end)
        self.links.append(a2)
        self.peer['a'] = a2
        self.assertTrue(self.port('a')['up'])
        self.assertEqual(len(self.st['a'].got), 0)
        b.stream_send('eth0', frame(mac(1), mac(2), b'flood'))
        self.assertTrue(self.st['a'].wait(1))
        a2.stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(self.st['b'].wait(2))
        self.assertTrue(wait_for(lambda: len(self.seg.mac_table()) == 2))
        # RESET notice: a's entries flushed, the port stays up
        a2.notify_reset('test')
        self.assertTrue(wait_for(lambda: self.port('a')['flushed'] == 2))
        self.assertTrue(self.port('a')['up'])
        self.assertEqual([e['peer'] for e in self.seg.mac_table()], ['b'])

    def test_backpressure(self):
        a, b, c = (self.peer[n] for n in 'abc')
        sess_c = self.coord.session('c')
        b.stream_send('eth0', frame(BCAST, mac(2)))
        self.assertTrue(self.st['c'].wait(1))
        c.stream_send('eth0', frame(BCAST, mac(3)))      # mac(3) at c
        self.assertTrue(self.st['a'].wait(1) and self.st['b'].wait(1))
        # c's send queue is over max_queue_bytes: each copy for c is
        # dropped and counted (an event never draws an ERROR); b still
        # gets its own copy of a flood
        with sess_c._send_lock:  # pylint: disable=protected-access
            sess_c._backlog += self.coord.max_queue_bytes
        try:
            a.stream_send('eth0', frame(BCAST, mac(1)))       # flood
            a.stream_send('eth0', frame(mac(9), mac(1)))      # unknown
            a.stream_send('eth0', frame(mac(3), mac(1)))      # to c only
            self.assertTrue(self.st['b'].wait(3))
            self.assertTrue(wait_for(
                lambda: self.port('c')['dropped'] == 1))
        finally:
            with sess_c._send_lock:  # pylint: disable=protected-access
                sess_c._backlog -= self.coord.max_queue_bytes
        pc = self.port('c')
        self.assertEqual((pc['dropped_flood'], pc['dropped'], pc['tx']),
                         (2, 1, 1))
        self.assertEqual(sess_c.stats['backpressure'], 3)
        # the lost unicast is the source's drop, as for a relayed event
        self.assertEqual(self.coord.session('a').stats['dropped'], 1)
        self.assertEqual(len(self.st['c'].got), 1)
        self.assertFalse(self.coord.session('a').is_down)
        self.assertFalse(sess_c.is_down)
        a.stream_send('eth0', frame(mac(3), mac(1), b'after'))
        self.assertTrue(self.st['c'].wait(2))

    def test_composition(self):
        with self.assertRaises(ValueError):     # already in a segment
            self.seg.attach('a', 'eth0')
        with self.assertRaises(ValueError):
            self.coord.connect('x', 'eth0', 'a', 'eth0')
        with self.assertRaises(ValueError):     # a is attached
            self.seg.attach('a', 'eth1')
        with self.assertRaises(ValueError):
            self.coord.add_segment('lan')
        other = self.coord.add_segment('lab')
        other.attach('x', 'eth0')
        with self.assertRaises(ValueError):     # one segment per port
            self.seg.attach('x', 'eth0')
        self.assertIs(self.coord.segment('lab'), other)
        # a non-eth port of a segment is never bound
        other.attach('y', 'uart0')
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        y = link.PeerLink(p_end, 'y', [link.Port('uart0', 'uart', 'inout')])
        self.links.append(y)
        y.start(WAIT)
        self.assertEqual(y.bound, {})


@needs_link
class PerformanceSegmentTest(SegmentTest):
    """The same cases under a performance-mode policy: forward on
    receipt, aging on host time."""

    policy = 'performance'

    def test_mode(self):
        st = self.seg.status()
        self.assertEqual((st['mode'], st['clock']), ('receipt', 'host'))
        self.assertEqual(self.coord.time_status()['mode'], 'performance')


# --- The P2 segment in lockstep: D-strict ------------------------------------

class ScriptVClock:
    """
    The virtual-clock hook surface (as test_lockstep.py's FakeVClock)
    over a model that runs a script in each quantum: at a grant the
    model moves to ``script(k, start)``'s instants, which may send
    frames stamped there (the reader thread, before the park, so before
    the WAITING of that quantum), then parks at the new horizon.
    """

    def __init__(self, claim_vtime):
        self.lock = threading.Lock()
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        self.claim = self.horizon = self.vtime = claim_vtime
        self.grants = self.ledger = self.waits = self.parks = 0
        self.wait_vtime = -1
        self.wait_grants = 0
        self.state = 'running'
        self.start = claim_vtime    # the current quantum's start
        self.script = None

    def close(self):
        os.close(self.r)
        os.close(self.w)

    def park(self):
        with self.lock:
            self.vtime = self.horizon
            if (self.vtime, self.grants) != (self.wait_vtime,
                                             self.wait_grants):
                self.waits += 1
            self.wait_vtime, self.wait_grants = self.vtime, self.grants
            self.parks += 1
            self.state = 'waiting'
        os.write(self.w, b'x')

    def at(self, offset):
        """Stand at ``offset`` ns into the current quantum."""
        with self.lock:
            self.vtime = self.start + offset

    def post_grant(self, advance_ns):
        with self.lock:
            self.grants += 1
            self.ledger += advance_ns
            self.start = self.horizon
            self.horizon += advance_ns
            self.state = 'running'
            k = self.grants
        if self.script is not None:
            self.script(k)
        self.park()
        return True

    def snapshot(self):
        with self.lock:
            return {'state': self.state, 'shift': 3,
                    'claim_vtime_ns': self.claim, 'horizon_ns': self.horizon,
                    'ledger_ns': self.ledger, 'grants': self.grants,
                    'wait_vtime_ns': self.wait_vtime,
                    'wait_grants': self.wait_grants, 'waits': self.waits,
                    'parks': self.parks, 'fail_reason': ''}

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


Q = 10_000


@needs_link
class LockstepSegmentTest(unittest.TestCase):
    """D-strict: a segment under a clock_synchronized policy."""

    def setUp(self):
        self.fails = []
        self.coord = link.Coordinator(
            sync=SyncPolicy(quantum_ns=Q, claim_timeout_ms=5000),
            time_limit_ns=0, on_fail=self.fails.append)
        self.clock = HostClock()
        self.seg = None
        self.links = []
        self.vclocks = []
        self.st = {}
        self.peer = {}
        self.vc = {}

    def compose(self, spec, **options):
        """``spec``: (name, claim vtime, direction) in segment order; a
        claim of None is a plain peer that is not a participant (no
        vclock, clock 0).  ``options`` go to the segment."""
        options.setdefault('aging_ns', 2 * Q)
        self.seg = self.coord.add_segment('lan', host_clock=self.clock,
                                          **options)
        for name, claim, _ in spec:
            if claim is not None:
                self.coord.declare(name)
            self.seg.attach(name, 'eth0')
        for name, claim, direction in spec:
            station = Station(name, direction)
            vc = None
            if claim is not None:
                vc = ScriptVClock(claim)
                self.vclocks.append(vc)
                station.vclock = vc
            c_end, p_end = link.socketpair()
            self.coord.attach(c_end)
            peer = link.PeerLink(p_end, name, station.ports(), vclock=vc,
                                 clock=None if vc else lambda: 0)
            self.links.append(peer)
            peer.start(WAIT)
            self.st[name], self.peer[name], self.vc[name] = station, peer, vc

    def script(self, name, plan):
        """``plan``: {grant k: [(offset ns, frame, delay s) or a
        callable, ...]}."""
        peer, vc = self.peer[name], self.vc[name]

        def run(k):
            for step in plan.get(k, ()):
                if callable(step):
                    step()
                    continue
                offset, data, delay = step
                time.sleep(delay)
                vc.at(offset)
                peer.stream_send('eth0', data)
        vc.script = run

    def port(self, name):
        names = [n for n in self.st]
        return self.seg.status()['ports'][names.index(name)]

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        for vc in self.vclocks:
            vc.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def run_to(self, target):
        st = self.coord.run_until(target, timeout=30)
        self.assertIsNone(st['failure'])
        self.assertEqual(self.fails, [])
        return st

    def test_strict_order(self):
        # a and b only send, c only receives.  The bases differ, so the
        # order is by the stamp on the master timeline (vtime - base),
        # not by the raw vtime_ns nor by arrival: in quantum 1 a's frame
        # (offset 7500, raw 9500) arrives first and b's (offset 2500, raw
        # 52500) 0.2 s later, c gets b's first.  In quantum 2 both stand
        # at offset 5000: b's arrives first, the port index (a: 0) wins.
        # c's base is the lowest: the frames are in its future, not late.
        self.compose([('a', 2000, 'out'), ('b', 50_000, 'out'),
                      ('c', 1000, 'in')])
        fa1, fb1 = frame(BCAST, mac(1), b'a1'), frame(BCAST, mac(2), b'b1')
        fa2, fb2 = frame(BCAST, mac(1), b'a2'), frame(BCAST, mac(2), b'b2')
        self.script('a', {1: [(7500, fa1, 0)], 2: [(5000, fa2, 0.2)]})
        self.script('b', {1: [(2500, fb1, 0.2)], 2: [(5000, fb2, 0)]})
        st = self.run_to(3 * Q)
        self.assertEqual(st['rounds'], 3)
        self.assertTrue(self.st['c'].wait(4))
        got = self.st['c'].got
        self.assertEqual([d for d, _, _ in got], [fb1, fa1, fa2, fb2])
        # each copy is rebased onto c's timeline (base 1000 + the
        # master-timeline stamp); delivered before GRANT k+1
        self.assertEqual([v for _, v, _ in got],
                         [1000 + 2500, 1000 + 7500, 1000 + Q + 5000,
                          1000 + Q + 5000])
        self.assertEqual([g for _, _, g in got], [1, 1, 2, 2])
        seg = self.seg.status()
        self.assertEqual((seg['mode'], seg['clock']), ('strict', 'virtual'))
        self.assertEqual(seg['buffered'], 0)
        self.assertEqual(seg['counters']['buffered_max'], 2)
        self.assertEqual(self.clock.calls, 0)       # no host time
        self.assertEqual(seg['ports'][2]['tx'], 4)

    def test_one_quantum_bound(self):
        # every frame stamped in quantum k reaches its receiver at
        # barrier k, before GRANT k+1: at most one quantum late
        # (D46: applied on receipt), and the lockstep run does not fail
        # (CLOCK max_lateness_ns under quantum + tolerance)
        self.compose([('a', 5000, 'inout'), ('b', 5000, 'inout'),
                      ('c', 5000, 'inout')])
        rounds = 6
        self.script('a', {k: [(1, frame(BCAST, mac(1), b'%d' % k), 0)]
                          for k in range(1, rounds + 1)})
        self.script('b', {k: [(Q // 2, frame(mac(1), mac(2), b'%d' % k),
                               0.01)] for k in range(1, rounds + 1)})
        st = self.run_to(rounds * Q)
        self.assertTrue(self.st['a'].wait(rounds))
        self.assertTrue(self.st['c'].wait(rounds))
        for name in ('a', 'b', 'c'):
            for _, _, grants in self.st[name].got:
                self.assertIsNotNone(grants)
        # a's broadcast of quantum k at b and c while they had k grants;
        # b's unicast of quantum k at a (learnt in quantum 1) likewise
        self.assertEqual([g for _, _, g in self.st['c'].got],
                         list(range(1, rounds + 1)))
        self.assertEqual([g for _, _, g in self.st['a'].got],
                         list(range(1, rounds + 1)))
        for name, late in (('a', Q // 2), ('b', Q - 1), ('c', Q - 1)):
            ts = self.peer[name].time_status()
            self.assertEqual(ts['max_lateness_ns'], late, name)
            self.assertLessEqual(ts['max_lateness_ns'], Q)
        self.assertEqual(self.seg.status()['ports'][1]['unicast'], rounds)
        # the run goes on: one more round, still no failure
        self.run_to((rounds + 1) * Q)
        self.assertLessEqual(
            self.coord.time_status()['max_lateness_ns'], Q)

    def test_higher_base_receiver(self):
        # the receiver's base is far above the sender's: the rebased
        # copies are late by less than a quantum and the run goes on
        self.compose([('a', 2000, 'out'), ('c', 90_000, 'in')])
        self.script('a', {1: [(100, frame(BCAST, mac(1), b'1'), 0)],
                          2: [(9000, frame(BCAST, mac(1), b'2'), 0)]})
        self.run_to(3 * Q)
        self.assertTrue(self.st['c'].wait(2))
        self.assertEqual([(v, g) for _, v, g in self.st['c'].got],
                         [(90_000 + 100, 1), (90_000 + Q + 9000, 2)])
        ts = self.peer['c'].time_status()
        self.assertEqual((ts['events_late'], ts['max_lateness_ns']),
                         (2, Q - 100))
        self.assertLessEqual(self.coord.time_status()['max_lateness_ns'], Q)

    def test_stamp_clamp(self):
        # a far-future stamp is clamped to the granted quantum: it can
        # neither stop aging nor pin the rate windows (2 frames per
        # quantum here; b sends one per quantum)
        self.compose([('a', 5000, 'inout'), ('b', 5000, 'inout'),
                      ('c', 5000, 'inout')], rate_frames=2,
                     rate_window_ns=Q)
        self.script('a', {1: [(1 << 62, frame(BCAST, mac(1), b'a'), 0)]})
        self.script('b', {k: [(100, frame(BCAST, mac(2), b'%d' % k), 0)]
                          for k in range(1, 6)})
        self.run_to(5 * Q)
        self.assertTrue(self.st['c'].wait(6))
        got = self.st['c'].got
        self.assertEqual(len(got), 6)
        # clamped to the master time at the end of quantum 1
        self.assertIn((frame(BCAST, mac(1), b'a'), 5000 + Q, 1), got)
        self.assertEqual(self.port('b')['dropped_rate'], 0)
        self.assertEqual(self.port('a')['aged'], 1)
        self.assertEqual([e['mac'] for e in self.seg.mac_table()],
                         [switch.mac_str(mac(2))])

    def test_fair_share(self):
        # 6 frames for 3 ports: each port holds 2 at most, so a port
        # flooding the quantum loses its own excess, not b's frame
        self.compose([('a', 5000, 'out'), ('b', 5000, 'out'),
                      ('c', 5000, 'in')], max_buffer_frames=6)
        self.script('a', {1: [(100 * i, frame(BCAST, mac(1), b'%d' % i), 0)
                              for i in range(1, 6)]})
        self.script('b', {1: [(50, frame(BCAST, mac(2), b'b'), 0.05)]})
        self.run_to(Q)
        self.assertTrue(self.st['c'].wait(3))
        self.assertEqual(self.st['c'].frames(),
                         [frame(BCAST, mac(2), b'b'),
                          frame(BCAST, mac(1), b'1'),
                          frame(BCAST, mac(1), b'2')])
        st = self.seg.status()
        self.assertEqual(st['counters']['dropped_buffer'], 3)
        self.assertEqual((self.port('a')['dropped_buffer'],
                          self.port('b')['dropped_buffer']), (3, 0))
        self.assertEqual(self.coord.session('a').stats['dropped'], 3)

    def test_held_non_participant(self):
        # x is not a participant: its frames get the master time of the
        # last barrier.  One sent while the run is held waits for the
        # next run_until and goes out before its GRANT; one sent in
        # quantum 2 (stamp Q) goes before a's (Q + 100), which arrived
        # first.  x has no base: its copy carries the stamp itself.
        self.compose([('a', 5000, 'inout'), ('c', 5000, 'in'),
                      ('x', None, 'inout')])
        x1, x2 = frame(BCAST, mac(9), b'x1'), frame(BCAST, mac(9), b'x2')
        a2 = frame(BCAST, mac(1), b'a2')
        self.script('a', {2: [(100, a2, 0),
                              lambda: time.sleep(0.1),
                              lambda: self.peer['x'].stream_send('eth0', x2),
                              lambda: time.sleep(0.1)]})
        self.run_to(Q)
        self.peer['x'].stream_send('eth0', x1)
        self.assertTrue(wait_for(lambda: self.seg.status()['buffered'] == 1))
        time.sleep(0.05)
        self.assertEqual(self.st['c'].got, [])
        self.run_to(2 * Q)
        self.assertTrue(self.st['c'].wait(3))
        self.assertEqual(self.st['c'].got,
                         [(x1, 5000 + Q, 1), (x2, 5000 + Q, 2),
                          (a2, 5000 + Q + 100, 2)])
        self.assertTrue(self.st['x'].wait(1))
        self.assertEqual(self.st['x'].got, [(a2, Q + 100, None)])

    def test_final_barrier_status(self):
        # run_until returns once the last barrier's frames are sent,
        # even when that flush is slow
        self.compose([('a', 5000, 'inout'), ('c', 5000, 'inout')])
        self.script('a', {1: [(100, frame(BCAST, mac(1)), 0)]})
        flush = self.seg._flush  # pylint: disable=protected-access

        def slow_flush(barrier_ns):
            time.sleep(0.2)
            flush(barrier_ns)
        with mock.patch.object(self.seg, '_flush', slow_flush):
            self.run_to(Q)
        st = self.seg.status()
        self.assertEqual((st['buffered'], st['counters']['flushes']), (0, 1))
        self.assertEqual((self.port('a')['rx'], self.port('c')['tx']),
                         (1, 1))
        self.assertEqual(len(self.seg.mac_table()), 1)

    def _held_frame(self):
        self.compose([('a', 5000, 'inout'), ('c', 5000, 'inout'),
                      ('x', None, 'inout')])
        self.run_to(Q)
        self.peer['x'].stream_send('eth0', frame(BCAST, mac(9)))
        self.assertTrue(wait_for(lambda: self.seg.status()['buffered'] == 1))

    def _discarded(self, count=1):
        st = self.seg.status()
        self.assertEqual((st['buffered'], st['counters']['discarded']),
                         (0, count))
        # pylint: disable-next=protected-access
        self.assertEqual(self.seg._buffer, [])  # no session kept alive
        self.assertEqual(self.st['c'].got, [])

    def test_discard_on_close(self):
        self._held_frame()
        sess_x = self.coord.session('x')
        self.coord.close()
        self._discarded()
        # a frame its reader still hands over after the close (as when
        # it was read before the session closed) is not held again
        env = pb.Envelope(vtime_ns=0)
        # pylint: disable-next=protected-access
        self.seg._ingress(sess_x, 2, env, frame(BCAST, mac(9), b'late'))
        self._discarded(2)

    def test_discard_on_fail(self):
        self._held_frame()
        self.peer['a'].close()      # a participant DOWN fails the run
        self.assertTrue(wait_for(lambda: self.fails))
        self._discarded()
        # x is no participant and stays attached: its next frame
        # reaches the segment and is dropped, not held
        sess_x = self.coord.session('x')
        self.peer['x'].stream_send('eth0', frame(BCAST, mac(9), b'late'))
        self.assertTrue(wait_for(
            lambda: self.seg.status()['counters']['discarded'] == 2))
        self._discarded(2)
        self.assertEqual(sess_x.stats['dropped'], 1)
        with self.assertRaises(link.LockstepError):
            self.coord.run_until(2 * Q, timeout=5)

    def test_virtual_aging(self):
        # aging_ns = 2 quanta of virtual time; the host clock is never
        # read, however far it moves
        self.compose([('a', 5000, 'inout'), ('b', 5000, 'inout'),
                      ('c', 5000, 'inout')])
        self.clock.ns = 10 ** 18
        self.script('a', {1: [(100, frame(BCAST, mac(1)), 0)]})
        self.script('c', {2: [(100, frame(mac(1), mac(3), b'u'), 0)],
                          6: [(100, frame(mac(1), mac(3), b'f'), 0)]})
        self.run_to(6 * Q)
        self.assertTrue(self.st['b'].wait(2))
        bodies = [d[14:15] for d in self.st['b'].frames()]
        # b saw a's broadcast and c's frame of quantum 6 (flooded:
        # mac(1) learnt at 100 ns aged at 20100 ns), not quantum 2's
        self.assertEqual(bodies, [b'\0', b'f'])
        ports = self.seg.status()['ports']
        self.assertEqual((ports[2]['unicast'], ports[2]['flooded']), (1, 1))
        self.assertEqual(ports[0]['aged'], 1)
        self.assertEqual(self.clock.calls, 0)
        self.assertEqual([e['last_seen_ns'] for e in self.seg.mac_table()],
                         [5 * Q + 100])


def main():
    global SKIP_REASON  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    args, rest = parser.parse_known_args()
    reason = setup(args.gendir, args.protoc)
    if reason:
        SKIP_REASON = reason
        print(f'SKIP (link cases): {reason}', file=sys.stderr)
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
