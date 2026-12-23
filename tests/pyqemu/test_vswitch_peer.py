#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The vSwitch as a link peer (P1 of D47, pyqemu U327):
# pyqemu.link.switch.SwitchPeer, a PeerLink with N "eth" ports over the
# P3 forwarding core, each switch port linked point-to-point by
# Coordinator.connect to one stub peer's "eth" port (as test_link.py's
# test_can_eth links two stub peers):
#
# - learning, known unicast versus flooding, filtering, the MAC table;
# - each copy keeps the originator's vtime_ns (D48: stream_send's
#   vtime_ns), never the switch's own clock;
# - 802.1Q frames pass through byte for byte with one table (V0);
# - invalid frames counted, MAC aging and the rate bound on (an
#   injected) host time;
# - a failed copy counted, an unexpected forwarding error contained in
#   the handler; teardown: the switch's DOWN takes every port down and
#   flushes the table, the stations stay up;
# - "in"/"out" switch ports: an out-only port is an egress; a known
#   unicast to a MAC learnt on an in-only port is a plain drop (no
#   warning, no error), as the coordinator medium counts it;
# - advisory only: no time.lockstep offered (also not through caps), no
#   vclock accepted; status "up" only while the session is;
# - partner lifecycle (D57, U334): the coordinator's per-port RESET
#   notice of a station's DOWN, reconnect or RESET flushes that switch
#   port's entries only (unicast becomes flood until relearnt); none at
#   a first attach, none for a segment port or an unrelated port.
#
# The cases need the protobuf runtime and the generated schema module
# (meson passes the build directory with --gendir; without it the test
# runs protoc itself) and are skipped without them, like pyqemu-link.
#
# Usage: test_vswitch_peer.py [--gendir <build>] [--protoc <protoc>]
#                             [unittest args]

"""The vSwitch switch peer, P1 (pyqemu U327)."""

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

WAIT = 5.0
SWITCH_CLOCK = 9999

# pylint: disable=invalid-name,missing-function-docstring
link = switch = None
SKIP_REASON = 'not set up'


def setup(gendir, protoc):
    """Import pyqemu.link and load the schema; return a skip reason."""
    # pylint: disable=import-outside-toplevel
    global link, switch  # pylint: disable=global-statement
    try:
        import google.protobuf  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no protobuf runtime: {exc}'
    try:
        import qemu.qmp  # noqa: F401  pylint: disable=unused-import
    except ImportError as exc:
        return f'no qemu.qmp for the pyqemu package: {exc}'
    import pyqemu.link as link_mod
    from pyqemu.link import switch as switch_mod
    if gendir is None:
        protoc = protoc or shutil.which('protoc')
        if protoc is None:
            return 'no --gendir and no protoc'
        gendir = tempfile.mkdtemp(prefix='pyqemu-u327-gen-')
        atexit.register(shutil.rmtree, gendir)
        subprocess.run([protoc, '-I', SRCDIR, f'--python_out={gendir}',
                        os.path.join(SRCDIR, 'pyqemu', 'link',
                                     'link.proto')], check=True)
    link, switch = link_mod, switch_mod
    link.load_schema(gendir)
    return None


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


class Station:
    """A stub peer's eth port: records each frame it receives."""

    def __init__(self, name, direction='inout'):
        self.name = name
        self.direction = direction
        self.got = []
        self.cond = threading.Condition()

    def on_frame(self, data, vtime_ns):
        with self.cond:
            self.got.append((data, vtime_ns))
            self.cond.notify_all()

    def wait(self, count, timeout=WAIT):
        with self.cond:
            return self.cond.wait_for(lambda: len(self.got) >= count,
                                      timeout)

    def frames(self):
        with self.cond:
            return [d for d, _ in self.got]


class HostClock:
    """An injected host clock (ns)."""

    def __init__(self):
        self.ns = 0
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.ns


NAMES = ('a', 'b', 'c')


