#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
#
# The host-network uplink of the vSwitch (pyqemu U328, D47):
# pyqemu.link.uplink.EthUplink and EthSegment.attach_uplink.
#
# - backend validation: tap/bridge/vmnet-* only, user (slirp) only with
#   slirp=True, no id, the child's command line;
# - EthUplink over a fake launcher (no process, no host network): the
#   QMP start handshake, QEMU "stream" framing both ways, a child that
#   exits or never answers at start, an oversize length, EOF, queue
#   drops;
# - the segment with stub peers and a fake uplink: host frames forwarded
#   and learnt, unicast to the host only, invalid host frames, one
#   uplink per segment, child exit (port down, a new uplink allowed),
#   teardown, "repeatable"; under lockstep a host frame held to the
#   barrier and stamped with the master time of the last barrier;
# - with --binary (a qemu-system-* built with slirp): a real child with
#   "-netdev user,restrict=on" (no host network: restrict=on) answers an
#   ARP request for its gateway, and a "bridge" with a missing helper
#   fails to start without side effects.
#
# No case opens a tap, a bridge or vmnet, runs sudo or touches the host
# network.  A privileged tap/bridge/vmnet run is manual (not here).
# The validation and fake-launcher cases always run; the segment cases
# skip like pyqemu-link without the protobuf runtime; the QEMU cases
# skip without --binary or without slirp in that binary.
#
# Usage: test_vswitch_uplink.py [--gendir <build>] [--protoc <protoc>]
#                               [--binary <qemu-system-*>] [unittest args]

"""The vSwitch host-network uplink (pyqemu U328)."""

import argparse
import atexit
import json
import os
import shutil
import socket
import struct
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
from pyqemu.link import uplink as uplinkmod  # noqa: E402  (pure Python)

WAIT = 5.0

# pylint: disable=invalid-name,missing-function-docstring
link = pb = SyncPolicy = None
SKIP_REASON = 'not set up'
BINARY = None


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
        gendir = tempfile.mkdtemp(prefix='pyqemu-u328-gen-')
        atexit.register(shutil.rmtree, gendir)
        subprocess.run([protoc, '-I', SRCDIR, f'--python_out={gendir}',
                        os.path.join(SRCDIR, 'pyqemu', 'link',
                                     'link.proto')], check=True)
    link, SyncPolicy = link_mod, policy
    pb = link.load_schema(gendir)
    return None


def needs_link(cls):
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


def mac(n):
    return bytes([0x52, 0x54, 0, 0, 0, n])


BCAST = b'\xff' * 6
MCAST = bytes([0x01, 0x00, 0x5e, 0, 0, 1])


def frame(dst, src, body=b''):
    data = dst + src + b'\x08\x00' + body
    return data + bytes(max(0, 60 - len(data)))


def uplink_threads():
    return [t for t in threading.enumerate()
            if '/uplink ' in t.name or t.name.startswith('uplink:')]


# --- A fake QEMU child -------------------------------------------------------

class FakeProc:
    """The process surface EthUplink uses."""

    pid = 4242
    stderr = None

    def __init__(self, child, stubborn=False):
        self.child = child
        self.returncode = None
        self.killed = threading.Event()
        self.terminates = 0
        # stubborn: ignores signals; a timed wait times out at once, and
        # it exits 0.2 s after a kill
        self.stubborn = stubborn

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.stubborn and timeout is not None and \
           not self.killed.is_set():
            raise subprocess.TimeoutExpired('fake', timeout)
        if not self.killed.wait(timeout):
            raise subprocess.TimeoutExpired('fake', timeout)
        return self.returncode

    def terminate(self):
        self.terminates += 1
        if not self.stubborn:
            self.exit(-15)

    def kill(self):
        if self.stubborn:
            threading.Timer(0.2, self.exit, (-9,)).start()
        else:
            self.exit(-9)

    def exit(self, code):
        if self.returncode is None:
            self.returncode = code
        write = getattr(self, 'stderr_write', None)
        if write is not None:
            self.stderr_write = None
            os.close(write)
        self.child.close()
        self.killed.set()


class FakeChild:
    """
    Plays the QEMU child of an uplink: takes the two descriptors of its
    command line (dup'ed: the uplink closes its copies), answers QMP per
    ``qmp`` ('ok', 'exit': close before answering, 'silent': never) and
    then is the host side of the stream: `send` writes a frame toward
    the segment, `frames` are those the segment sent to the host.
    """

    def __init__(self, qmp='ok', stderr=b'', stubborn=False,
                 stderr_held=False):
        self.mode = qmp
        self.stubborn = stubborn
        self.launch_thread = None
        self.stderr_bytes = stderr
        self.stderr_held = stderr_held
        self.argv = None
        self.data = self.qmp = None
        self.got = []
        self.cond = threading.Condition()
        self.proc = None
        self.reader = None
        self.read = threading.Event()
        self.read.set()

    def __call__(self, argv, pass_fds):
        self.argv = argv
        self.launch_thread = threading.current_thread()
        data_fd = int(next(a for a in argv if 'addr.str=' in a)
                      .rsplit('=', 1)[1])
        qmp_fd = int(next(a for a in argv if a.startswith('socket,id=qmp'))
                     .rsplit('=', 1)[1])
        assert {data_fd, qmp_fd} <= set(pass_fds)
        self.data = socket.socket(fileno=os.dup(data_fd))
        self.qmp = socket.socket(fileno=os.dup(qmp_fd))
        self.proc = FakeProc(self, self.stubborn)
        if self.stderr_bytes:
            r, w = os.pipe()
            os.write(w, self.stderr_bytes)
            if self.stderr_held:
                # stays open until the process exits: the drain thread
                # blocks, as on a live child that has not closed stderr
                self.proc.stderr_write = w
            else:
                os.close(w)
            self.proc.stderr = os.fdopen(r, 'rb')
        if self.mode == 'ok':
            self.qmp.sendall(b'{"QMP": {"version": {}, '
                             b'"capabilities": []}}\r\n')
            threading.Thread(target=self._qmp, daemon=True).start()
        elif self.mode == 'exit':
            self.proc.returncode = 1
            self.proc.killed.set()
            self.qmp.close()
            self.data.close()       # the reader below ends at once
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        return self.proc

    def _qmp(self):
        try:
            line = self.qmp.makefile('rb').readline()
            assert json.loads(line) == {'execute': 'qmp_capabilities'}
            self.qmp.sendall(b'{"return": {}}\r\n')
        except (OSError, ValueError):
            pass

    def _read(self):
        f = self.data.makefile('rb')
        try:
            while True:
                self.read.wait()
                head = f.read(4)
                if len(head) < 4:
                    return
                body = f.read(struct.unpack('>I', head)[0])
                with self.cond:
                    self.got.append(body)
                    self.cond.notify_all()
        except (OSError, ValueError):
            return

    def send(self, data):
        self.data.sendall(struct.pack('>I', len(data)) + data)

    def wait(self, count, timeout=WAIT):
        with self.cond:
            return self.cond.wait_for(lambda: len(self.got) >= count,
                                      timeout)

    def none_within(self, count, delay=0.2):
        time.sleep(delay)
        with self.cond:
            return len(self.got) == count

    def close(self):
        for sock in (self.data, self.qmp):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()


# --- Validation --------------------------------------------------------------

class ValidationTest(unittest.TestCase):
    """check_netdev and the child's command line."""

    def test_backends(self):
        for netdev in ('tap,ifname=tap0,script=no,downscript=no',
                       'bridge,br=br0', 'vmnet-host', 'vmnet-shared',
                       'vmnet-bridged,ifname=en0', 'type=tap,fd=3',
                       'tap,ifname=a,,id=b'):     # ",," is not a key
            uplinkmod.check_netdev(netdev)
        self.assertEqual(uplinkmod.check_netdev('user,restrict=on',
                                                slirp=True), 'user')
        for netdev in ('user', 'user,restrict=on'):
            with self.assertRaisesRegex(ValueError, 'slirp=True'):
                uplinkmod.check_netdev(netdev)
        for netdev in ('stream,addr.type=unix,addr.path=/x', 'dgram',
                       'socket,listen=:1', 'passt', 'hubport,hubid=0',
                       'vhost-user', 'l2tpv3', '', None, 3, 'tap\0'):
            with self.assertRaises(ValueError):
                uplinkmod.check_netdev(netdev)
        with self.assertRaisesRegex(ValueError, 'id is set'):
            uplinkmod.check_netdev('tap,id=x')
        with self.assertRaisesRegex(ValueError, 'id is set'):
            uplinkmod.check_netdev('tap,noid')
        # QEMU keeps the last type=: tap,type=socket is a socket netdev
        for netdev in ('tap,type=socket,listen=:1', 'tap,type=user',
                       'type=tap,type=user', 'bridge,type', 'tap,notype'):
            with self.assertRaisesRegex(ValueError, 'first option only'):
                uplinkmod.check_netdev(netdev, slirp=True)
        for netdev in ('{"type": "tap", "id": "x"}', ' {"type":"user"}'):
            with self.assertRaisesRegex(ValueError, 'JSON'):
                uplinkmod.check_netdev(netdev, slirp=True)

    def test_netdev_type(self):
        self.assertEqual(uplinkmod.netdev_type('tap,ifname=a'), 'tap')
        self.assertEqual(uplinkmod.netdev_type('type=bridge,br=b'),
                         'bridge')
        self.assertEqual(uplinkmod.netdev_type('vmnet-shared'),
                         'vmnet-shared')
        # not validated: a later type= is check_netdev's to refuse
        self.assertEqual(uplinkmod.netdev_type('tap,type=user'), 'tap')
        self.assertIn('tap', uplinkmod.HOST_BACKENDS)
        self.assertNotIn('user', uplinkmod.HOST_BACKENDS)
        self.assertEqual(uplinkmod.split_options('a,b=c,,d,e'),
                         ['a', 'b=c,d', 'e'])

    def test_argv(self):
        up = uplinkmod.EthUplink('bridge,br=br0', binary='/q',
                                 extra_args=['-sandbox', 'on'])
        argv = up.argv(7, 8)
        self.assertEqual(argv[:4], ['/q', '-M', 'none', '-nodefaults'])
        for arg in ('exit-with-parent=on', 'socket,id=qmp,fd=8',
                    'bridge,br=br0,id=uplink',
                    'stream,id=switch,server=off,addr.type=fd,addr.str=7',
                    'hubport,id=h0,hubid=0,netdev=uplink',
                    'hubport,id=h1,hubid=0,netdev=switch'):
            self.assertIn(arg, argv)
        self.assertEqual(argv[-2:], ['-sandbox', 'on'])
        self.assertEqual(up.status()['state'], 'new')

    def test_options(self):
        for kwargs in ({'binary': ''}, {'binary': '/q', 'pass_fds': [-1]},
                       {'binary': '/q', 'max_frame': 0},
                       {'binary': '/q',
                        'max_frame': uplinkmod.NET_BUFSIZE + 1},
                       {'binary': '/q', 'max_queue_frames': True},
                       {'binary': '/q', 'start_timeout_s': 0},
                       {'binary': '/q', 'extra_args': [1]}):
            with self.assertRaises(ValueError):
                uplinkmod.EthUplink('tap', **kwargs)