class SwitchPeerTest(unittest.TestCase):
    """A switch peer with three ports p0..p2, each linked to the eth0 of
    stub peer a, b, c; no policy (advisory)."""

    def setUp(self):
        if link is None:
            self.skipTest(SKIP_REASON)
        self.coord = link.Coordinator()
        self.clock = HostClock()
        self.links = []
        self.downs = []
        for i, name in enumerate(NAMES):
            self.coord.connect(name, 'eth0', 'sw', f'p{i}')
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        self.sw = switch.SwitchPeer(
            p_end, 'sw', [f'p{i}' for i in range(3)], aging_ns=1_000_000,
            host_clock=self.clock, clock=lambda: SWITCH_CLOCK,
            on_down=self.downs.append)
        self.sw.start(WAIT)
        self.st = {}
        self.peer = {}
        for i, name in enumerate(NAMES):
            self.st[name] = Station(name)
            self.peer[name] = self.start(name, 1000 * (i + 1))

    def start(self, name, stamp):
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        station = self.st[name]
        peer = link.PeerLink(
            p_end, name,
            [link.Port('eth0', 'eth', station.direction,
                       event=station.on_frame)],
            clock=lambda: stamp)
        self.links.append(peer)
        return peer.start(WAIT)

    def tearDown(self):
        if link is None:
            return
        self.coord.close()
        self.sw.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def port(self, index):
        return self.sw.status()['ports'][index]

    def settle(self):
        """Every frame sent so far was forwarded: a broadcast from each
        station reaches the others (one FIFO per session and leg)."""
        before = {n: len(s.got) for n, s in self.st.items()}
        for i, name in enumerate(NAMES):
            self.peer[name].stream_send('eth0', frame(BCAST, mac(0x10 + i)))
        for name, station in self.st.items():
            self.assertTrue(station.wait(before[name] + 2))

    def test_learning_unicast_flood(self):
        a, b, c = (self.peer[n] for n in NAMES)
        st = self.sw.status()
        self.assertEqual((st['mode'], st['clock'], st['lockstep'], st['up']),
                         ('receipt', 'host', False, True))
        self.assertTrue(all(p['up'] for p in st['ports']))
        # the stations' first attach (after the switch's) sent no
        # partner notice (D57: only DOWN, reconnect and RESET do)
        self.assertEqual([(p['resets'], p['reset_reason'])
                          for p in st['ports']], [(0, None)] * 3)
        self.assertEqual(self.sw.link.stats['reset'], 0)
        self.assertNotIn('reset_sent', self.coord.stats)
        # the switch is a plain peer on the wire: its ports are bound eth
        # ports, no lockstep offered
        self.assertEqual(sorted(self.sw.link.bound), ['p0', 'p1', 'p2'])
        self.assertNotIn('time.lockstep', self.sw.link.caps)
        # a -> unknown mac(2): flooded to b and c with a's stamp
        f1 = frame(mac(2), mac(1), b'one')
        a.stream_send('eth0', f1)
        self.assertTrue(self.st['b'].wait(1) and self.st['c'].wait(1))
        self.assertEqual(self.st['b'].got[0], (f1, 1000))
        self.assertEqual(self.st['c'].got[0], (f1, 1000))
        # b -> mac(1) is known: a only, with b's stamp
        f2 = frame(mac(1), mac(2), b'two')
        b.stream_send('eth0', f2)
        self.assertTrue(self.st['a'].wait(1))
        self.assertEqual(self.st['a'].got, [(f2, 2000)])
        # c -> mac(2) is known now: b only
        f3 = frame(mac(2), mac(3), b'three')
        c.stream_send('eth0', f3)
        self.assertTrue(self.st['b'].wait(2))
        self.assertEqual(self.st['b'].got[1], (f3, 3000))
        self.settle()
        self.assertNotIn(f2, self.st['c'].frames())
        self.assertNotIn(f3, self.st['a'].frames())
        # no copy ever carries the switch's own clock
        for station in self.st.values():
            self.assertNotIn(SWITCH_CLOCK, [t for _, t in station.got])
        # a copy's tx is counted after its send returns: the station may
        # see the frame first
        self.assertTrue(wait_for(lambda: tuple(
            self.port(i)['tx'] for i in range(3)) == (3, 4, 3)))
        p0, p1, p2 = (self.port(i) for i in range(3))
        self.assertEqual((p0['rx'], p0['flooded'], p0['learnt']), (2, 2, 2))
        self.assertEqual((p1['unicast'], p2['unicast']), (1, 1))
        self.assertEqual((p0['tx'], p1['tx'], p2['tx']), (3, 4, 3))
        self.assertEqual(p1['tx_bytes'], 4 * 60)
        table = {e['mac']: e['port'] for e in self.sw.mac_table()}
        self.assertEqual(table[switch.mac_str(mac(1))], 'p0')
        self.assertEqual(table[switch.mac_str(mac(2))], 'p1')
        self.assertEqual(table[switch.mac_str(mac(3))], 'p2')
        self.assertEqual(self.sw.status()['entries'], 6)
        self.assertGreater(self.clock.calls, 0)     # host time ages
        self.assertEqual(self.sw.status()['counters'],
                         {'errors': 0, 'learn_full': 0})

    def test_originator_stamp(self):
        # an explicit originator stamp (a queued frame, D48) is what the
        # receivers see, also at the uint64 edge and for 0 (unclocked)
        a = self.peer['a']
        for stamp in (123_456_789, (1 << 64) - 1, 0):
            a.stream_send('eth0', frame(BCAST, mac(1)), vtime_ns=stamp)
        self.assertTrue(self.st['b'].wait(3) and self.st['c'].wait(3))
        for name in ('b', 'c'):
            self.assertEqual([t for _, t in self.st[name].got],
                             [123_456_789, (1 << 64) - 1, 0])

    def test_v0_tagged(self):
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
        self.assertNotIn(prio, self.st['c'].frames())
        self.assertEqual(sum(e['mac'] == switch.mac_str(mac(1))
                             for e in self.sw.mac_table()), 1)
        self.assertEqual(self.port(1)['unicast'], 1)

    def test_invalid_counted(self):
        a = self.peer['a']
        a.stream_send('eth0', frame(BCAST, MCAST))      # multicast source
        a.stream_send('eth0', bytes(13))                 # runt
        self.settle()
        self.assertEqual(self.port(0)['dropped_invalid'], 2)
        self.assertEqual([len(f) for f in self.st['b'].frames()], [60, 60])
        self.assertFalse(self.sw.is_down)
        self.assertFalse(self.coord.session('sw').is_down)

    def test_host_aging(self):
        a, c = self.peer['a'], self.peer['c']
        a.stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(self.st['c'].wait(1))
        self.clock.ns = 999_999
        c.stream_send('eth0', frame(mac(1), mac(3)))
        self.assertTrue(self.st['a'].wait(1))
        self.assertEqual(self.port(2)['unicast'], 1)
        # past aging_ns (1 ms of host time): mac(1) aged, flooded again
        self.clock.ns = 1_000_000 + 999_999
        c.stream_send('eth0', frame(mac(1), mac(3), b'again'))
        self.assertTrue(self.st['b'].wait(2))
        self.assertEqual(self.port(0)['aged'], 1)
        self.assertEqual(self.port(2)['flooded'], 1)
        self.assertEqual(self.sw.mac_table()[-1]['last_seen_ns'],
                         1_999_999)

    def test_rate_bound(self):
        # a second switch's options reach its core: 2 frames per window
        self.sw.close()
        coord = self.coord
        for i, name in enumerate(('x', 'y')):
            coord.connect(name, 'eth0', 'sw2', f'q{i}')
        c_end, p_end = link.socketpair()
        coord.attach(c_end)
        sw2 = switch.SwitchPeer(p_end, 'sw2', ['q0', 'q1'], rate_frames=2,
                                rate_window_ns=1000, host_clock=self.clock)
        self.links.append(sw2.link)
        sw2.start(WAIT)
        for name in ('x', 'y'):
            self.st[name] = Station(name)
            self.peer[name] = self.start(name, 7)
        for n in range(3):
            self.peer['x'].stream_send('eth0',
                                       frame(BCAST, mac(1), bytes([n])))
        self.assertTrue(wait_for(
            lambda: sw2.status()['ports'][0]['rx'] == 3))
        self.assertTrue(self.st['y'].wait(2))
        self.assertEqual(sw2.status()['ports'][0]['dropped_rate'], 1)
        self.clock.ns += 1000
        self.peer['x'].stream_send('eth0', frame(BCAST, mac(1), b'\x09'))
        self.assertTrue(self.st['y'].wait(3))
        # two switches in one process do not share state
        self.assertEqual(self.sw.status()['ports'][0]['rx'], 0)
        self.assertEqual(len(self.sw.mac_table()), 0)

    def test_failed_copy_and_error(self):
        a = self.peer['a']
        a.stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(self.st['b'].wait(1) and self.st['c'].wait(1))
        real = self.sw.link.stream_send
        calls = []

        def flaky(port, data, vtime_ns=None):
            calls.append((port, vtime_ns))
            if port == 'p2':
                raise link.LinkDown('test: copy lost')
            return real(port, data, vtime_ns)
        with mock.patch.object(self.sw.link, 'stream_send', flaky):
            self.peer['b'].stream_send('eth0', frame(BCAST, mac(2)))
            self.assertTrue(self.st['a'].wait(1))
            self.peer['b'].stream_send('eth0', frame(mac(1), mac(2), b'u'))
            self.assertTrue(self.st['a'].wait(2))
        # the flood copy for p2 was lost and counted; the unicast went to
        # a; the forwarded stamp is b's
        self.assertEqual(calls, [('p0', 2000), ('p2', 2000), ('p0', 2000)])
        p2 = self.port(2)
        self.assertEqual((p2['dropped_flood'], p2['dropped'], p2['tx']),
                         (1, 0, 1))
        # an unexpected error is contained in the handler: logged and
        # counted, the switch and its session stay up and forward on
        with mock.patch.object(self.sw.link, 'stream_send',
                               side_effect=RuntimeError('bug')), \
                self.assertLogs('pyqemu.link.switch', 'ERROR'):
            self.peer['c'].stream_send('eth0', frame(BCAST, mac(3)))
            self.assertTrue(wait_for(
                lambda: self.sw.status()['counters']['errors'] == 1))
        self.assertFalse(self.sw.is_down)
        self.assertEqual(self.sw.link.stats['dropped'], 0)
        self.peer['c'].stream_send('eth0', frame(mac(1), mac(3), b'ok'))
        self.assertTrue(self.st['a'].wait(3))
        self.assertEqual(self.st['a'].frames()[-1][14:16], b'ok')

    def test_later_copy_raises(self):
        # an unexpected error on a later copy of a flood: the copy
        # already sent stays counted (tx on p0), the frame counts one
        # error, nothing escapes the handler
        real = self.sw.link.stream_send

        def later(port, data, vtime_ns=None):
            if port == 'p2':
                raise RuntimeError('bug on p2')
            return real(port, data, vtime_ns)
        with mock.patch.object(self.sw.link, 'stream_send', later), \
                self.assertLogs('pyqemu.link.switch', 'ERROR'):
            self.peer['b'].stream_send('eth0', frame(BCAST, mac(2)))
            self.assertTrue(self.st['a'].wait(1))
            self.assertTrue(wait_for(
                lambda: self.sw.status()['counters']['errors'] == 1))
        p0, p2 = self.port(0), self.port(2)
        self.assertEqual((p0['tx'], p0['tx_bytes']), (1, 60))
        self.assertEqual((p2['tx'], p2['dropped_flood']), (0, 0))
        self.assertEqual(self.sw.link.stats['dropped'], 0)
        self.assertFalse(self.sw.is_down)

    def learn_all(self):
        """mac(1) on p0, mac(2) on p1, mac(3) on p2."""
        for i, name in enumerate(NAMES):
            self.peer[name].stream_send('eth0', frame(BCAST, mac(i + 1)))
        self.assertTrue(wait_for(lambda: len(self.sw.mac_table()) == 3))
        self.assertTrue(all(self.st[n].wait(2) for n in NAMES))

    def table(self):
        return {e['mac']: e['port'] for e in self.sw.mac_table()}

    def unicast_to_a(self, body):
        """b -> mac(1), once the switch processed it: p1's (unicast,
        flooded) counts (unicast to a when mac(1) is known, flooded to a
        and c otherwise)."""
        rx = self.port(1)['rx']
        self.peer['b'].stream_send('eth0', frame(mac(1), mac(2), body))
        self.assertTrue(wait_for(lambda: self.port(1)['rx'] == rx + 1))
        p1 = self.port(1)
        return p1['unicast'], p1['flooded']

    def test_partner_down(self):
        # D57/U334: station a goes DOWN; the coordinator's RESET notice
        # flushes p0's entries only, p0 stays up
        self.learn_all()
        self.assertEqual(self.unicast_to_a(b'1'), (1, 1))  # known: unicast
        self.peer['a'].close('a stops')
        self.assertTrue(wait_for(lambda: self.port(0)['resets'] == 1))
        p0 = self.port(0)
        self.assertEqual((p0['flushed'], p0['up']), (1, True))
        self.assertTrue(p0['reset_reason'].startswith(
            'partner a/eth0 down: '), p0['reset_reason'])
        self.assertEqual(self.table(), {switch.mac_str(mac(2)): 'p1',
                                        switch.mac_str(mac(3)): 'p2'})
        self.assertEqual((self.port(1)['resets'], self.port(2)['resets']),
                         (0, 0))
        # b -> mac(1) floods now (to c; a's copy dies at the coordinator)
        self.assertEqual(self.unicast_to_a(b'2'), (1, 2))
        self.assertEqual(self.coord.stats['reset_sent'], 1)
        self.assertEqual(self.sw.link.stats['dropped'], 0)
        # the owner's flush_port still works
        self.peer['b'].stream_send('eth0', frame(BCAST, mac(2), b'again'))
        self.assertTrue(self.st['c'].wait(4))
        self.assertEqual(self.sw.flush_port('p1'), 1)
        self.assertEqual(self.port(1)['flushed'], 1)
        with self.assertRaises(ValueError):
            self.sw.flush_port('nope')

    def test_recipient_port_id(self):
        # the notice carries the recipient's bound id, not the sender's:
        # b's eth0 is id 1 at b, its partner p1 is id 2 at the switch
        # (and p0, the switch's id 1, must not be touched)
        self.assertEqual(self.peer['b'].bound, {'eth0': 1})
        self.assertEqual(self.sw.link.bound['p1'], 2)
        self.assertEqual(self.sw.link.bound['p0'], 1)
        self.learn_all()
        got = []
        # pylint: disable-next=protected-access
        real = self.sw.link._reset_notice

        def spy(env):
            got.append((env.port, env.reset.reason))
            real(env)
        with mock.patch.object(self.sw.link, '_reset_notice', spy):
            self.peer['b'].notify_reset('b reset')
            self.assertTrue(wait_for(lambda: self.port(1)['resets'] == 1))
            self.peer['c'].close('c stops')
            self.assertTrue(wait_for(lambda: self.port(2)['resets'] == 1))
        self.assertEqual(got[0], (2, 'partner b/eth0 reset: b reset'))
        self.assertEqual(got[1][0], 3)
        self.assertTrue(got[1][1].startswith('partner c/eth0 down: '))
        self.assertEqual([self.port(i)['resets'] for i in range(3)],
                         [0, 1, 1])
        self.assertEqual([self.port(i)['flushed'] for i in range(3)],
                         [0, 1, 1])
        self.assertEqual(self.table(), {switch.mac_str(mac(1)): 'p0'})
        # a's frames still go unicast to a
        self.assertEqual(self.unicast_to_a(b'u'), (1, 1))

    def test_partner_reconnect(self):
        # the reconnect notice flushes p0 by itself: with a's DOWN notice
        # suppressed, the old session's entry survives a's DOWN and goes
        # at the new session's bind
        self.learn_all()
        # pylint: disable-next=protected-access
        real = self.coord._partner_notices

        def no_down(sess, event, detail):
            return [] if event == 'down' else real(sess, event, detail)
        with mock.patch.object(self.coord, '_partner_notices', no_down):
            self.peer['a'].close('a stops')
            self.assertTrue(wait_for(
                lambda: self.coord.session('a') is None))
        self.assertEqual(self.port(0)['resets'], 0)
        self.assertIn(switch.mac_str(mac(1)), self.table())
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        a2 = self.peer['a'].reconnect(p_end)
        self.links.append(a2)
        self.assertTrue(wait_for(lambda: self.port(0)['resets'] == 1))
        self.assertEqual(self.port(0)['reset_reason'],
                         f'partner a/eth0 reconnect: new session '
                         f'{a2.session_id}')
        self.assertEqual(self.table(), {switch.mac_str(mac(2)): 'p1',
                                        switch.mac_str(mac(3)): 'p2'})
        # the new session's frames are learnt again; unicast resumes
        a2.stream_send('eth0', frame(BCAST, mac(1), b'back'))
        self.assertTrue(wait_for(
            lambda: self.table().get(switch.mac_str(mac(1))) == 'p0'))
        self.peer['b'].stream_send('eth0', frame(mac(1), mac(2), b'u'))
        self.assertTrue(wait_for(lambda: self.port(1)['unicast'] == 1))
        # with the DOWN notice as well: a reconnect is two notices
        a2.close('again')
        self.assertTrue(wait_for(lambda: self.port(0)['resets'] == 2))
        self.assertTrue(wait_for(lambda: self.coord.session('a') is None))
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        self.links.append(a2.reconnect(p_end))
        self.assertTrue(wait_for(lambda: self.port(0)['resets'] == 3))
        self.assertEqual((self.port(1)['resets'], self.port(2)['resets']),
                         (0, 0))
        self.assertFalse(self.sw.is_down)

    def test_partner_reset_notice(self):
        self.learn_all()
        self.peer['a'].notify_reset('guest reboot')
        self.assertTrue(wait_for(lambda: self.port(0)['resets'] == 1))
        p0 = self.port(0)
        self.assertEqual((p0['flushed'], p0['up'], p0['reset_reason']),
                         (1, True, 'partner a/eth0 reset: guest reboot'))
        self.assertEqual(self.table(), {switch.mac_str(mac(2)): 'p1',
                                        switch.mac_str(mac(3)): 'p2'})
        # b -> mac(1) floods (a and c), until a speaks again
        self.assertEqual(self.unicast_to_a(b'1'), (0, 2))
        self.assertTrue(self.st['a'].wait(3))
        self.peer['a'].stream_send('eth0', frame(BCAST, mac(1), b'hi'))
        self.assertTrue(wait_for(
            lambda: self.table().get(switch.mac_str(mac(1))) == 'p0'))
        self.assertEqual(self.unicast_to_a(b'2'), (1, 2))
        self.assertEqual([self.port(i)['resets'] for i in range(3)],
                         [1, 0, 0])
        self.assertFalse(self.peer['a'].is_down)
        self.assertEqual(self.sw.status()['counters']['errors'], 0)

    def test_teardown(self):
        self.peer['a'].stream_send('eth0', frame(BCAST, mac(1)))
        self.peer['b'].stream_send('eth0', frame(BCAST, mac(2)))
        self.assertTrue(self.st['c'].wait(2))
        self.assertEqual(len(self.sw.mac_table()), 2)
        self.sw.close('test teardown')
        self.assertTrue(self.sw.is_down)
        st = self.sw.status()
        self.assertFalse(st['up'])
        self.assertEqual(st['entries'], 0)
        self.assertEqual(self.sw.mac_table(), [])
        self.assertFalse(any(p['up'] for p in st['ports']))
        self.assertEqual(sum(p['flushed'] for p in st['ports']), 2)
        self.assertEqual(self.downs, ['test teardown'])
        # the stations stay up; their frames now die at the coordinator
        self.assertTrue(wait_for(lambda: self.coord.session('sw') is None))
        self.peer['a'].stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(wait_for(
            lambda: self.coord.session('a').stats['dropped'] == 1))
        self.assertFalse(any(self.peer[n].is_down for n in NAMES))
        self.assertEqual(self.sw.status()['ports'][0]['rx'], 1)

    def test_bye(self):
        self.peer['a'].stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(self.st['b'].wait(1))
        self.sw.bye('test bye')
        self.assertTrue(self.sw.is_down)
        st = self.sw.status()
        self.assertFalse(st['up'])
        self.assertEqual(st['entries'], 0)
        self.assertFalse(any(p['up'] for p in st['ports']))
        # on_down ran once with the session's reason; which side is seen
        # first (the BYE sent here, or the coordinator closing the
        # transport: 'end of stream') is a race, so the text is not
        # checked
        self.assertEqual(len(self.downs), 1)
        self.assertTrue(self.downs[0])
        self.assertEqual(self.downs[0], self.sw.link.down_reason)
        # the coordinator saw the BYE: the switch session is gone, the
        # stations stay up
        self.assertTrue(wait_for(lambda: self.coord.session('sw') is None))
        self.assertFalse(any(self.peer[n].is_down for n in NAMES))

    def test_unstarted_status(self):
        c_end, p_end = link.socketpair()
        try:
            sw = switch.SwitchPeer(p_end, 'z', ['p0', ('p1', 'in')])
            st = sw.status()
            self.assertFalse(st['up'])
            self.assertFalse(any(p['up'] for p in st['ports']))
            self.assertEqual([p['direction'] for p in st['ports']],
                             ['inout', 'in'])
        finally:
            c_end.close()
            p_end.close()
        # and a started one is up
        self.assertTrue(self.sw.status()['up'])

    def test_constructor(self):
        c_end, p_end = link.socketpair()
        try:
            for kwargs in ({'vclock': object()},
                           {'before_waiting': lambda: None},
                           {'host_clock': 5},
                           {'on_down': 'not callable'}):
                with self.assertRaises(TypeError):
                    switch.SwitchPeer(p_end, 'z', ['p0'], **kwargs)
            # advisory only: no lockstep offer through caps either
            with self.assertRaises(ValueError):
                switch.SwitchPeer(p_end, 'z', ['p0'],
                                  caps=dict(link.wire.CAPS,
                                            **link.wire.TIME_CAPS))
            sw = switch.SwitchPeer(p_end, 'z', ['p0'],
                                   caps=dict(link.wire.CAPS))
            self.assertNotIn('time.lockstep', sw.link._offer)
            for ports in ([], ['p0', 'p0'], [('p0', 'sideways')]):
                with self.assertRaises(ValueError):
                    switch.SwitchPeer(p_end, 'z', ports)
            with self.assertRaises(ValueError):
                switch.SwitchPeer(p_end, 'z', ['p0'], max_entries=0)
        finally:
            c_end.close()
            p_end.close()