# --- EthUplink over the fake child -------------------------------------------

class FakeUplinkTest(unittest.TestCase):
    """The adapter alone; no process and no host network."""

    def setUp(self):
        self.ups = []
        self.got = []
        self.closed = []

    def tearDown(self):
        for up in self.ups:
            up.close()
        self.assertTrue(wait_for(lambda: not uplink_threads()),
                        f'threads left: {uplink_threads()}')

    def make(self, child, **kwargs):
        up = uplinkmod.EthUplink(
            'tap,ifname=tap0', binary='/fake', launcher=child,
            deliver=self.got.append,
            on_closed=lambda: self.closed.append(1), **kwargs)
        self.ups.append(up)
        return up

    def test_traffic(self):
        child = FakeChild()
        up = self.make(child).start()
        self.assertEqual(up.status()['state'], 'up')
        self.assertEqual(up.status()['pid'], 4242)
        out = frame(BCAST, mac(1), b'to host')
        self.assertTrue(up.send(out))
        self.assertTrue(child.wait(1))
        self.assertEqual(child.got, [out])
        back = frame(mac(1), mac(0x20), b'from host')
        child.send(back)
        self.assertTrue(wait_for(lambda: self.got == [back]))
        counters = up.status()['counters']
        self.assertEqual((counters['tx'], counters['rx'],
                          counters['tx_bytes'], counters['rx_bytes']),
                         (1, 1, len(out), len(back)))
        up.close()
        self.assertEqual(up.status()['state'], 'closed')
        self.assertTrue(child.proc.killed.is_set())
        self.assertFalse(up.send(out))
        self.assertEqual(up.status()['counters']['tx_down'], 1)
        self.assertEqual(self.closed, [1])      # once, also for close()
        up.close()
        self.assertEqual(self.closed, [1])
        with self.assertRaises(RuntimeError):
            up.start()

    def test_send_bounds(self):
        child = FakeChild()
        up = self.make(child, max_frame=100).start()
        self.assertFalse(up.send(b''))
        self.assertFalse(up.send(bytes(101)))
        self.assertTrue(up.send(bytes(100)))
        self.assertTrue(child.wait(1))
        self.assertEqual(child.got, [bytes(100)])
        self.assertEqual(up.status()['counters']['tx_dropped'], 2)
        self.assertEqual(up.status()['state'], 'up')

    def test_start_from_short_thread(self):
        # exit-with-parent (PR_SET_PDEATHSIG) follows the forking
        # thread: the child is forked by the uplink's owner thread,
        # which outlives a short-lived caller
        child = FakeChild()
        up = self.make(child)
        caller = threading.Thread(target=up.start, name='short-lived')
        caller.start()
        caller.join(WAIT)
        self.assertFalse(caller.is_alive())
        self.assertIsNot(child.launch_thread, caller)
        self.assertTrue(child.launch_thread.name.endswith(' owner'))
        self.assertTrue(child.launch_thread.is_alive())
        self.assertEqual(up.status()['state'], 'up')
        up.close()
        self.assertTrue(wait_for(lambda: not child.launch_thread.is_alive()))

    def test_close_while_starting(self):
        child = FakeChild('silent')
        up = self.make(child, start_timeout_s=WAIT)
        errors = []

        def start():
            try:
                up.start()
            except OSError as exc:
                errors.append(exc)
        caller = threading.Thread(target=start)
        began = time.monotonic()
        caller.start()
        self.assertTrue(wait_for(lambda: child.proc is not None))
        up.close()
        caller.join(WAIT)
        self.assertFalse(caller.is_alive())
        self.assertLess(time.monotonic() - began, WAIT - 1)
        self.assertEqual(len(errors), 1, errors)
        st = up.status()
        self.assertEqual(st['state'], 'closed')
        self.assertTrue(child.proc.killed.is_set())
        self.assertFalse(up.send(b'x' * 60))
        self.assertEqual(self.closed, [])       # never up
        self.assertFalse(any(t.name.endswith((' reader', ' writer'))
                             for t in uplink_threads()))

    def test_close_while_starting_answered(self):
        # close() lands after the child answered but before start()
        # marks it up: start() still fails and leaves nothing running
        child = FakeChild()
        up = self.make(child)
        handshake = up._handshake  # pylint: disable=protected-access

        def then_close(qmp):
            handshake(qmp)
            threading.Thread(target=up.close).start()
            self.assertTrue(wait_for(lambda: up.state == 'closed'))
        with mock.patch.object(up, '_handshake', then_close):
            with self.assertRaisesRegex(OSError, 'closed while starting'):
                up.start()
        self.assertEqual(up.status()['state'], 'closed')
        self.assertTrue(wait_for(lambda: child.proc.killed.is_set()))

    def test_kill_timeout(self):
        # a child that ignores SIGTERM and outlasts the SIGKILL wait:
        # close() logs and returns, it never raises
        child = FakeChild(stubborn=True)
        up = self.make(child).start()
        with self.assertLogs(uplinkmod.LOG, 'WARNING') as logs:
            up.close()
        self.assertIn('did not exit after SIGKILL', '\n'.join(logs.output))
        self.assertEqual(up.status()['state'], 'closed')
        self.assertTrue(child.proc.killed.wait(WAIT))

    def test_concurrent_close(self):
        child = FakeChild()
        up = self.make(child).start()
        barrier = threading.Barrier(4)
        errors = []

        def close():
            barrier.wait()
            try:
                up.close()
            except Exception as exc:  # pylint: disable=broad-except
                errors.append(exc)
        threads = [threading.Thread(target=close) for _ in range(3)]
        for thread in threads:
            thread.start()
        barrier.wait()
        child.proc.exit(1)          # and the reader's _lost
        for thread in threads:
            thread.join(WAIT)
        self.assertEqual(errors, [])
        self.assertLessEqual(child.proc.terminates, 1)
        self.assertEqual(self.closed, [1])

    def test_exit_at_start(self):
        child = FakeChild('exit', stderr=b'could not open /dev/net/tun\n')
        up = self.make(child)
        with self.assertRaisesRegex(OSError, 'exited during start.*'
                                    'dev/net/tun'):
            up.start()
        self.assertEqual(up.status()['state'], 'closed')
        self.assertEqual(self.closed, [])

    def test_start_timeout(self):
        child = FakeChild('silent')
        up = self.make(child, start_timeout_s=0.3)
        with self.assertRaisesRegex(OSError, 'did not initialise'):
            up.start()
        self.assertTrue(child.proc.killed.is_set())

    def test_launch_error(self):
        def launcher(argv, pass_fds):
            raise FileNotFoundError(2, 'No such file', argv[0])
        up = self.make(launcher)
        with self.assertRaises(FileNotFoundError):
            up.start()
        self.assertEqual(up.status()['state'], 'closed')

    def test_oversize(self):
        child = FakeChild()
        up = self.make(child, max_frame=100).start()
        child.data.sendall(struct.pack('>I', 101) + bytes(101))
        self.assertTrue(wait_for(lambda: self.closed == [1]))
        st = up.status()
        self.assertEqual(st['state'], 'closed')
        self.assertIn('length 101', st['reason'])
        self.assertTrue(child.proc.killed.is_set())
        self.assertEqual(self.got, [])

    def test_oversize_kills_before_stderr_tail(self):
        # a live child holds stderr open: _lost must tear it down
        # before _tail_text joins the stderr thread
        child = FakeChild(stderr=b'bad frame\n', stderr_held=True)
        up = self.make(child, max_frame=100).start()
        killed_at_tail = []
        real_tail = up._tail_text  # pylint: disable=protected-access

        def tail():
            killed_at_tail.append(child.proc.killed.is_set())
            return real_tail()
        with mock.patch.object(up, '_tail_text', tail):
            child.data.sendall(struct.pack('>I', 101) + bytes(101))
            self.assertTrue(wait_for(lambda: self.closed == [1]))
        self.assertEqual(killed_at_tail, [True])
        self.assertIn('length 101', up.status()['reason'])
        self.assertIn('bad frame', up.stderr_tail())

    def test_child_gone(self):
        child = FakeChild()
        up = self.make(child).start()
        child.proc.exit(1)
        self.assertTrue(wait_for(lambda: self.closed == [1]))
        self.assertIn('child closed the stream (exit code 1)',
                      up.status()['reason'])

    def test_queue_full(self):
        child = FakeChild()
        child.read.clear()          # the host side stops reading
        up = self.make(child, max_queue_frames=2).start()
        big = frame(BCAST, mac(1), bytes(60000))
        sent = [up.send(big) for _ in range(40)]
        self.assertIn(False, sent)
        self.assertEqual(up.status()['counters']['tx_dropped'],
                         sent.count(False))
        child.read.set()
        self.assertTrue(child.wait(sent.count(True)))