class DirectionTest(unittest.TestCase):
    """Switch ports p0 (inout, station a), p1 (in: station b only
    sends) and p2 (out: station c only receives)."""

    def setUp(self):
        if link is None:
            self.skipTest(SKIP_REASON)
        self.coord = link.Coordinator()
        self.links = []
        self.coord.connect('a', 'eth0', 'sw', 'p0')
        self.coord.connect('b', 'eth0', 'sw', 'p1')
        self.coord.connect('sw', 'p2', 'c', 'eth0')
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        self.sw = switch.SwitchPeer(p_end, 'sw',
                                    ['p0', ('p1', 'in'), ('p2', 'out')])
        self.sw.start(WAIT)
        self.st = {'a': Station('a'), 'b': Station('b', 'out'),
                   'c': Station('c', 'in')}
        self.peer = {}
        for i, name in enumerate(NAMES):
            self.peer[name] = SwitchPeerTest.start(self, name,
                                                   1000 * (i + 1))

    def tearDown(self):
        if link is None:
            return
        self.coord.close()
        self.sw.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def port(self, index):
        return self.sw.status()['ports'][index]

    def test_directions(self):
        st = self.sw.status()
        self.assertEqual([(p['direction'], p['up']) for p in st['ports']],
                         [('inout', True), ('in', True), ('out', True)])
        # b (behind the in-only port) sends: flooded to a and c (the
        # out-only port is an egress), mac(2) learnt on p1
        fb = frame(BCAST, mac(2), b'b')
        self.peer['b'].stream_send('eth0', fb)
        self.assertTrue(self.st['a'].wait(1) and self.st['c'].wait(1))
        self.assertEqual(self.st['c'].got, [(fb, 2000)])
        self.assertEqual(self.sw.mac_table()[0]['port'], 'p1')
        # a floods unknown unicast: to c only, never to the in-only p1
        fa = frame(mac(9), mac(1), b'a')
        self.peer['a'].stream_send('eth0', fa)
        self.assertTrue(self.st['c'].wait(2))
        self.assertEqual(self.st['c'].got[1], (fa, 1000))
        # a -> mac(2), learnt on the in-only p1: no copy can go there; a
        # plain drop each time (the regression: 3 frames once gave 3
        # warnings and errors 3), no warning, no error
        with self.assertNoLogs('pyqemu.link.switch', 'WARNING'):
            for n in range(3):
                self.peer['a'].stream_send(
                    'eth0', frame(mac(2), mac(1), bytes([n])))
            self.assertTrue(wait_for(
                lambda: self.port(1)['dropped'] == 3))
        p0, p1, p2 = (self.port(i) for i in range(3))
        self.assertEqual(self.sw.status()['counters']['errors'], 0)
        self.assertEqual((p0['rx'], p0['unicast'], p0['flooded']), (4, 3, 1))
        self.assertEqual((p1['rx'], p1['tx'], p1['dropped'],
                          p1['dropped_flood']), (1, 0, 3, 0))
        self.assertEqual((p2['rx'], p2['tx']), (0, 2))
        self.assertEqual(self.sw.link.stats['dropped'], 0)
        self.assertEqual(len(self.st['c'].got), 2)
        self.assertFalse(self.sw.is_down)