# --- The segment -------------------------------------------------------------

class Station:
    """A stub peer's eth port: records each frame it receives."""

    def __init__(self, name, vclock=None):
        self.name = name
        self.got = []
        self.cond = threading.Condition()
        self.vclock = vclock

    def on_frame(self, data, vtime_ns):
        with self.cond:
            grants = None if self.vclock is None else self.vclock.grants
            self.got.append((data, vtime_ns, grants))
            self.cond.notify_all()

    def ports(self):
        return [link.Port('eth0', 'eth', 'inout', event=self.on_frame)]

    def wait(self, count, timeout=WAIT):
        with self.cond:
            return self.cond.wait_for(lambda: len(self.got) >= count,
                                      timeout)


@needs_link
class SegmentUplinkTest(unittest.TestCase):
    """Two stub peers and a fake uplink, forwarding on receipt."""

    def setUp(self):
        self.coord = link.Coordinator(clock=lambda: 777)
        self.seg = self.coord.add_segment('lan')
        self.links = []
        self.st = {}
        self.peer = {}
        for name in ('a', 'b'):
            self.seg.attach(name, 'eth0')
        for name in ('a', 'b'):
            self.st[name] = Station(name)
            c_end, p_end = link.socketpair()
            self.coord.attach(c_end)
            peer = link.PeerLink(p_end, name, self.st[name].ports(),
                                 clock=lambda: 4242)
            self.links.append(peer)
            self.peer[name] = peer.start(WAIT)

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.assertTrue(wait_for(lambda: not uplink_threads()),
                        f'threads left: {uplink_threads()}')

    def attach(self, child=None, **kwargs):
        child = child or FakeChild()
        up = self.seg.attach_uplink('tap,ifname=tap0', binary='/fake',
                                    launcher=child, **kwargs)
        return child, up

    def test_off_by_default(self):
        st = self.seg.status()
        self.assertTrue(st['repeatable'])
        self.assertEqual([p['peer'] for p in st['ports']], ['a', 'b'])
        self.assertNotIn('uplink', st['ports'][0])

    def test_forwarding(self):
        child, up = self.attach()
        self.assertEqual(up.name, 'lan/uplink')
        st = self.seg.status()
        self.assertFalse(st['repeatable'])
        port = st['ports'][2]
        self.assertEqual((port['index'], port['peer'], port['port'],
                          port['up']), (2, None, None, True))
        self.assertEqual(port['uplink']['state'], 'up')
        # host broadcast: both stations, stamped with the coordinator's
        # clock at receipt (host time, no originator)
        hello = frame(BCAST, mac(0x20), b'host')
        child.send(hello)
        for name in 'ab':
            self.assertTrue(self.st[name].wait(1))
            self.assertEqual(self.st[name].got, [(hello, 777, None)])
        # a's reply is unicast to the host only
        reply = frame(mac(0x20), mac(1), b'reply')
        self.peer['a'].stream_send('eth0', reply)
        self.assertTrue(child.wait(1))
        self.assertEqual(child.got, [reply])
        # b's broadcast floods to a and the host
        bcast = frame(BCAST, mac(2), b'b')
        self.peer['b'].stream_send('eth0', bcast)
        self.assertTrue(child.wait(2))
        self.assertTrue(self.st['a'].wait(2))
        self.assertEqual(len(self.st['b'].got), 1)
        table = {e['mac']: e for e in self.seg.mac_table()}
        host_mac = ':'.join(f'{x:02x}' for x in mac(0x20))
        entry = table.get(host_mac) or table.get(mac(0x20))
        self.assertIsNotNone(entry, table)
        self.assertEqual((entry['index'], entry['peer'], entry['port']),
                         (2, None, None))
        port = self.seg.status()['ports'][2]
        self.assertEqual((port['rx'], port['tx'], port['unicast'],
                          port['flooded']), (1, 2, 0, 1))
        self.assertEqual(port['uplink']['counters']['rx'], 1)
        # an invalid host frame (multicast source) is dropped, counted
        child.send(frame(BCAST, MCAST))
        self.assertTrue(wait_for(
            lambda: self.seg.status()['ports'][2]['dropped_invalid'] == 1))
        self.assertTrue(child.none_within(2))

    def test_one_per_segment(self):
        self.attach()
        with self.assertRaisesRegex(ValueError, 'already has an uplink'):
            self.attach()
        self.assertEqual(len(self.seg.status()['ports']), 3)
        with self.assertRaisesRegex(ValueError, 'slirp=True'):
            self.seg.attach_uplink('user', binary='/fake',
                                   launcher=FakeChild())
        with self.assertRaises(TypeError):
            self.seg.attach_uplink('tap', binary='/fake',
                                   deliver=print)

    def test_user_close(self):
        child, up = self.attach()
        up.close()
        port = self.seg.status()['ports'][2]
        self.assertFalse(port['up'])
        self.assertNotIn('uplink', port)
        self.attach()           # same index again
        self.assertEqual(len(self.seg.status()['ports']), 3)
        self.assertTrue(child.proc.killed.is_set())

    def test_died_while_attaching(self):
        # the child exits after start() returned, before the segment
        # registered it: attach_uplink raises, no port is added
        start = uplinkmod.EthUplink.start
        children = []

        def start_then_die(up):
            start(up)
            children[-1].proc.exit(1)
            self.assertTrue(wait_for(lambda: up.state == 'closed'))
            return up

        def launcher(argv, pass_fds):
            children.append(FakeChild())
            return children[-1](argv, pass_fds)
        with mock.patch.object(uplinkmod.EthUplink, 'start',
                               start_then_die):
            with self.assertRaisesRegex(OSError, 'went away while '
                                        'attaching'):
                self.seg.attach_uplink('tap', binary='/fake',
                                       launcher=launcher)
        st = self.seg.status()
        self.assertEqual(len(st['ports']), 2)
        self.assertTrue(st['repeatable'])
        self.attach()
        self.assertEqual(len(self.seg.status()['ports']), 3)

    def test_attach_during_teardown_window(self):
        # until on_closed runs, a closed uplink is still the segment's
        # uplink: attach_uplink raises ValueError right up to that point
        child, up = self.attach()
        entered = threading.Event()
        release = threading.Event()
        gone = self.seg._uplink_gone  # pylint: disable=protected-access

        def slow_gone(uplink):
            entered.set()
            self.assertTrue(release.wait(WAIT))
            gone(uplink)
        try:
            with mock.patch.object(self.seg, '_uplink_gone', slow_gone):
                child.proc.exit(1)
                self.assertTrue(entered.wait(WAIT))
                self.assertEqual(up.status()['state'], 'closed')
                with self.assertRaisesRegex(ValueError,
                                            'already has an uplink'):
                    self.attach()
                release.set()
                self.assertTrue(wait_for(lambda: not self.seg.status()
                                         ['ports'][2]['up']))
        finally:
            release.set()
        # once on_closed has run, a replacement attaches on the same index
        self.attach()
        self.assertEqual(len(self.seg.status()['ports']), 3)

    def test_net_bufsize(self):
        # a segment may forward frames above QEMU's NET_BUFSIZE between
        # peers; the uplink drops them (the child would close the
        # stream) and the segment counts the lost flood copy
        self.coord.close()
        self.coord = link.Coordinator()
        self.seg = self.coord.add_segment('big', max_frame=100_000)
        self.seg.attach('a', 'eth0')
        self.seg.attach('b', 'eth0')
        for name in ('a', 'b'):
            self.st[name] = Station(name)
            c_end, p_end = link.socketpair()
            self.coord.attach(c_end)
            peer = link.PeerLink(p_end, name, self.st[name].ports(),
                                 clock=lambda: 0)
            self.links.append(peer)
            self.peer[name] = peer.start(WAIT)
        child, up = self.attach()
        big = frame(BCAST, mac(1), bytes(uplinkmod.NET_BUFSIZE))
        self.peer['a'].stream_send('eth0', big)
        self.assertTrue(self.st['b'].wait(1))
        self.assertTrue(wait_for(
            lambda: self.seg.status()['ports'][2]['dropped_flood'] == 1))
        self.assertEqual(up.status()['counters']['tx_dropped'], 1)
        self.assertEqual(up.status()['state'], 'up')
        self.peer['a'].stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(child.wait(1))

    def test_failed_start(self):
        with self.assertRaises(OSError):
            self.attach(FakeChild('exit', stderr=b'permission denied'))
        st = self.seg.status()
        self.assertEqual(len(st['ports']), 2)
        self.assertTrue(st['repeatable'])
        self.attach()           # the segment takes a new one

    def test_child_gone(self):
        child, up = self.attach()
        child.send(frame(BCAST, mac(0x20)))
        self.assertTrue(self.st['a'].wait(1))
        self.assertEqual(len(self.seg.mac_table()), 1)
        child.proc.exit(1)
        self.assertTrue(wait_for(
            lambda: not self.seg.status()['ports'][2]['up']))
        self.assertEqual(up.status()['state'], 'closed')
        port = self.seg.status()['ports'][2]
        self.assertNotIn('uplink', port)
        self.assertEqual(port['flushed'], 1)
        self.assertEqual(self.seg.mac_table(), [])
        # a's frame to the old host MAC floods to b only
        self.peer['a'].stream_send('eth0', frame(mac(0x20), mac(1)))
        self.assertTrue(self.st['b'].wait(2))
        child2, _ = self.attach()
        st = self.seg.status()
        # the uplink's port index is reused, with its counters
        self.assertEqual([p['up'] for p in st['ports']], [True, True, True])
        self.assertEqual(st['ports'][2]['rx'], 1)
        self.assertEqual(st['ports'][2]['uplink']['state'], 'up')
        self.assertFalse(st['repeatable'])
        self.peer['a'].stream_send('eth0', frame(BCAST, mac(1)))
        self.assertTrue(child2.wait(1))
        self.assertEqual(child.got, [])

    def test_close(self):
        child, up = self.attach()
        self.coord.close()
        self.assertEqual(up.status()['state'], 'closed')
        self.assertTrue(child.proc.killed.is_set())
        port = self.seg.status()['ports'][2]
        self.assertFalse(port['up'])
        self.assertNotIn('uplink', port)
        with self.assertRaisesRegex(ValueError, 'closed'):
            self.attach()