class MixedNoticeTest(unittest.TestCase):
    """D57/U334 scope: station a has eth0 linked to switch port p0 and
    eth1 on a coordinator segment with station z; station b is on p1.
    a's DOWN or RESET reaches p0 only: no point-to-point notice for the
    segment (it flushes itself), none for unrelated ports."""

    def setUp(self):
        if link is None:
            self.skipTest(SKIP_REASON)
        self.coord = link.Coordinator()
        self.links = []
        self.coord.connect('a', 'eth0', 'sw', 'p0')
        self.coord.connect('b', 'eth0', 'sw', 'p1')
        self.seg = self.coord.add_segment('lan')
        self.seg.attach('a', 'eth1')
        self.seg.attach('z', 'eth0')
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        self.sw = switch.SwitchPeer(p_end, 'sw', ['p0', 'p1'])
        self.sw.start(WAIT)
        self.st = {n: Station(n) for n in ('a', 'b', 'z')}
        self.peer = {}
        for name, ports in (('a', ('eth0', 'eth1')), ('b', ('eth0',)),
                            ('z', ('eth0',))):
            c_end, p_end = link.socketpair()
            self.coord.attach(c_end)
            peer = link.PeerLink(p_end, name, [
                link.Port(p, 'eth', 'inout', event=self.st[name].on_frame)
                for p in ports])
            self.links.append(peer)
            self.peer[name] = peer.start(WAIT)

    def tearDown(self):
        if link is None:
            return
        self.coord.close()
        self.sw.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not link_threads()),
                        f'threads left: {link_threads()}')

    def test_scope(self):
        a = self.peer['a']
        a.stream_send('eth0', frame(BCAST, mac(1)))    # p0 learns mac(1)
        a.stream_send('eth1', frame(BCAST, mac(1)))    # the segment too
        self.peer['b'].stream_send('eth0', frame(BCAST, mac(2)))
        self.assertTrue(self.st['z'].wait(1) and self.st['b'].wait(1))
        self.assertTrue(wait_for(lambda: len(self.sw.mac_table()) == 2))
        self.assertTrue(wait_for(lambda: len(self.seg.mac_table()) == 1))
        a.notify_reset('a reset')
        self.assertTrue(wait_for(
            lambda: self.sw.status()['ports'][0]['resets'] == 1))
        # the segment flushed a's port itself
        self.assertTrue(wait_for(lambda: self.seg.mac_table() == []))
        a.close('a stops')
        self.assertTrue(wait_for(
            lambda: self.sw.status()['ports'][0]['resets'] == 2))
        self.assertTrue(wait_for(lambda: self.coord.session('a') is None))
        ports = self.sw.status()['ports']
        self.assertEqual([p['resets'] for p in ports], [2, 0])
        self.assertTrue(ports[0]['reset_reason'].startswith(
            'partner a/eth0 down: '))
        self.assertEqual([e['port'] for e in self.sw.mac_table()], ['p1'])
        # exactly the two notices for p0: none for eth1's segment partner
        # z, none for b
        self.assertEqual(self.coord.stats['reset_sent'], 2)
        for name in ('b', 'z'):
            self.peer[name].ping()
            self.assertEqual((self.peer[name].stats['reset'],
                              self.peer[name].stats['dropped']), (0, 0))
        self.assertEqual(self.sw.link.stats['reset'], 2)
        self.assertEqual(self.sw.link.stats['dropped'], 0)


def main():
    global SKIP_REASON  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    args, rest = parser.parse_known_args()
    reason = setup(args.gendir, args.protoc)
    if reason:
        SKIP_REASON = reason
        print(f'SKIP: {reason}', file=sys.stderr)
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