# --- Lockstep ----------------------------------------------------------------

class VClock:
    """The minimal virtual-clock hook surface (as test_vswitch.py's
    ScriptVClock, without a script): each grant parks at once."""

    def __init__(self, claim_vtime):
        self.lock = threading.Lock()
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        self.claim = self.horizon = self.vtime = claim_vtime
        self.grants = self.ledger = self.waits = self.parks = 0
        self.wait_vtime = -1
        self.wait_grants = 0
        self.state = 'running'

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

    def post_grant(self, advance_ns):
        with self.lock:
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
class LockstepUplinkTest(unittest.TestCase):
    """D-strict: a host frame waits for the barrier."""

    def setUp(self):
        self.fails = []
        self.coord = link.Coordinator(
            sync=SyncPolicy(quantum_ns=Q, claim_timeout_ms=5000),
            time_limit_ns=0, on_fail=self.fails.append)
        self.seg = self.coord.add_segment('lan')
        self.coord.declare('a')
        self.seg.attach('a', 'eth0')
        self.seg.attach('x', 'eth0')
        self.vc = VClock(5000)
        self.st = {'a': Station('a', self.vc), 'x': Station('x')}
        self.links = []
        for name, vc in (('a', self.vc), ('x', None)):
            c_end, p_end = link.socketpair()
            self.coord.attach(c_end)
            peer = link.PeerLink(p_end, name, self.st[name].ports(),
                                 vclock=vc, clock=None if vc else lambda: 0)
            self.links.append(peer)
            peer.start(WAIT)

    def tearDown(self):
        self.coord.close()
        for peer in self.links:
            peer.close()
        self.vc.close()
        self.assertTrue(wait_for(lambda: not uplink_threads()),
                        f'threads left: {uplink_threads()}')

    def run_to(self, target):
        st = self.coord.run_until(target, timeout=30)
        self.assertIsNone(st['failure'])
        self.assertEqual(self.fails, [])

    def test_held_to_barrier(self):
        child = FakeChild()
        self.seg.attach_uplink('tap', binary='/fake', launcher=child)
        self.assertEqual(self.seg.status()['mode'], 'strict')
        self.run_to(Q)
        data = frame(BCAST, mac(0x20), b'host')
        child.send(data)
        self.assertTrue(wait_for(lambda: self.seg.status()['buffered'] == 1))
        time.sleep(0.05)
        self.assertEqual((self.st['a'].got, self.st['x'].got), ([], []))
        self.run_to(2 * Q)
        # stamped on arrival: the master time of the last barrier (Q);
        # the participant gets it rebased on its base (5000), before its
        # second grant; x (not a participant) gets the stamp itself
        self.assertTrue(self.st['a'].wait(1))
        self.assertTrue(self.st['x'].wait(1))
        self.assertEqual(self.st['a'].got, [(data, 5000 + Q, 1)])
        self.assertEqual(self.st['x'].got, [(data, Q, None)])
        st = self.seg.status()
        self.assertFalse(st['repeatable'])
        self.assertEqual(st['ports'][2]['rx'], 1)


# --- A real QEMU child (slirp, restrict=on: no host network) -----------------

def arp_request(src_mac, src_ip, dst_ip):
    return (BCAST + src_mac + b'\x08\x06' +
            bytes.fromhex('0001080006040001') + src_mac + bytes(src_ip) +
            bytes(6) + bytes(dst_ip))


@needs_link
class QemuUplinkTest(unittest.TestCase):
    """The default launcher with a real qemu-system-* child."""

    def setUp(self):
        if BINARY is None:
            self.skipTest('no --binary')
        out = subprocess.run([BINARY, '-M', 'none', '-netdev', 'help'],
                             capture_output=True, text=True, timeout=30,
                             check=False).stdout
        self.backends = out.split()
        self.coord = link.Coordinator()
        self.seg = self.coord.add_segment('lan')
        self.seg.attach('a', 'eth0')
        self.st = Station('a')
        c_end, p_end = link.socketpair()
        self.coord.attach(c_end)
        self.peer = link.PeerLink(p_end, 'a', self.st.ports(),
                                  clock=lambda: 0).start(WAIT)

    def tearDown(self):
        self.coord.close()
        self.peer.close()
        self.assertTrue(wait_for(lambda: not uplink_threads()),
                        f'threads left: {uplink_threads()}')

    def test_slirp_arp(self):
        if 'user' not in self.backends:
            self.skipTest('no slirp in this binary')
        up = self.seg.attach_uplink('user,restrict=on', binary=BINARY,
                                    slirp=True)
        pid = up.status()['pid']
        self.assertEqual(up.status()['state'], 'up')
        self.peer.stream_send('eth0', arp_request(mac(1), [10, 0, 2, 15],
                                                  [10, 0, 2, 2]))
        self.assertTrue(self.st.wait(1, 10))
        reply = self.st.got[0][0]
        self.assertEqual(reply[:6], mac(1))
        self.assertEqual(reply[12:14], b'\x08\x06')
        self.assertEqual(reply[20:22], b'\x00\x02')      # ARP reply
        self.assertEqual(reply[28:32], bytes([10, 0, 2, 2]))
        port = self.seg.status()['ports'][1]
        self.assertEqual((port['rx'], port['tx']), (1, 1))
        self.assertEqual(len(self.seg.mac_table()), 2)
        self.coord.close()
        st = up.status()
        self.assertEqual(st['state'], 'closed')
        self.assertIsNotNone(st['returncode'])     # exited and reaped
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_attach_from_short_thread(self):
        # the child must outlive the thread that attached it (on Linux,
        # exit-with-parent follows the forking thread)
        if 'user' not in self.backends:
            self.skipTest('no slirp in this binary')
        got = []
        caller = threading.Thread(target=lambda: got.append(
            self.seg.attach_uplink('user,restrict=on', binary=BINARY,
                                   slirp=True)))
        caller.start()
        caller.join(30)
        self.assertEqual(len(got), 1)
        up = got[0]
        time.sleep(0.5)
        self.assertEqual(up.status()['state'], 'up', up.status())
        os.kill(up.status()['pid'], 0)
        self.peer.stream_send('eth0', arp_request(mac(1), [10, 0, 2, 15],
                                                  [10, 0, 2, 2]))
        self.assertTrue(self.st.wait(1, 10))

    def test_bridge_helper_missing(self):
        if 'bridge' not in self.backends:
            self.skipTest('no bridge backend in this binary')
        # no side effect: the helper does not exist, so nothing runs
        with self.assertRaisesRegex(OSError, 'bridge helper failed'):
            self.seg.attach_uplink(
                'bridge,br=u328none,helper=/nonexistent/qemu-bridge-helper',
                binary=BINARY)
        self.assertEqual(len(self.seg.status()['ports']), 1)
        self.assertTrue(self.seg.status()['repeatable'])


def main():
    global SKIP_REASON, BINARY  # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gendir', help='protoc --python_out directory')
    parser.add_argument('--protoc', help='protoc to generate the schema')
    parser.add_argument('--binary', help='a qemu-system-* for the child')
    args, rest = parser.parse_known_args()
    BINARY = args.binary
    reason = setup(args.gendir, args.protoc)
    if reason:
        SKIP_REASON = reason
        print(f'SKIP (link cases): {reason}', file=sys.stderr)
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
